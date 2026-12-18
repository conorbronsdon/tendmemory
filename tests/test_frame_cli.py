"""The public process interface used by the TypeScript SDK."""
import json
import subprocess
import sys

import pytest

from conftest import ACME_ROW, REGISTER, selected_input, write_files


@pytest.fixture
def clock():
    """These tests read through a child process, which runs at the wall
    clock. Build the store at the wall clock too, fixed at the start of the
    test, so its review dates are due relative to today and not to the
    shared NOW (issue #50)."""
    import tendmemory.store as store_mod

    # Runs before conftest points store.utcnow at this clock.
    state = {"now": store_mod.utcnow()}

    def now():
        return state["now"]

    now.state = state
    return now


def invoke(store, *args, stdin=b""):
    return subprocess.run([sys.executable, "-m", "tendmemory.cli", "--store", str(store.root), *args],
                          input=stdin, capture_output=True, timeout=20)


def test_frame_includes_pointer_and_explains_a_miss(sstore):
    rid = sstore.capture(selected_input(
        mode="pointer", claim="Read Acme Hosting approval in the register.",
        pointer={"ref": "ops/approvals.md", "select": dict(ACME_ROW, columns=["Status"])})).id
    result = invoke(sstore, "get", rid, "--frame", "--resolve", "--json")
    assert result.returncode == 0, result.stderr
    frame = json.loads(result.stdout)
    assert frame["entry"]["read_state"] == "verified" and "Status: Pending" in frame["frame"]
    assert frame["requested"] == rid and not frame["reasons"]
    missing = invoke(sstore, "get", "unknown", "--frame", "--json")
    assert missing.returncode == 3
    obj = json.loads(missing.stdout)
    assert obj["entry"] is None and obj["reasons"] and not obj["frame"]


def test_fresh_get_does_not_return_a_stale_reminder_premise(sstore, src):
    rid = sstore.capture(selected_input()).id
    before = invoke(sstore, "get", "--fresh", "--", rid)
    assert before.returncode == 0 and b"pending approval" in before.stdout
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    result = invoke(sstore, "get", rid, "--fresh", "--json")
    assert result.returncode == 3
    data = json.loads(result.stdout)
    assert data["entry"] is None and data["frame"] == ""
    assert "source changed" in data["reasons"][0] and b"pending approval" not in result.stdout
    text = invoke(sstore, "get", rid, "--fresh")
    assert text.returncode == 3 and not text.stdout and b"source changed" in text.stderr
    assert b"pending approval" in invoke(sstore, "get", rid, "--frame").stdout


def test_fresh_search_distinguishes_withheld_from_missing(sstore, src):
    rid = sstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    text = invoke(sstore, "recall", "--fresh", "Acme")
    assert text.returncode == 0 and b"1 withheld" in text.stdout
    assert b"pending" not in text.stdout and b"no eligible" not in text.stdout
    batch = invoke(sstore, "recall", "--fresh", "--batch", "--json", stdin=b'["Acme","absent"]')
    assert batch.returncode == 0 and rid.encode() not in batch.stdout
    stale, missing = json.loads(batch.stdout)
    assert stale["results"] == missing["results"] == []
    assert stale["withheld"] == 1 and missing["withheld"] == stale["omitted"] == 0
    assert invoke(sstore, "recall", "--fresh", "--hot").returncode != 0


def test_proposal_stream_is_a_list(sstore):
    args = ("curate", "rot", "--proposals", "-", "--json")
    for raw in (b"null", b"not json", b"{}", b"\xff"):
        assert invoke(sstore, *args, stdin=raw).returncode == 1
    assert not list((sstore.root / "proposals").glob("*/proposals.json"))
    result = invoke(sstore, *args, stdin=b"[]")
    assert result.returncode == 0
    assert json.loads(result.stdout)["items"] == []
