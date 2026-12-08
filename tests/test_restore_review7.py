"""Seventh review round on restore: one random nonce per restore ties the
marker, the staging directory, every temporary file and the restore commit
together, recovery acts only when all four agree, and recovery's own steps
are ordered so a failure at any of them can be retried."""
import errno
import json
import re

import pytest

from test_restore_review import approve, bundle_of, fixture_files, project_store  # noqa: F401
from test_restore_review6 import git, killed_at, record_files, snapshot
from tendmemory import restore as restore_mod
from tendmemory.store import Store, StoreError

RID = "staging-db-flaky-mondays"
NONCE = re.compile(r"^[0-9a-f]{32}$")


def marker_info(store):
    return json.loads(restore_mod.marker_path(store.root).read_text(encoding="utf-8"))


def staging_dirs(store):
    return sorted(p.name for p in (store.root / ".git").iterdir() if p.name.startswith("tendmem-restore-"))


def clean_and_restorable(store, before_head):
    assert not restore_mod.marker_path(store.root).exists()
    assert git(store.root, "rev-parse", "HEAD") == before_head
    assert record_files(store) == []
    assert git(store.root, "status", "--porcelain") == ""
    assert Store(store.root, clock=store.clock).restore(
        bundle_of(fixture_files("no-source/default")), confirm_as_person=True).restored


# --------------------------------------------------------- 1. the nonce

def test_one_nonce_ties_marker_staging_temp_files_and_commit(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at(store, "recorded")
    info = marker_info(store)
    nonce = info["nonce"]
    assert NONCE.fullmatch(nonce)
    assert info["staging"] == "tendmem-restore-" + nonce
    assert staging_dirs(store) == ["tendmem-restore-" + nonce]
    message = git(store.root, "log", "-1", "--format=%B")
    assert "Tendmem-Restore: %s" % nonce in message.splitlines()


def test_each_restore_has_its_own_nonce(tmp_path, approve):
    nonces = set()
    for name in ("a", "b"):
        store = project_store(tmp_path / name)
        killed_at(store, "marked")
        nonces.add(marker_info(store)["nonce"])
    assert len(nonces) == 2


def test_a_marker_without_a_nonce_changes_nothing(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at(store, "committed")
    marker = restore_mod.marker_path(store.root)
    info = marker_info(store)
    del info["nonce"]
    marker.write_text(json.dumps(info), encoding="utf-8")
    before = snapshot(store)
    with pytest.raises(StoreError, match="nonce"):
        store.restore_recover(confirm_as_person=True)
    assert snapshot(store) == before


def test_a_landed_commit_without_the_nonce_trailer_changes_nothing(tmp_path, approve):
    """No commit id recorded, and HEAD's tree is exactly the restore's, but
    its message does not carry this restore's nonce."""
    store = project_store(tmp_path / "s")
    killed_at(store, "committed")
    git(store.root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--amend",
        "--no-verify", "-m", "tendmem restore: 3 records")
    before = snapshot(store)
    with pytest.raises(StoreError, match="nonce"):
        store.restore_recover(confirm_as_person=True)
    assert snapshot(store) == before


def test_a_staging_name_that_disagrees_with_the_nonce_changes_nothing(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at(store, "published")
    marker = restore_mod.marker_path(store.root)
    info = marker_info(store)
    info["nonce"] = "f" * 32
    marker.write_text(json.dumps(info), encoding="utf-8")
    before = snapshot(store)
    with pytest.raises(StoreError, match="nonce"):
        store.restore_recover(confirm_as_person=True)
    assert snapshot(store) == before


# ------------------------------------ 2. temporary files carry the nonce

def test_an_empty_user_file_at_the_old_temporary_name_survives(tmp_path, approve):
    store = project_store(tmp_path / "s")
    before = git(store.root, "rev-parse", "HEAD")
    killed_at(store, "published")
    user_file = store.root / "records" / (".%s.md.tendmem-restore" % RID)
    user_file.write_bytes(b"")
    store.restore_recover(confirm_as_person=True)
    assert user_file.exists() and user_file.read_bytes() == b""
    user_file.unlink()
    clean_and_restorable(store, before)


def test_a_temporary_file_with_another_nonce_survives(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at(store, "published")
    other = store.root / "records" / (".%s.md.tendmem-restore-%s" % (RID, "e" * 32))
    other.write_bytes(b"")
    store.restore_recover(confirm_as_person=True)
    assert other.exists()


# ------------------------------------ 3. recovery's own steps, retried

FINAL_STEPS = ["recover-reset", "recover-remove", "recover-epoch", "recover-marker"]


@pytest.mark.parametrize("point", FINAL_STEPS)
def test_a_failure_at_each_final_step_can_be_retried(tmp_path, approve, monkeypatch, point):
    store = project_store(tmp_path / "s")
    before = git(store.root, "rev-parse", "HEAD")
    killed_at(store, "recorded")
    hits = []

    def checkpoint(name):
        if name == point and not hits:
            hits.append(name)
            raise OSError(errno.EIO, "fault at %s" % name)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(restore_mod, "_checkpoint", checkpoint)
        with pytest.raises(StoreError, match="marker stays"):
            store.restore_recover(confirm_as_person=True)
    assert hits == [point]
    assert restore_mod.marker_path(store.root).exists()
    store.restore_recover(confirm_as_person=True)
    assert staging_dirs(store) == []
    clean_and_restorable(store, before)


def test_staging_left_by_a_failed_cleanup_is_reported_and_cleared(tmp_path, approve, monkeypatch):
    store = project_store(tmp_path / "s")
    before = git(store.root, "rev-parse", "HEAD")
    killed_at(store, "recorded")
    nonce = marker_info(store)["nonce"]

    def checkpoint(name):
        if name == "recover-staging":
            raise OSError(errno.EIO, "fault removing staging")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(restore_mod, "_checkpoint", checkpoint)
        store.restore_recover(confirm_as_person=True)  # the store is recovered
    assert not restore_mod.marker_path(store.root).exists()
    assert staging_dirs(store) == ["tendmem-restore-" + nonce]
    report = Store(store.root, clock=store.clock).doctor()
    assert report.errors == []
    assert any("tendmem-restore-" + nonce in w and "restore-recover" in w for w in report.warnings)
    # With no marker, restore-recover clears what restore left in .git.
    store.restore_recover(confirm_as_person=True)
    assert staging_dirs(store) == []
    clean_and_restorable(store, before)


def test_recover_without_a_marker_leaves_other_git_entries(tmp_path, approve):
    store = project_store(tmp_path / "s")
    odd = store.root / ".git" / "tendmem-restore-notanonce"
    odd.mkdir()
    with pytest.raises(StoreError, match="no unfinished restore"):
        store.restore_recover(confirm_as_person=True)
    assert odd.is_dir()
