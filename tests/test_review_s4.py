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

    def add_then_fail(self, paths, message, dates=None):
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
