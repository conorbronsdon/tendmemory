"""Tenth review round on restore-recover: the file being published counts
as the restore's only by file identity (the temporary file's device and
inode, which a rename or link keeps), never by content alone."""
import json
import os

import pytest

from test_restore_review import approve, bundle_of, fixture_files, project_store  # noqa: F401
from test_restore_review6 import git
from test_restore_review8 import killed_at_nth
from test_restore_review9 import recovered_and_restorable
from tendmemory import restore as restore_mod


def marker_info(store):
    return json.loads(restore_mod.marker_path(store.root).read_text(encoding="utf-8"))


def killed_entering_publish(store, n):
    """A restore killed as it enters the nth publish, before that file's
    temporary file exists."""
    class Killed(BaseException):
        pass

    real, calls = restore_mod._publish, []

    def publish(*a, **k):
        calls.append(1)
        if len(calls) == n:
            raise Killed()
        return real(*a, **k)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(restore_mod, "_publish", publish)
        mp.setattr(restore_mod, "_roll_back", lambda *a, **k: False)
        with pytest.raises(Killed):
            store.restore(bundle_of(fixture_files("no-source/default")), confirm_as_person=True)


def test_a_user_copy_where_restore_never_created_a_temporary_file_survives(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_entering_publish(store, 2)
    info = marker_info(store)
    planned = [rel for rel in info["paths"] if rel not in info["published"]]
    rel = planned[0]
    temp = restore_mod.publish_temp(store.root / rel, info["nonce"])
    assert not temp.exists() and not (store.root / rel).exists()
    same = (store.root / ".git" / info["staging"] / rel).read_bytes()
    (store.root / rel).write_bytes(same)  # the user's identical copy
    store.restore_recover(confirm_as_person=True)
    assert (store.root / rel).read_bytes() == same
    assert not (store.root / info["published"][0]).exists()
    assert not restore_mod.marker_path(store.root).exists()


def test_publishing_is_recorded_with_the_temporary_files_identity(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at_nth(store, "moved", 1)
    publishing = marker_info(store)["publishing"]
    assert set(publishing) == {"path", "dev", "ino"} and publishing["ino"]
    st = os.stat(store.root / publishing["path"])
    assert (st.st_dev, st.st_ino) == (publishing["dev"], publishing["ino"])


def test_a_moved_file_replaced_by_an_identical_copy_is_left(tmp_path, approve):
    """Same bytes, another file: content alone never counts."""
    store = project_store(tmp_path / "s")
    killed_at_nth(store, "moved", 1)
    rel = marker_info(store)["publishing"]["path"]
    dest = store.root / rel
    same = dest.read_bytes()
    if os.name != "nt":
        # Pin the inode throughout the move-to-marker crash window even
        # on filesystems that immediately recycle unlinked inode numbers.
        temp = restore_mod.publish_temp(dest, marker_info(store)["nonce"])
        assert temp.samefile(dest)
    dest.unlink()
    dest.write_bytes(same)
    store.restore_recover(confirm_as_person=True)
    assert dest.read_bytes() == same
    assert not restore_mod.marker_path(store.root).exists()


@pytest.mark.parametrize("n", [1, 2])
def test_a_crash_after_the_move_is_still_recovered(tmp_path, approve, n):
    store = project_store(tmp_path / "s")
    before = git(store.root, "rev-parse", "HEAD")
    killed_at_nth(store, "moved", n)
    store.restore_recover(confirm_as_person=True)
    recovered_and_restorable(store, before)
