"""Ninth review round on restore-recover: a file moved into place before the
marker recorded it is still recovered, and a same-second amend before the
commit id was recorded is refused unless it changed nothing."""
import json
import os
import subprocess

import pytest

from test_restore_review import approve, bundle_of, fixture_files, project_store  # noqa: F401
from test_restore_review6 import git, killed_at, record_files, snapshot
from test_restore_review8 import killed_at_nth
from tendmemory import restore as restore_mod
from tendmemory.store import Store, StoreError

RID = "staging-db-flaky-mondays"


def marker_info(store):
    return json.loads(restore_mod.marker_path(store.root).read_text(encoding="utf-8"))


def recovered_and_restorable(store, before):
    assert not restore_mod.marker_path(store.root).exists()
    assert git(store.root, "rev-parse", "HEAD") == before
    assert record_files(store) == []
    assert git(store.root, "status", "--porcelain") == ""
    assert list(store.root.rglob(".*.tendmem-restore-*")) == []
    assert Store(store.root, clock=store.clock).restore(
        bundle_of(fixture_files("no-source/default")), confirm_as_person=True).restored


# ------------------------------- 1. moved, but not yet recorded as published

@pytest.mark.parametrize("n", [1, 2])
def test_a_kill_between_the_move_and_the_marker_update_is_recovered(tmp_path, approve, n):
    store = project_store(tmp_path / "s")
    before = git(store.root, "rev-parse", "HEAD")
    killed_at_nth(store, "moved", n)
    info = marker_info(store)
    moving = info["publishing"]["path"]
    assert moving and moving not in info["published"]
    assert (store.root / moving).exists()  # in place, though the marker does not say published
    store.restore_recover(confirm_as_person=True)
    recovered_and_restorable(store, before)


def test_a_kill_before_the_move_leaves_the_destination_alone(tmp_path, approve):
    """The temporary file is still there, so the move never happened: only
    the temporary file is removed, and a file at the destination is not
    restore's."""
    store = project_store(tmp_path / "s")

    class Killed(BaseException):
        pass

    real_rename, real_link = os.rename, getattr(os, "link", None)

    def die(*a, **k):
        raise Killed()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(restore_mod.os, "rename" if os.name == "nt" else "link", die)
        mp.setattr(restore_mod, "_roll_back", lambda *a, **k: False)
        with pytest.raises(Killed):
            store.restore(bundle_of(fixture_files("no-source/default")), confirm_as_person=True)
    info = marker_info(store)
    moving = info["publishing"]["path"]
    temp = restore_mod.publish_temp(store.root / moving, info["nonce"])
    assert temp.exists() and not (store.root / moving).exists()
    staged = (store.root / ".git" / info["staging"] / moving).read_bytes()
    (store.root / moving).write_bytes(staged)  # someone else's identical copy appears
    store.restore_recover(confirm_as_person=True)
    assert not temp.exists()
    assert (store.root / moving).read_bytes() == staged


# --------------------------------------------- 2. same-second amends

def amend_same_second(store, *args, message=None):
    info = marker_info(store)
    who = git(store.root, "log", "-1", "--format=%cn%n%ce").splitlines()
    env = dict(os.environ, GIT_COMMITTER_DATE=restore_mod._git_date(info["commit_time"]),
               GIT_COMMITTER_NAME=who[0], GIT_COMMITTER_EMAIL=who[1])
    cmd = ["git", "commit", "-q", "--amend", "--no-verify", "--allow-empty"]
    cmd += ["-m", message] if message is not None else ["--no-edit"]
    subprocess.run(cmd + list(args), cwd=store.root, env=env, check=True, capture_output=True,
                   stdin=subprocess.DEVNULL)
    assert git(store.root, "log", "-1", "--format=%ct") == str(restore_mod.commit_epoch(info["commit_time"]))


def test_a_same_second_amend_that_changes_nothing_is_the_same_commit(tmp_path, approve):
    store = project_store(tmp_path / "s")
    before = git(store.root, "rev-parse", "HEAD")
    killed_at(store, "committed")
    landed = git(store.root, "rev-parse", "HEAD")
    amend_same_second(store)
    assert git(store.root, "rev-parse", "HEAD") == landed
    store.restore_recover(confirm_as_person=True)
    recovered_and_restorable(store, before)


def test_a_same_second_amend_that_changes_the_tree_is_refused(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at(store, "committed")
    git(store.root, "rm", "-q", "--cached", "records/%s.md" % RID)
    amend_same_second(store)
    before = snapshot(store)
    with pytest.raises(StoreError, match="exactly"):
        store.restore_recover(confirm_as_person=True)
    assert snapshot(store) == before


def test_a_same_second_amend_that_drops_the_trailer_is_refused(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at(store, "committed")
    amend_same_second(store, message="tendmem restore: 3 records")
    before = snapshot(store)
    with pytest.raises(StoreError, match="nonce"):
        store.restore_recover(confirm_as_person=True)
    assert snapshot(store) == before


def test_a_same_second_amend_that_keeps_the_trailer_but_changes_the_message_is_refused(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at(store, "committed")
    message = git(store.root, "log", "-1", "--format=%B")
    amend_same_second(store, message="something else entirely\n\n" + message)
    before = snapshot(store)
    with pytest.raises(StoreError, match="message"):
        store.restore_recover(confirm_as_person=True)
    assert snapshot(store) == before
