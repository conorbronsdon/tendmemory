"""The public process interface used by the TypeScript SDK."""
import json
import subprocess
import sys

from conftest import ACME_ROW, selected_input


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


def test_proposal_stream_is_a_list(sstore):
    args = ("curate", "rot", "--proposals", "-", "--json")
    for raw in (b"null", b"not json", b"{}", b"\xff"):
        assert invoke(sstore, *args, stdin=raw).returncode == 1
    assert not list((sstore.root / "proposals").glob("*/proposals.json"))
    result = invoke(sstore, *args, stdin=b"[]")
    assert result.returncode == 0
    assert json.loads(result.stdout)["items"] == []
