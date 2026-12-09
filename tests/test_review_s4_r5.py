"""Review round 5 on the sensitive-sidecar lane: local cleanup reads git
objects, not git status; receipts scope only their own operation; erase
commits nothing it did not write; sensitive records keep their class;
scrub takes the stage 2 receipts; sensitive diagnostics carry no values."""

import dataclasses
import json
import os

import pytest

from tendmemory import erase as erase_mod
from tendmemory import person as person_mod
from tendmemory import sidecar
from tendmemory.store import CaptureInput, CaptureRejected, SourceInput, StoreError, locator_digest, receipt_scope

from conftest import basic_input, git
from test_erase import person, plant_references  # noqa: F401 - fixture
from test_source_registry import at_terminal, pending_claim, reg_store  # noqa: F401 - fixture
from test_store_sensitive import sensitive_input

EDIT = b"status: erased\n# edited by hand"


def erased_with_local_copy(store):
    """An erase committed with its receipt, then a copy of the entry and the
    key put back on this machine, as a backup restore or a second clone
    would leave them."""
    rid = store.capture(sensitive_input()).id
    enc = store.root / ".sidecar" / (rid + ".enc")
    key_file = sidecar.key_store(store.root).primary.path / ("rec-%s.key" % rid)
    saved = {p: p.read_bytes() for p in (enc, key_file)}
    store.erase(rid, confirm_as_person=True)
    for p, data in saved.items():
        p.write_bytes(data)
    return rid, enc, key_file


def refuses_and_keeps(store, rid, enc, key_file, match):
    head = git(store.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError, match=match):
        store.erase(rid, confirm_as_person=True)
    assert enc.exists() and key_file.exists()
    assert git(store.root, "rev-parse", "HEAD") == head


# ------------------------------------------- 1: local cleanup reads git objects


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_local_cleanup_sees_an_edit_git_status_hides(standard, person, flag):
    rid, enc, key_file = erased_with_local_copy(standard)
    stub = standard.root / "history" / (rid + ".md")
    git(standard.root, "update-index", flag, "history/%s.md" % rid)
    stub.write_bytes(stub.read_bytes().replace(b"status: erased", EDIT, 1))
    assert git(standard.root, "status", "--porcelain").strip() == ""
    refuses_and_keeps(standard, rid, enc, key_file, "differs from HEAD")


def test_local_cleanup_checks_the_index(standard, person):
    rid, enc, key_file = erased_with_local_copy(standard)
    rel = "history/%s.md" % rid
    other = standard.root / "staged.tmp"
    other.write_bytes((standard.root / rel).read_bytes().replace(b"status: erased", EDIT, 1))
    blob = git(standard.root, "hash-object", "-w", str(other)).strip()
    other.unlink()
    git(standard.root, "update-index", "--cacheinfo", "100644,%s,%s" % (blob, rel))
    refuses_and_keeps(standard, rid, enc, key_file, "index")


def test_local_cleanup_refuses_an_ignored_record_file(standard, person):
    rid, enc, key_file = erased_with_local_copy(standard)
    copy = standard.root / "records" / (rid + ".md")
    copy.write_bytes((standard.root / "history" / (rid + ".md")).read_bytes())
    with open(standard.root / ".git" / "info" / "exclude", "a", encoding="utf-8") as fh:
        fh.write("records/%s.md\n" % rid)
    assert git(standard.root, "status", "--porcelain").strip() == ""
    refuses_and_keeps(standard, rid, enc, key_file, "records/")


def test_local_cleanup_matches_the_exact_case(standard, person):
    rid, _, _ = erased_with_local_copy(standard)
    history = standard.root / "history"
    os.rename(history / (rid + ".md"), history / (rid.upper() + ".md"))
    head = git(standard.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError, match="HEAD"):
        erase_mod._committed_erasure(standard, [rid], head.strip())


def test_local_cleanup_checks_again_after_the_prompt(standard, person, monkeypatch):
    rid, enc, key_file = erased_with_local_copy(standard)
    stub = standard.root / "history" / (rid + ".md")
    answer = person_mod.ask

    def edit_then_answer(prompt):
        stub.write_bytes(stub.read_bytes().replace(b"status: erased", EDIT, 1))
        return answer(prompt)

    monkeypatch.setattr(person_mod, "ask", edit_then_answer)
    refuses_and_keeps(standard, rid, enc, key_file, "differs from HEAD")


# ----------------------------- 9: receipts at HEAD are known by kind, not name


def test_local_cleanup_reads_receipts_by_kind_and_skips_malformed_ones(standard, person):
    rid, enc, key_file = erased_with_local_copy(standard)
    receipts = standard.root / "receipts"
    erase_receipt = next(p for p in receipts.glob("*-erase.json"))
    renamed = receipts / erase_receipt.name.replace("-erase.json", "-moved.json")
    git(standard.root, "mv", "receipts/" + erase_receipt.name, "receipts/" + renamed.name)
    (receipts / "000098-20261207T120000Z-erase.json").write_text(
        json.dumps({"kind": "erase", "id": ["not", "hashable"], "cascade": [{"a": 1}]}), encoding="utf-8")
    git(standard.root, "add", "-A")
    git(standard.root, "commit", "-q", "-m", "test: rename a receipt, add a malformed one")
    result = standard.erase(rid, confirm_as_person=True)
    assert result.local_cleanup
    assert not enc.exists() and not key_file.exists()
    assert any("1 receipt" in w and "skipped" in w for w in result.warnings)


# ------------------------------------------ 7: the failed-commit retry is checked


def failed_erase(store, monkeypatch):
    import tendmemory.store as st

    rid = store.capture(sensitive_input()).id
    real = st.Store._commit

    def boom(self, paths, message, dates=None, expect=None):
        raise st.StoreError("disk full")

    monkeypatch.setattr(st.Store, "_commit", boom)
    with pytest.raises(StoreError, match="run `tendmem erase"):
        store.erase(rid, confirm_as_person=True)
    monkeypatch.setattr(st.Store, "_commit", real)
    return rid


def test_the_retry_needs_a_person(standard, person, monkeypatch):
    rid = failed_erase(standard, monkeypatch)
    head = git(standard.root, "rev-parse", "HEAD")
    with pytest.raises(person_mod.PersonRequired):
        standard.erase(rid, confirm_as_person=False)
    assert git(standard.root, "rev-parse", "HEAD") == head


def test_the_retry_checks_the_receipt_digests(standard, person, monkeypatch):
    rid = failed_erase(standard, monkeypatch)
    stub = standard.root / "history" / (rid + ".md")
    stub.write_bytes(stub.read_bytes().replace(b"status: erased", EDIT, 1))
    head = git(standard.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError, match="does not match its erase receipt"):
        standard.erase(rid, confirm_as_person=True)
    assert git(standard.root, "rev-parse", "HEAD") == head


def test_the_retry_refuses_a_receipt_outside_erase_locations(standard, person, monkeypatch):
    rid = failed_erase(standard, monkeypatch)
    receipt = next((standard.root / "receipts").glob("*-erase.json"))
    payload = json.loads(receipt.read_text(encoding="utf-8"))
    payload["purged"] = ["config.yaml"]
    receipt.write_text(json.dumps(payload), encoding="utf-8")
    head = git(standard.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError, match="does not match its erase receipt"):
        standard.erase(rid, confirm_as_person=True)
    assert git(standard.root, "rev-parse", "HEAD") == head


# ------------------------------------- 2: a receipt scopes its own operation only


def test_an_erase_receipt_scopes_only_erase_locations():
    scope = receipt_scope({"kind": "erase", "id": "dana-phone", "cascade": ["dana-page"], "purged": [
        "config.yaml", "records/other.md", "sources.yaml", "proposals/../config.yaml", "inbox/a/b.json",
        "proposals/run-1/proposals.json", "rejections.jsonl", "inbox/draft.json"]})
    assert scope == {"%s/%s.md" % (d, i) for d in ("records", "review", "history")
                     for i in ("dana-phone", "dana-page")} | {
        "proposals/run-1/proposals.json", "rejections.jsonl", "inbox/draft.json"}


def test_a_receipt_of_another_kind_widens_no_commit(standard):
    rid = standard.capture(basic_input()).id
    path = standard.root / "records" / (rid + ".md")
    path.write_bytes(path.read_bytes() + b"\nedited outside the kernel\n")
    (standard.root / "receipts" / "000099-20261207T120000Z-erase.json").write_text(
        json.dumps({"kind": "erase", "id": rid, "cascade": [], "purged": []}), encoding="utf-8")
    git(standard.root, "add", "-A")
    git(standard.root, "commit", "-q", "-m", "tendmem capture: %s" % rid)
    report = standard.doctor()
    assert any("000099" in e and "counts for nothing" in e for e in report.errors)


def test_erase_refuses_a_tracked_input_with_uncommitted_edits(standard, person):
    rid = standard.capture(sensitive_input()).id
    plant_references(standard, rid)
    git(standard.root, "add", "-A")
    git(standard.root, "commit", "-q", "-m", "test: proposals committed")
    proposals = standard.root / "proposals" / "20261207T120000Z-rot-abc123" / "proposals.json"
    data = json.loads(proposals.read_text(encoding="utf-8"))
    data["items"].append({"id": "rot-003", "action": "down_weight", "target": "unrelated", "reason": "draft"})
    proposals.write_text(json.dumps(data), encoding="utf-8")
    head = git(standard.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError, match="uncommitted"):
        standard.erase(rid, confirm_as_person=True)
    assert git(standard.root, "rev-parse", "HEAD") == head
    assert sidecar.key_store(standard.root).get("rec-" + rid) is not None
    assert "rot-003" in proposals.read_text(encoding="utf-8")


def test_erase_cleans_untracked_inputs_without_committing_them(standard, person):
    rid = standard.capture(sensitive_input()).id
    plant_references(standard, rid)
    result = standard.erase(rid, confirm_as_person=True)
    rel = "proposals/20261207T120000Z-rot-abc123/proposals.json"
    assert git(standard.root, "ls-files", "--", rel, "rejections.jsonl").strip() == ""
    assert rel not in result.purged and "rejections.jsonl" not in result.purged
    assert "inbox/20261207T120000Z-abcdef-cli.json" in result.purged
    assert "[erased]" in (standard.root / rel).read_text(encoding="utf-8")


# ------------------------------- 3: a sensitive record keeps its stamped class


def test_a_sensitive_capture_on_a_registered_row_is_stamped_at_its_stub_class(reg_store):
    # Choice N+16: the stub keeps no quote, locator or selector, so the class
    # a sensitive record is stamped at is what the stub alone supports. Read
    # back, it is served at that class, never withheld as stored above it.
    from tendmemory.recordfile import read_text, split_record_file

    result = reg_store.capture(pending_claim(sensitive=True))
    rel = "records/%s.md" % result.id
    stub, _ = split_record_file(read_text(reg_store.root / rel))
    assert stub["authority"] == "agent_report"
    assert [s["authority"] for s in stub["sources"]] == ["agent_report"]
    assert any("stamped agent_report, not system_of_record" in w for w in result.warnings)
    got = reg_store.get(result.id)
    assert got.record is not None and got.authority == "agent_report"
    assert got.record["claim"] == "Pending"
    report = reg_store.lint()
    assert not [m for m in report.errors + report.warnings if rel in m]


# ------------------------------------- 4: scrub takes the stage 2 receipts too


def test_scrub_takes_the_witness_receipts_of_a_scrubbed_record(reg_store, person):
    from tendmemory.verify import claim_digest

    rid = reg_store.capture(pending_claim()).id
    witnesses = [p for p in (reg_store.root / "receipts").glob("*.json")
                 if json.loads(p.read_text(encoding="utf-8")).get("kind") == "witness"]
    assert witnesses
    result = reg_store.scrub([rid], confirm_as_person=True, rewrite_history=True)
    for p in witnesses:
        rel = "receipts/" + p.name
        assert rel in result.paths
        assert git(reg_store.root, "log", "--all", "--format=%H", "--", rel).strip() == ""
    objects = git(reg_store.root, "rev-list", "--all", "--objects")
    for line in objects.splitlines():
        sha = line.split()[0]
        if git(reg_store.root, "cat-file", "-t", sha).strip() == "blob":
            assert claim_digest("Pending") not in git(reg_store.root, "cat-file", "-p", sha)


# ---------------------------------------- 5: sensitive diagnostics carry no values


def test_a_sensitive_capture_never_prints_a_date_shaped_value(standard):
    with pytest.raises(CaptureRejected) as caught:
        standard.capture(sensitive_input(claim="1985-02-30"))
    assert "1985-02-30" not in str(caught.value)
    assert "claim" in str(caught.value)


def test_a_sensitive_pointer_warning_carries_no_locator_digest(standard):
    ref = "https://hr.example.com/people/dana"
    result = standard.capture(sensitive_input(mode="pointer", pointer={"ref": ref, "select": {"kind": "whole"}}))
    text = " ".join(result.warnings)
    assert "no reader" in text
    assert locator_digest(ref) not in text and ref not in text


# --------------------------------- 6: CaptureInput order, transcript not scanned


def test_sensitive_is_the_last_capture_field():
    names = [f.name for f in dataclasses.fields(CaptureInput)]
    assert names[-1] == "sensitive"
    assert names.index("transcript") == names.index("pointer") + 1


def test_a_transcript_alone_never_makes_a_record_sensitive(standard):
    transcript = [{"turn": 1, "role": "user", "speaker": "owner", "text": "Write to dana@example.com tonight"}]
    result = standard.capture(basic_input(transcript=transcript))
    record = standard.get(result.id).record
    assert not record.get("sensitive")
    assert not any("personal-data shape" in w for w in result.warnings)


# ----------------------------------------- 8: destruction refuses links


def test_erase_refuses_a_linked_key_before_removing_anything(standard, person, monkeypatch):
    rid = standard.capture(sensitive_input()).id
    enc = standard.root / ".sidecar" / (rid + ".enc")
    key_file = sidecar.key_store(standard.root).primary.path / ("rec-%s.key" % rid)
    real = sidecar._is_link
    monkeypatch.setattr(sidecar, "_is_link", lambda p: p.name == key_file.name or real(p))
    head = git(standard.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError, match="link"):
        standard.erase(rid, confirm_as_person=True)
    assert enc.exists() and key_file.exists()
    assert git(standard.root, "rev-parse", "HEAD") == head


def test_erase_refuses_a_real_symlinked_entry(standard, person, tmp_path):
    rid = standard.capture(sensitive_input()).id
    enc = standard.root / ".sidecar" / (rid + ".enc")
    outside = tmp_path / "elsewhere.bin"
    outside.write_bytes(enc.read_bytes())
    enc.unlink()
    try:
        os.symlink(outside, enc)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot make a symlink here")
    with pytest.raises(StoreError, match="link"):
        standard.erase(rid, confirm_as_person=True)
    assert outside.read_bytes() and os.path.islink(enc)
