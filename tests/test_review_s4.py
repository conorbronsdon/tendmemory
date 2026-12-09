"""Review findings on stage 4: where a key is destroyed, what a stub may
carry, personal data in every field, no echo of sensitive text, erase
resume after staging, and scrub never deleting what it did not match."""
import json

import pytest

from tendmemory import sidecar
from tendmemory.recordfile import read_text, split_record_file
from tendmemory.store import CaptureRejected, SourceInput, StoreError

from conftest import basic_input, git
from test_erase import person  # noqa: F401 - fixture
from test_keyring import FakeKeyring
from test_scrub import PHONE_CLAIM, leaked  # noqa: F401 - fixture
from test_store_sensitive import CLAIM, committed, sensitive_input


@pytest.fixture
def ring(monkeypatch):
    fake = FakeKeyring()
    monkeypatch.setattr(sidecar, "_import_keyring", lambda: fake)
    monkeypatch.setenv("TENDMEM_KEYS", "keyring")
    return fake


def entry_exists(store, rid):
    return (store.root / ".sidecar" / (rid + ".enc")).exists()


# ----------------------------------------- 1: erase destroys the key where it lives


def test_a_key_made_in_the_keyring_is_destroyed_there_when_erase_runs_with_dir(standard, ring, person,
                                                                                 monkeypatch):
    rid = standard.capture(sensitive_input()).id
    assert ("tendmemory", "rec-" + rid) in ring.store
    monkeypatch.setenv("TENDMEM_KEYS", "dir")
    standard.erase(rid, confirm_as_person=True)
    assert ring.store == {}


def test_erase_refuses_when_the_keyring_that_holds_the_key_is_unreachable(standard, ring, person,
                                                                          monkeypatch):
    rid = standard.capture(sensitive_input()).id
    head = git(standard.root, "rev-parse", "HEAD")
    monkeypatch.setenv("TENDMEM_KEYS", "dir")
    monkeypatch.setattr(sidecar, "_import_keyring", lambda: None)
    with pytest.raises(StoreError, match="OS keyring"):
        standard.erase(rid, confirm_as_person=True)
    assert entry_exists(standard, rid) and ("tendmemory", "rec-" + rid) in ring.store
    assert git(standard.root, "rev-parse", "HEAD") == head
    monkeypatch.setattr(sidecar, "_import_keyring", lambda: ring)
    standard.erase(rid, confirm_as_person=True)
    assert ring.store == {}


def test_erase_refuses_when_the_key_directory_changed(standard, person, monkeypatch, tmp_path):
    rid = standard.capture(sensitive_input()).id
    first = sidecar.key_store(standard.root).primary.path
    monkeypatch.setenv("TENDMEM_KEY_DIR", str(tmp_path / "other-keys"))
    with pytest.raises(StoreError, match="key directory"):
        standard.erase(rid, confirm_as_person=True)
    assert entry_exists(standard, rid) and (first / ("rec-%s.key" % rid)).exists()
    monkeypatch.setenv("TENDMEM_KEY_DIR", str(first))
    standard.erase(rid, confirm_as_person=True)
    assert not (first / ("rec-%s.key" % rid)).exists()


def test_erase_also_destroys_a_copy_in_the_other_reachable_backend(standard, ring, person, monkeypatch):
    rid = standard.capture(sensitive_input()).id
    key_dir = sidecar.DirKeys(sidecar.key_store(standard.root).backends[-1].path)
    copy = key_dir.path / ("rec-%s.key" % rid)
    key_dir.path.mkdir(parents=True, exist_ok=True)
    copy.write_text(ring.store[("tendmemory", "rec-" + rid)] + "\n", encoding="ascii")
    standard.erase(rid, confirm_as_person=True)
    assert ring.store == {} and not copy.exists()


# ------------------------------------------------ 2: the stub carries kernel fields only


def test_the_committed_stub_carries_no_caller_supplied_value(standard):
    inputs = ["person@example.org", "reader-two", "my-run-label"]
    rid = standard.capture(sensitive_input(readers=inputs[:2], run_id=inputs[2])).id
    raw = committed(standard, "records/%s.md" % rid)
    for value in inputs + [CLAIM, "on-call phone", "session:2026-12-07-a/turn-3"]:
        assert value not in raw, value
    got = standard.get(rid).record
    assert got["access"]["readers"] == inputs[:2]  # kept, in the sidecar


# ------------------------------------------ 3: personal data in every caller field


def test_personal_data_in_a_locator_defaults_to_sensitive(standard):
    result = standard.capture(basic_input(sources=[SourceInput(ref="mail:dana@example.com/thread-4")]))
    assert result.id.startswith("s-")


def test_personal_data_in_readers_defaults_to_sensitive(standard):
    result = standard.capture(basic_input(readers=["dana@example.com"]))
    assert result.id.startswith("s-")


# ---------------------------------------------- 4: no echo of sensitive text in errors


def test_a_schema_rejection_of_a_sensitive_capture_does_not_echo_the_text(standard):
    long_claim = "Secret detail number 7731 " * 30
    with pytest.raises(CaptureRejected) as info:
        standard.capture(sensitive_input(claim=long_claim))
    message = str(info.value)
    assert "Secret detail" not in message and "7731" not in message
    assert "claim" in message and "500" in message and str(len(long_claim)) in message


# ------------------------------------------- 5: erase resumes after a staged receipt


def test_an_erase_whose_commit_failed_after_staging_finishes_when_run_again(standard, person, monkeypatch):
    import tendmemory.store as st

    rid = standard.capture(sensitive_input()).id
    real = st.Store._commit

    def add_then_fail(self, paths, message, dates=None, expect=None):
        rel = [(self.root / p).resolve().relative_to(self.root).as_posix() for p in paths]
        git(self.root, "add", "-A", "--", *rel)
        raise st.StoreError("commit refused")

    monkeypatch.setattr(st.Store, "_commit", add_then_fail)
    with pytest.raises(StoreError, match="run `tendmem erase"):
        standard.erase(rid, confirm_as_person=True)
    monkeypatch.setattr(st.Store, "_commit", real)
    head = git(standard.root, "rev-parse", "HEAD").strip()
    standard.erase(rid, confirm_as_person=True)
    assert git(standard.root, "rev-list", "--count", head + "..HEAD").strip() == "1"
    assert git(standard.root, "status", "--porcelain").strip() == ""
    stub, _ = split_record_file(git(standard.root, "show", "HEAD:history/%s.md" % rid))
    assert stub["status"] == "erased"


# -------------------------------------- 6: scrub never deletes what it did not match


def test_scrub_refuses_when_an_untracked_file_sits_in_a_path_it_would_remove(standard, leaked, person):
    draft = standard.root / "proposals" / leaked["run"] / "draft-notes.txt"
    draft.write_text("unsaved work", encoding="utf-8")
    head = git(standard.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError) as info:
        standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert "draft-notes.txt" in str(info.value)
    assert draft.read_text(encoding="utf-8") == "unsaved work"
    assert git(standard.root, "rev-parse", "HEAD") == head
    assert PHONE_CLAIM in json.dumps(read_text(standard.root / "proposals" / leaked["run"] / "proposals.json"))


# ------------------------------------ round 2, 1: erase with the key locator lost


def receipt_of(result):
    return json.loads(read_text(result.receipt))


def drop_locator(store, rid):
    (store.root / ".sidecar" / (rid + ".where")).unlink()


def test_lost_locator_key_found_in_a_reachable_store_is_destroyed_and_verified(standard, person):
    rid = standard.capture(sensitive_input()).id
    key_file = sidecar.key_store(standard.root).primary.path / ("rec-%s.key" % rid)
    drop_locator(standard, rid)
    result = standard.erase(rid, confirm_as_person=True)
    assert not key_file.exists() and not entry_exists(standard, rid)
    assert receipt_of(result)["sidecar"][rid]["key"] == "destroyed"


def test_lost_locator_key_in_the_default_key_dir_is_found(standard, person, monkeypatch, tmp_path):
    rid = standard.capture(sensitive_input()).id
    made = sidecar.key_store(standard.root).primary.path
    monkeypatch.setattr(sidecar, "default_key_dir", lambda: made)
    monkeypatch.setenv("TENDMEM_KEY_DIR", str(tmp_path / "elsewhere"))
    drop_locator(standard, rid)
    result = standard.erase(rid, confirm_as_person=True)
    assert not (made / ("rec-%s.key" % rid)).exists()
    assert receipt_of(result)["sidecar"][rid]["key"] == "destroyed"


def test_lost_locator_key_not_found_with_the_entry_here_is_refused(standard, person, monkeypatch, tmp_path):
    rid = standard.capture(sensitive_input()).id
    monkeypatch.setenv("TENDMEM_KEY_DIR", str(tmp_path / "elsewhere"))
    drop_locator(standard, rid)
    head = git(standard.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError) as info:
        standard.erase(rid, confirm_as_person=True)
    message = str(info.value)
    assert "elsewhere" in message and "--key-unverified" in message
    assert entry_exists(standard, rid) and git(standard.root, "rev-parse", "HEAD") == head


def test_lost_locator_key_not_found_proceeds_with_key_unverified(standard, person, monkeypatch, tmp_path,
                                                                 capsys):
    from tendmemory.cli import main

    rid = standard.capture(sensitive_input()).id
    monkeypatch.setenv("TENDMEM_KEY_DIR", str(tmp_path / "elsewhere"))
    drop_locator(standard, rid)
    capsys.readouterr()
    assert main(["--store", str(standard.root), "erase", rid, "--key-unverified", "--confirm-as-person"]) == 0
    out = capsys.readouterr().out
    assert "erased %s\n" % rid not in out and "destroy" not in out and "stays readable" in out
    stub, _ = split_record_file(read_text(standard.root / "history" / (rid + ".md")))
    assert stub["status"] == "erased" and not entry_exists(standard, rid)
    receipt = json.loads(read_text(sorted((standard.root / "receipts").glob("*-erase.json"))[-1]))
    assert receipt["sidecar"][rid]["key"] == "unverified"


def test_no_entry_and_no_key_here_proceeds_and_says_other_copies_need_erase(standard, person, monkeypatch,
                                                                           tmp_path, capsys):
    from tendmemory.cli import main

    rid = standard.capture(sensitive_input()).id
    # A fresh clone: the stub is in git, the sidecar and key are not.
    (standard.root / ".sidecar" / (rid + ".enc")).unlink()
    drop_locator(standard, rid)
    monkeypatch.setenv("TENDMEM_KEY_DIR", str(tmp_path / "elsewhere"))
    capsys.readouterr()
    assert main(["--store", str(standard.root), "erase", rid, "--confirm-as-person"]) == 0
    out = capsys.readouterr().out
    assert "erased %s\n" % rid not in out and "destroy" not in out and "other clone" in out
    receipt = json.loads(read_text(sorted((standard.root / "receipts").glob("*-erase.json"))[-1]))
    assert receipt["sidecar"][rid]["key"] == "not_present_here"


# --------------------------------- round 2, 2: strict profile with readers in the payload


def test_a_strict_sensitive_capture_round_trips_with_readers_in_the_sidecar(tmp_path, clock):
    from conftest import make_store

    strict = make_store(tmp_path, clock, "strict")
    rid = strict.capture(sensitive_input(readers=["role:night-desk"])).id
    raw = committed(strict, "records/%s.md" % rid)
    assert "access" not in raw and "night-desk" not in raw
    assert strict.get(rid).record["access"]["readers"] == ["role:night-desk"]
    assert not [e for e in strict.lint().errors if rid in e]
    with pytest.raises(CaptureRejected, match="access"):
        strict.capture(sensitive_input(subject="owner/contact/other-phone",
                                       claim="The owner's other phone is 555-0111."))


def test_sealing_in_strict_needs_readers_in_the_entry(tmp_path, clock):
    from conftest import make_store
    from tendmemory import sidecar_capture

    strict = make_store(tmp_path, clock, "strict")
    record, body, _ = strict._build(sensitive_input())
    record["id"] = "s-abcdefghij12"
    with pytest.raises(CaptureRejected, match="needs readers"):
        sidecar_capture.seal(strict, record, body)
    assert not (strict.root / ".sidecar" / "s-abcdefghij12.enc").exists()


# ------------------------------- round 3, 1 and 2: unverified whenever the entry is here


def expected_receipt_bytes(store, rid, clock, key, warning):
    """The whole receipt, byte for byte, for a one-record erase."""
    import hashlib

    from tendmemory.erase import NO_HISTORY_REWRITE, RESIDUE
    from tendmemory.store import _ts

    history = store.root / "history" / (rid + ".md")
    payload = {
        "at": _ts(clock.state["now"]), "block_recapture": False,
        "by": str(store.config.get("principal") or "owner"), "cascade": [],
        "files": {"history/%s.md" % rid: hashlib.sha256(history.read_bytes()).hexdigest()},
        "id": rid, "key_warnings": [warning], "kind": "erase", "no_history_rewrite": NO_HISTORY_REWRITE,
        "purged": [], "purged_sha256": {}, "residue": list(RESIDUE),
        "seq": len(list((store.root / "receipts").glob("*.json"))),
        "sidecar": {rid: {"entry_deleted": True, "key": key}},
    }
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def test_a_reachable_locator_with_its_key_missing_needs_key_unverified(standard, person, clock):
    from tendmemory.erase import key_warnings

    rid = standard.capture(sensitive_input()).id
    key_file = sidecar.key_store(standard.root).primary.path / ("rec-%s.key" % rid)
    key_file.unlink()  # the locator's store is reachable; the key is not in it
    head = git(standard.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError, match="--key-unverified"):
        standard.erase(rid, confirm_as_person=True)
    assert entry_exists(standard, rid) and git(standard.root, "rev-parse", "HEAD") == head
    result = standard.erase(rid, confirm_as_person=True, key_unverified=True)
    data = result.receipt.read_bytes()
    assert data == expected_receipt_bytes(standard, rid, clock, "unverified",
                                          key_warnings({rid: "unverified"})[0])
    assert b"destroy" not in data


def test_a_receipt_with_no_entry_and_no_key_here_says_nothing_was_destroyed(standard, person, clock,
                                                                            monkeypatch, tmp_path):
    from tendmemory.erase import key_warnings

    rid = standard.capture(sensitive_input()).id
    (standard.root / ".sidecar" / (rid + ".enc")).unlink()
    drop_locator(standard, rid)
    monkeypatch.setenv("TENDMEM_KEY_DIR", str(tmp_path / "elsewhere"))
    result = standard.erase(rid, confirm_as_person=True)
    data = result.receipt.read_bytes()
    expected = expected_receipt_bytes(standard, rid, clock, "not_present_here",
                                      key_warnings({rid: "not_present_here"})[0])
    assert data == expected.replace(b'"entry_deleted": true', b'"entry_deleted": false')
    assert b"destroy" not in data


def test_a_verified_receipt_says_destroyed(standard, person, clock):
    rid = standard.capture(sensitive_input()).id
    result = standard.erase(rid, confirm_as_person=True)
    data = result.receipt.read_bytes()
    assert data == expected_receipt_bytes(standard, rid, clock, "destroyed", None).replace(
        b'"key_warnings": [\n    null\n  ]', b'"key_warnings": []')


# ------------------------------------------ round 3, 3: two clones, local cleanup


def test_an_erase_pulled_from_another_clone_cleans_up_the_local_key_and_entry(standard, person, clock,
                                                                              monkeypatch, tmp_path):
    import shutil

    from tendmemory.store import Store

    rid = standard.capture(sensitive_input()).id
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(standard.root, "remote", "add", "origin", str(origin))
    git(standard.root, "push", "-q", "origin", "HEAD:refs/heads/main")
    clone_root = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "-b", "main", str(origin), str(clone_root))
    # The clone has its own copy of the entry and of the key, in its own key directory.
    (clone_root / ".sidecar").mkdir()
    shutil.copy2(standard.root / ".sidecar" / (rid + ".enc"), clone_root / ".sidecar" / (rid + ".enc"))
    first_keys = sidecar.key_store(standard.root).primary.path
    clone_keys = tmp_path / "clone-keys"
    clone_keys.mkdir()
    shutil.copy2(first_keys / ("rec-%s.key" % rid), clone_keys / ("rec-%s.key" % rid))
    # The first clone erases and pushes the tombstone.
    standard.erase(rid, confirm_as_person=True)
    git(standard.root, "push", "-q", "origin", "HEAD:refs/heads/main")
    # The second clone pulls it; its local key and entry are still there.
    git(clone_root, "pull", "-q", "origin", "main")
    monkeypatch.setenv("TENDMEM_KEY_DIR", str(clone_keys))
    clone = Store(clone_root, clock=clock)
    head = git(clone_root, "rev-parse", "HEAD")
    result = clone.erase(rid, confirm_as_person=True)
    assert result.local_cleanup and result.key_status == {rid: "destroyed"}
    assert not (clone_keys / ("rec-%s.key" % rid)).exists()
    assert not (clone_root / ".sidecar" / (rid + ".enc")).exists()
    assert git(clone_root, "rev-parse", "HEAD") == head  # no new commit
    assert git(clone_root, "status", "--porcelain").strip() == ""
    with pytest.raises(StoreError, match="already erased"):
        clone.erase(rid, confirm_as_person=True)


# ------------------------------- round 4: local cleanup trusts only what HEAD holds


def forge_tombstone(store, rid, commit):
    """An erased stub for rid written by hand: no erase ran, no receipt."""
    from tendmemory.recordfile import render_record_file

    src = store.root / "records" / (rid + ".md")
    stub, _ = split_record_file(read_text(src))
    stub["status"] = "erased"
    stub.pop("sidecar", None)
    stub["erasure"] = {"at": "2026-12-07T12:00:00Z", "by": "owner"}
    (store.root / "history" / (rid + ".md")).write_text(render_record_file(stub, ""), encoding="utf-8",
                                                         newline="\n")
    src.unlink()
    if commit:
        git(store.root, "add", "-A")
        git(store.root, "commit", "-q", "-m", "test: hand-written tombstone")


@pytest.mark.parametrize("commit", [False, True], ids=["uncommitted", "committed-without-receipt"])
def test_local_cleanup_refuses_a_tombstone_head_does_not_back(standard, person, commit):
    rid = standard.capture(sensitive_input()).id
    key_file = sidecar.key_store(standard.root).primary.path / ("rec-%s.key" % rid)
    forge_tombstone(standard, rid, commit)
    head = git(standard.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError, match="HEAD"):
        standard.erase(rid, confirm_as_person=True)
    assert entry_exists(standard, rid) and key_file.exists()
    assert git(standard.root, "rev-parse", "HEAD") == head


def test_local_cleanup_refuses_when_the_stub_differs_from_head(standard, person):
    import shutil

    rid = standard.capture(sensitive_input()).id
    enc = standard.root / ".sidecar" / (rid + ".enc")
    key_file = sidecar.key_store(standard.root).primary.path / ("rec-%s.key" % rid)
    saved = {p: p.read_bytes() for p in (enc, key_file)}
    standard.erase(rid, confirm_as_person=True)
    # This machine still holds a copy of the entry and key; HEAD has the real erase and its receipt.
    for p, data in saved.items():
        p.write_bytes(data)
    stub_path = standard.root / "history" / (rid + ".md")
    committed = stub_path.read_bytes()
    stub_path.write_bytes(committed.replace(b"status: erased", b"status: erased\n# edited", 1))
    assert git(standard.root, "status", "--porcelain").strip()
    head = git(standard.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError, match="differs from HEAD"):
        standard.erase(rid, confirm_as_person=True)
    assert enc.exists() and key_file.exists()
    # Put the stub back as HEAD holds it and the cleanup goes through, with no commit.
    stub_path.write_bytes(committed)
    result = standard.erase(rid, confirm_as_person=True)
    assert result.local_cleanup and result.key_status == {rid: "destroyed"}
    assert not enc.exists() and not key_file.exists()
    assert git(standard.root, "rev-parse", "HEAD") == head


# --------------------- after merging stage 2: erase and scrub receipts count as kernel receipts


def receipt_problems(store):
    report = store.doctor()
    return [e for e in report.errors + report.warnings if "counts for nothing" in e]


def test_erase_receipts_count_as_kernel_receipts(standard, person):
    from test_erase import add_derived_child, plant_references

    parent = standard.capture(sensitive_input()).id
    child = add_derived_child(standard, parent)
    plant_references(standard, parent)
    result = standard.erase(parent, confirm_as_person=True)
    assert result.cascade == [child] and result.purged
    assert receipt_problems(standard) == []


def test_scrub_receipts_count_as_kernel_receipts(standard, person, leaked):
    standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert receipt_problems(standard) == []
