"""Local read history, including the read-receipt part of DESIGN test 6."""
import hashlib
import io
import json
import os

import pytest

from conftest import ACME_ROW, basic_input, git, selected_input
from tendmemory import adapters, hotset, mcp, person, read_receipts, session
from tendmemory.history import render_why, why
from tendmemory.recall import recall, render
from tendmemory.store import SourceInput, StoreError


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
    made = {"id": rid, "saved": True}
    assert rows(logs(standard) / "inherited.jsonl") == [made]
    load = hotset.load(standard)
    line, = [l for l in load.text.splitlines() if rid in l]
    assert not hotset.load(standard).regenerated
    expected = {"id": rid, "digest": digest(line)}
    monkeypatch.setattr("sys.stdin", io.StringIO('{"session_id":"actual"}'))
    adapters.claude_code_start(lambda _: standard, None)
    monkeypatch.setattr(hotset, "MAX_LINES", 0)
    assert not hotset.load(standard).ok
    assert rows(logs(standard) / "inherited.jsonl") == [made, expected, expected]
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
    assert hotset.load(standard).ok
    assert rows(logs(standard) / "off.jsonl") == [{"id": rid, "saved": True}]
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


def save(store, n, **kw):
    return store.capture(basic_input(subject="books/n%d" % n, claim="Book number %d is on the shelf." % n), **kw).id


def test_why_lists_what_a_session_saved_after_loading(standard, monkeypatch):
    rid = standard.capture(basic_input()).id
    loaded = standard.capture(basic_input(subject="garden/trees", claim="Trees grow slowly.")).id
    monkeypatch.setenv("TENDMEM_SESSION", "reader")
    before = save(standard, 1)
    recall(standard, "quick")
    recall(standard, "trees")
    after = save(standard, 2)
    draft = save(standard, 3, proposal_only=True)
    monkeypatch.setenv("TENDMEM_SESSION", "other")
    unrelated = save(standard, 4)
    monkeypatch.delenv("TENDMEM_SESSION")
    save(standard, 5)
    path = logs(standard) / "reader.jsonl"
    assert [row["id"] for row in rows(path)] == [before, rid, loaded, after, draft]
    assert rows(path)[3] == {"id": after, "saved": True}
    result = why(standard, rid)
    assert result["saved_after"] == sorted(
        [{"id": after, "status": "active", "similar": "", "sessions": ["reader"]},
         {"id": draft, "status": None, "similar": "", "sessions": ["reader"]}], key=lambda row: row["id"])
    assert result["sessions"] == ["reader"]
    text = render_why(result)
    assert "  - %s | active | session reader\n" % after in text
    assert "  - %s | draft, or no longer in the store | session reader\n" % draft in text
    assert before not in text and unrelated not in text
    assert not git(standard.root, "status", "--porcelain")


def test_the_session_that_saved_a_memory_counts_as_having_seen_it(standard, monkeypatch):
    monkeypatch.setenv("TENDMEM_SESSION", "author")
    rid = standard.capture(basic_input()).id
    later = save(standard, 1)
    result = why(standard, rid)
    assert result["sessions"] == []  # Saving is not loading.
    assert result["saved_after"] == [{"id": later, "status": "active", "similar": "", "sessions": ["author"]}]
    assert why(standard, later)["saved_after"] == []
    assert "saved by a session" not in render_why(why(standard, later))


def test_a_sensitive_save_logs_only_its_id(standard, monkeypatch):
    rid = standard.capture(basic_input()).id
    monkeypatch.setenv("TENDMEM_SESSION", "s")
    recall(standard, "quick")
    private = standard.capture(basic_input(subject="books/private", claim="A private note.", sensitive=True)).id
    assert rows(logs(standard) / "s.jsonl")[-1] == {"id": private, "saved": True}
    row, = why(standard, rid)["saved_after"]
    assert row["id"] == private


def test_nothing_is_logged_for_a_refused_save_or_with_the_module_off(standard, minimal, monkeypatch):
    monkeypatch.setenv("TENDMEM_SESSION", "s")
    rid = standard.capture(basic_input()).id
    with pytest.raises(StoreError):
        standard.capture(basic_input())
    assert rows(logs(standard) / "s.jsonl") == [{"id": rid, "saved": True}]
    rid = minimal.capture(basic_input()).id
    assert not logs(minimal).exists() and "saved_after" not in why(minimal, rid)


def test_an_unwritable_log_never_fails_a_save(standard, monkeypatch):
    monkeypatch.setenv("TENDMEM_SESSION", "s")
    monkeypatch.setattr(read_receipts, "_append", lambda *a: (_ for _ in ()).throw(OSError("full")))
    rid = standard.capture(basic_input()).id
    assert why(standard, rid)["status"] == "active"


def test_loads_ignore_saves_and_a_malformed_save_is_damage(standard, monkeypatch):
    monkeypatch.setenv("TENDMEM_SESSION", "s")
    rid = standard.capture(basic_input()).id
    path = logs(standard) / "s.jsonl"
    with path.open("ab") as fh:
        for bad in ({"id": rid, "saved": 1}, {"id": rid, "saved": False}, {"id": rid, "saved": True, "x": 1}):
            fh.write(json.dumps(bad).encode() + b"\n")
    assert list(read_receipts.rows(path)) == [None] * 3
    assert read_receipts.sessions_for(standard, rid) == []


def test_long_list_is_cut_in_text_and_whole_in_json(standard, monkeypatch):
    monkeypatch.setenv("TENDMEM_SESSION", "s")
    rid = standard.capture(basic_input()).id
    with (logs(standard) / "s.jsonl").open("ab") as fh:
        for n in range(23):
            fh.write(b'{"id":"made-up-%02d","saved":true}\n' % n)
    result = why(standard, rid)
    assert len(result["saved_after"]) == 23
    text = render_why(result)
    assert text.count("  - made-up-") == 20 and "and 3 more. Use --json" in text


def test_later_saves_that_look_alike_are_marked_and_come_first(sstore, monkeypatch):
    def put(claim, subject, line, **kw):
        source = SourceInput(ref="ops/approvals.md", select={"kind": "lines", "from": line, "to": line})
        return sstore.capture(selected_input(claim=claim, subject=subject, sources=[source], **kw)).id

    monkeypatch.setenv("TENDMEM_SESSION", "s")
    rid = put("Run the quick test suite with make test-fast.", "tests/fast", 1)
    plain = [put("Trees in garden %d grow slowly." % n, "garden/n%d" % n, 2) for n in range(4)]
    worded = put("Run the quick test suite with npm test.", "ci/fast", 2)
    cited = put("Somebody decides who may publish.", "ops/who", 1)
    private = put("Run the quick test suite with make fast.", "ci/private", 1, sensitive=True)
    result = why(sstore, rid)
    assert {row["id"]: row["similar"] for row in result["saved_after"]} == {
        worded: "similar wording", cited: "cites the same text", private: "", **dict.fromkeys(plain, "")}
    assert [row["id"] for row in result["saved_after"]] == sorted([worded, cited]) + sorted([*plain, private])
    assert "  - %s | active | similar wording | session s\n" % worded in render_why(result)
    # Asked from the sensitive side, nothing is compared either.
    put("Run the quick test suite with make quick.", "ci/last", 1)
    assert [row["similar"] for row in why(sstore, private)["saved_after"]] == [""]


@pytest.mark.parametrize("written", ["another-id", None])
def test_why_follows_the_id_asked_for_not_the_one_in_the_file(standard, monkeypatch, written):
    monkeypatch.setenv("TENDMEM_SESSION", "s")
    rid = standard.capture(basic_input()).id
    later = standard.capture(basic_input(subject="other/subject")).id
    assert why(standard, rid)["saved_after"][0]["similar"]
    path = standard.root / "records" / (rid + ".md")
    text = path.read_text(encoding="utf-8")
    assert "\nid: %s\n" % rid in text
    path.write_text(text.replace("\nid: %s\n" % rid, "\nid: %s\n" % written if written else "\n"), encoding="utf-8")
    row, = why(standard, rid)["saved_after"]
    assert (row["id"], row["similar"]) == (later, "")
