"""Local read history, including the read-receipt part of DESIGN test 6."""
import hashlib
import io
import json
import os

import pytest

from conftest import ACME_ROW, basic_input, git, selected_input
from tendmemory import adapters, hotset, mcp, person, session
from tendmemory.history import render_why, why
from tendmemory.recall import recall, render
from tendmemory.store import StoreError


def logs(store):
    return store.root / ".local" / "reads"


def rows(path):
    return [json.loads(row) for row in path.read_bytes().splitlines()]


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def test_only_served_frames_are_logged_and_why_deduplicates(standard, monkeypatch):
    rid = standard.capture(basic_input()).id
    other = standard.capture(basic_input(subject="books/current", claim="Reading about trees.")).id
    recall(standard, "quick")
    monkeypatch.setenv("TENDMEM_SESSION", "mine")
    assert not recall(standard, "quick", token_budget=0).entries
    assert not recall(standard, "nope").entries
    assert not logs(standard).exists()
    entry, = recall(standard, "quick").entries
    recall(standard, "quick")
    saved = logs(standard) / "mine.jsonl"
    assert rows(saved) == [{"id": rid, "digest": digest(render(entry))}] * 2
    assert not git(standard.root, "status", "--porcelain")
    assert b"mine.jsonl" not in standard.export()
    monkeypatch.setenv("CODEX_THREAD_ID", "codex-123")
    recall(standard, "quick")
    result = why(standard, rid)
    assert result["sessions"] == ["codex-123", "mine"]
    assert "local sessions served: codex-123, mine" in render_why(result)
    assert not why(standard, other)["sessions"]
    assert len(rows(saved)) == 2


def test_no_live_pointer_answer_digest(sstore, monkeypatch):
    rid = sstore.capture(selected_input(
        mode="pointer", claim="Read Acme Hosting approval in the register.",
        pointer={"ref": "ops/approvals.md", "select": dict(ACME_ROW, columns=["Status"])})).id
    monkeypatch.setenv("TENDMEM_SESSION", "pointer")
    entry, = recall(sstore, "acme", resolve_pointers=True).entries
    assert "Pending" in entry["resolved"]["text"]
    row, = rows(logs(sstore) / "pointer.jsonl")
    assert row == {"id": rid, "digest": digest(render(dict(entry, resolved=None)))}
    assert row["digest"] != digest(render(entry))


def test_sensitive_is_opaque_even_before_erase(standard, monkeypatch):
    rid = standard.capture(basic_input(sensitive=True)).id
    monkeypatch.setenv("TENDMEM_SESSION", "private-thread")
    assert recall(standard, "quick").entries
    path = logs(standard) / "private-thread.jsonl"
    assert rows(path) == [{"id": rid}]
    assert why(standard, rid)["sessions"] == ["private-thread"]
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda _: rid)
    standard.erase(rid, confirm_as_person=True)
    assert rows(path) == [{"id": rid}]
    assert b"private-thread" not in standard.export()
    assert not recall(standard, "quick").entries
    assert rows(path) == [{"id": rid}]


def test_repeated_hot_loads_and_actual_hook_session(standard, monkeypatch):
    monkeypatch.setenv("TENDMEM_SESSION", "inherited")
    rid = standard.capture(basic_input(hot=True)).id
    hotset.generate(standard)
    assert not logs(standard).exists()
    load = hotset.load(standard)
    line, = [l for l in load.text.splitlines() if rid in l]
    assert not hotset.load(standard).regenerated
    expected = {"id": rid, "digest": digest(line)}
    monkeypatch.setattr("sys.stdin", io.StringIO('{"session_id":"actual"}'))
    adapters.claude_code_start(lambda _: standard, None)
    monkeypatch.setattr(hotset, "MAX_LINES", 0)
    assert not hotset.load(standard).ok
    assert rows(logs(standard) / "inherited.jsonl") == [expected, expected]
    assert rows(logs(standard) / "actual.jsonl") == [expected]


def test_disabled_modules_and_capture_switch(standard, minimal, monkeypatch):
    monkeypatch.setenv("TENDMEM_SESSION", "off")
    rid = minimal.capture(basic_input()).id
    assert recall(minimal, "quick").entries and "sessions" not in why(minimal, rid)
    assert not logs(minimal).exists()
    rid = standard.capture(basic_input(hot=True)).id
    monkeypatch.setenv("TENDMEM_CAPTURE", "off")
    assert recall(standard, "quick").entries
    monkeypatch.delenv("TENDMEM_CAPTURE")
    session.turn_off(standard)
    assert hotset.load(standard).ok and not logs(standard).exists()
    assert not why(standard, rid)["sessions"]


def test_mcp_does_not_send_or_record_session_ids(standard, monkeypatch):
    rid = standard.capture(basic_input()).id
    monkeypatch.setenv("TENDMEM_SESSION", "local-only")
    recall(standard, "quick")
    answer = mcp._call(standard, "why", {"id": rid})
    assert not answer["isError"] and "local-only" not in str(answer)
    assert not mcp._call(standard, "recall", {"query": "quick"})["isError"]
    assert len(rows(logs(standard) / "local-only.jsonl")) == 1


@pytest.mark.parametrize("sid", ["../escape", "CON.txt", "sk-" + "a" * 38])
def test_unusable_session_does_not_prevent_reads(standard, monkeypatch, sid):
    standard.capture(basic_input())
    monkeypatch.setenv("TENDMEM_SESSION", sid)
    assert recall(standard, "quick").entries
    assert not logs(standard).exists()


def test_tracked_and_malformed_receipts(standard, monkeypatch):
    rid = standard.capture(basic_input()).id
    monkeypatch.setenv("TENDMEM_SESSION", "test")
    recall(standard, "quick")
    path = logs(standard) / "test.jsonl"
    with path.open("ab") as fh:
        fh.write(b"garbage\n\xff\n")
    assert why(standard, rid)["sessions"] == ["test"]
    git(standard.root, "add", "-f", ".local/reads/test.jsonl")
    before = path.read_bytes()
    assert recall(standard, "quick").entries
    assert not why(standard, rid)["sessions"] and path.read_bytes() == before


@pytest.mark.parametrize("link", ["directory", "leaf", "hardlink"])
def test_no_receipts_through_links(standard, tmp_path, monkeypatch, link):
    rid = standard.capture(basic_input()).id
    monkeypatch.setenv("TENDMEM_SESSION", "test")
    path = logs(standard) / "test.jsonl"
    outside = tmp_path / "test.jsonl"
    data = json.dumps({"id": rid}) + "\n"
    outside.write_text(data, encoding="ascii")
    try:
        if link == "directory":
            path.parent.parent.mkdir(exist_ok=True)
            path.parent.symlink_to(tmp_path, target_is_directory=True)
        else:
            path.parent.mkdir(parents=True)
            if link == "hardlink":
                os.link(outside, path)
            else:
                path.symlink_to(outside)
    except OSError:
        pytest.skip("links unavailable")
    assert recall(standard, "quick").entries
    assert not why(standard, rid)["sessions"]
    assert outside.read_text(encoding="ascii") == data


def test_failed_restore_check_writes_nothing(standard, monkeypatch):
    standard.capture(basic_input(hot=True))
    monkeypatch.setenv("TENDMEM_SESSION", "test")

    def reject(epoch):
        raise StoreError("restore failed")

    monkeypatch.setattr(standard, "_read_end", reject)
    with pytest.raises(StoreError):
        recall(standard, "quick")
    assert not hotset.load(standard).ok and not logs(standard).exists()
