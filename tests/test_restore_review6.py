"""Sixth review round on restore: restore-recover proves what it removes
(the restore's own write set, never the marker alone), checks every path
component for links, resets HEAD only to the exact restore commit, and a
publish never leaves a half-written file in place."""
import errno
import json
import os
import shutil
import subprocess

import pytest

from test_restore_review import approve, bundle_of, fixture_files, project_store  # noqa: F401
from tendmemory import recordfile
from tendmemory import restore as restore_mod
from tendmemory.store import Store, StoreError, sha256_bytes

RID = "staging-db-flaky-mondays"


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True,
                          stdin=subprocess.DEVNULL).stdout.strip()


def commit(root, msg):
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--no-verify",
        "-m", msg)


def record_files(store):
    return sorted(p.name for d in ("records", "review", "history") for p in (store.root / d).glob("*.md"))


def snapshot(store):
    """Every file under the store, .git's restore bookkeeping included."""
    out = {}
    for p in sorted(store.root.rglob("*")):
        rel = p.relative_to(store.root).as_posix()
        if p.is_file() and (not rel.startswith(".git/") or "tendmem-restore" in rel):
            out[rel] = p.read_bytes()
    return out, git(store.root, "rev-parse", "HEAD")


def killed_at(store, point, monkeypatch=None):
    """A restore whose process dies at a checkpoint: no rollback runs."""
    class Killed(BaseException):
        pass

    def checkpoint(name):
        if name == point:
            raise Killed()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(restore_mod, "_checkpoint", checkpoint)
        mp.setattr(restore_mod, "_roll_back", lambda *a, **k: False)
        with pytest.raises(Killed):
            store.restore(bundle_of(fixture_files("no-source/default")), confirm_as_person=True)
    assert restore_mod.marker_path(store.root).exists()


def recovers_cleanly(store, before_head):
    store.restore_recover(confirm_as_person=True)
    assert not restore_mod.marker_path(store.root).exists()
    assert git(store.root, "rev-parse", "HEAD") == before_head
    assert record_files(store) == []
    assert git(store.root, "status", "--porcelain") == ""
    leftovers = [p.name for p in store.root.rglob(".*.tendmem-restore-*")]
    assert leftovers == []
    assert Store(store.root, clock=store.clock).restore(
        bundle_of(fixture_files("no-source/default")), confirm_as_person=True).restored


# ---------------------------------------------- 1. deletion provenance

def test_a_crafted_marker_naming_an_unrelated_record_changes_nothing(tmp_path, approve):
    store = project_store(tmp_path / "s")
    store.restore(bundle_of(fixture_files("no-source/default")), confirm_as_person=True)
    root = store.root
    rel = "records/%s.md" % RID
    marker = restore_mod.marker_path(root)
    # Names one record of a finished restore, with its true digest and the
    # restore commit's parent: the marker alone would allow both a reset and
    # the removal.
    marker.write_text(json.dumps({"head": git(root, "rev-parse", "HEAD^"), "paths": [rel],
                                  "files": {rel: sha256_bytes((root / rel).read_bytes())}}),
                      encoding="utf-8")
    before = snapshot(store)
    with pytest.raises(StoreError, match="marker stays"):
        store.restore_recover(confirm_as_person=True)
    assert snapshot(store) == before


def test_a_crafted_marker_at_head_changes_nothing(tmp_path, approve):
    store = project_store(tmp_path / "s")
    store.restore(bundle_of(fixture_files("no-source/default")), confirm_as_person=True)
    root = store.root
    rel = "records/%s.md" % RID
    restore_mod.marker_path(root).write_text(json.dumps(
        {"head": git(root, "rev-parse", "HEAD"), "paths": [rel],
         "files": {rel: sha256_bytes((root / rel).read_bytes())}}), encoding="utf-8")
    before = snapshot(store)
    with pytest.raises(StoreError, match="marker stays"):
        store.restore_recover(confirm_as_person=True)
    assert snapshot(store) == before


def _dir_link(link, target):
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


def test_a_linked_parent_directory_is_refused(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at(store, "committed")
    outside = tmp_path / "outside"
    shutil.move(str(store.root / "records"), str(outside))
    _dir_link(store.root / "records", outside)
    kept = sorted(p.name for p in outside.iterdir())
    assert kept
    with pytest.raises(StoreError, match="link") as exc:
        store.restore_recover(confirm_as_person=True)
    assert "marker stays" in str(exc.value)
    assert sorted(p.name for p in outside.iterdir()) == kept
    assert restore_mod.marker_path(store.root).exists()


# ---------------------------------------------------- 2. HEAD identity

def test_an_unrelated_commit_with_the_same_parent_is_refused(tmp_path, approve):
    """No restore commit recorded: HEAD's tree must add exactly the marker's
    files with their digests. A forged `tendmem restore:` commit on the same
    parent that leaves one out is refused."""
    store = project_store(tmp_path / "s")
    killed_at(store, "committed")
    root = store.root
    git(root, "reset", "-q", "--soft", "HEAD^")
    git(root, "reset", "-q", "--", "records/%s.md" % RID)
    commit(root, "tendmem restore: 2 records")
    before = snapshot(store)
    with pytest.raises(StoreError, match="marker stays"):
        store.restore_recover(confirm_as_person=True)
    assert snapshot(store) == before


def test_a_commit_other_than_the_recorded_one_is_refused(tmp_path, approve):
    """The restore commit recorded: reset only to that exact SHA. A commit
    with the same parent, tree and subject but another SHA is refused."""
    store = project_store(tmp_path / "s")
    killed_at(store, "recorded")
    root = store.root
    info = json.loads(restore_mod.marker_path(root).read_text(encoding="utf-8"))
    assert info["commit"] == git(root, "rev-parse", "HEAD")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--amend",
        "--no-verify", "-m", "tendmem restore: 3 records\n\nforged")
    before = snapshot(store)
    with pytest.raises(StoreError, match="marker stays"):
        store.restore_recover(confirm_as_person=True)
    assert snapshot(store) == before


@pytest.mark.parametrize("point", ["published", "commit", "committed", "recorded"])
def test_recover_after_a_kill_at_each_late_point(tmp_path, approve, point):
    store = project_store(tmp_path / "s")
    before = git(store.root, "rev-parse", "HEAD")
    killed_at(store, point)
    recovers_cleanly(store, before)


# ------------------------------------------- 3. atomic, exclusive publish

def test_a_kill_in_the_middle_of_a_write_then_recover(tmp_path, approve, monkeypatch):
    store = project_store(tmp_path / "s")
    before = git(store.root, "rev-parse", "HEAD")

    class Killed(BaseException):
        pass

    calls = []

    def half_then_die(fd, data):
        # Only a record's publish: the epoch writes go through here too.
        if bytes(data[:3]) == b"---":
            calls.append(1)
        if bytes(data[:3]) == b"---" and len(calls) == 2:
            os.write(fd, bytes(data)[: len(data) // 2])
            raise Killed()
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(recordfile, "_write_fd", half_then_die)
        mp.setattr(restore_mod, "_roll_back", lambda *a, **k: False)
        with pytest.raises(Killed):
            store.restore(bundle_of(fixture_files("no-source/default")), confirm_as_person=True)
    info = json.loads(restore_mod.marker_path(store.root).read_text(encoding="utf-8"))
    # No destination exists half-written: each is absent or whole.
    for rel, digest in info["files"].items():
        p = store.root / rel
        assert not p.exists() or sha256_bytes(p.read_bytes()) == digest, rel
    assert list(store.root.rglob(".*.tendmem-restore-*")), "the half-written temporary file is kept"
    recovers_cleanly(store, before)


def test_rollback_removes_the_temporary_file(tmp_path, approve, monkeypatch):
    store = project_store(tmp_path / "s")
    calls = []

    def half_then_fail(fd, data):
        # Only a record's publish: the epoch writes go through here too.
        if bytes(data[:3]) == b"---":
            calls.append(1)
        if bytes(data[:3]) == b"---" and len(calls) == 2:
            os.write(fd, bytes(data)[: len(data) // 2])
            raise OSError(errno.ENOSPC, "No space left on device")
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]

    monkeypatch.setattr(recordfile, "_write_fd", half_then_fail)
    with pytest.raises(StoreError, match="nothing was kept"):
        store.restore(bundle_of(fixture_files("no-source/default")), confirm_as_person=True)
    assert list(store.root.rglob(".*.tendmem-restore-*")) == []
    assert record_files(store) == [] and not restore_mod.marker_path(store.root).exists()


def test_a_crafted_marker_with_a_staging_directory_that_lacks_the_file_changes_nothing(tmp_path, approve):
    store = project_store(tmp_path / "s")
    store.restore(bundle_of(fixture_files("no-source/default")), confirm_as_person=True)
    root = store.root
    rel = "records/%s.md" % RID
    nonce = "0" * 32
    staging = root / ".git" / ("tendmem-restore-" + nonce)
    (staging / "records").mkdir(parents=True)
    (staging / "records" / "other.md").write_bytes(b"x")
    restore_mod.marker_path(root).write_text(json.dumps(
        {"head": git(root, "rev-parse", "HEAD"), "paths": [rel], "staging": staging.name, "nonce": nonce, "published": [rel],
         "files": {rel: sha256_bytes((root / rel).read_bytes())}}), encoding="utf-8")
    before = snapshot(store)
    with pytest.raises(StoreError, match="not in the staging set"):
        store.restore_recover(confirm_as_person=True)
    assert snapshot(store) == before


def test_a_marker_naming_a_file_the_recorded_commit_did_not_add_changes_nothing(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at(store, "recorded")
    root = store.root
    other = "records/someone-elses-note.md"
    (root / other).write_bytes(b"not the restore's\n")
    marker = restore_mod.marker_path(root)
    info = json.loads(marker.read_text(encoding="utf-8"))
    info["files"][other] = sha256_bytes(b"not the restore's\n")
    info["paths"].append(other)
    marker.write_text(json.dumps(info), encoding="utf-8")
    before = snapshot(store)
    with pytest.raises(StoreError, match="someone-elses-note"):
        store.restore_recover(confirm_as_person=True)
    assert snapshot(store) == before
