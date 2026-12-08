"""Eighth review round on restore-recover: a staging manifest proves a
markerless staging directory is a restore's; recovery removes only files the
marker records as published and unstages only index entries holding the
restore's own blob; a git failure is a step failure; and a commit amended
before its id was recorded is refused by its committer date."""
import json
import subprocess

import pytest

from test_restore_review import approve, bundle_of, fixture_files, project_store  # noqa: F401
from test_restore_review6 import git, killed_at, snapshot
from tendmemory import restore as restore_mod
from tendmemory.store import Store, StoreError, sha256_bytes

RID = "staging-db-flaky-mondays"


def marker_info(store):
    return json.loads(restore_mod.marker_path(store.root).read_text(encoding="utf-8"))


def staging_dirs(store):
    return sorted(p.name for p in (store.root / ".git").iterdir() if p.name.startswith("tendmem-restore-"))


def killed_at_nth(store, point, n):
    """A restore killed at the nth time it reaches a checkpoint."""
    class Killed(BaseException):
        pass

    seen = []

    def checkpoint(name):
        if name == point:
            seen.append(name)
            if len(seen) == n:
                raise Killed()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(restore_mod, "_checkpoint", checkpoint)
        mp.setattr(restore_mod, "_roll_back", lambda *a, **k: False)
        with pytest.raises(Killed):
            store.restore(bundle_of(fixture_files("no-source/default")), confirm_as_person=True)


# --------------------------------------------- 1. the staging manifest

def test_staging_starts_with_a_manifest_naming_its_nonce(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at(store, "marked")
    info = marker_info(store)
    manifest = store.root / ".git" / info["staging"] / ".tendmem-staging.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["nonce"] == info["nonce"]
    assert sorted(data["paths"]) == sorted(info["paths"])


def test_a_look_alike_staging_directory_is_reported_and_left_alone(tmp_path, approve):
    store = project_store(tmp_path / "s")
    backup = store.root / ".git" / ("tendmem-restore-" + "a" * 32)
    (backup / "records").mkdir(parents=True)
    (backup / "records" / "keep.md").write_text("a backup\n", encoding="utf-8")
    report = Store(store.root, clock=store.clock).doctor()
    assert any(backup.name in w and "leaves it alone" in w for w in report.warnings)
    with pytest.raises(StoreError, match="no unfinished restore"):
        store.restore_recover(confirm_as_person=True)
    assert (backup / "records" / "keep.md").read_text(encoding="utf-8") == "a backup\n"
    # A manifest whose nonce is not the directory's name does not count.
    (backup / ".tendmem-staging.json").write_text(json.dumps({"nonce": "b" * 32, "paths": []}),
                                                  encoding="utf-8")
    with pytest.raises(StoreError, match="no unfinished restore"):
        store.restore_recover(confirm_as_person=True)
    assert backup.is_dir()


# ------------------------------------------- 2. published files and the index

def test_the_marker_records_each_file_as_it_is_published(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at_nth(store, "publish", 2)
    info = marker_info(store)
    assert len(info["published"]) == 1 and info["published"][0] in info["paths"]


def test_a_byte_identical_user_copy_at_an_unpublished_path_survives(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at_nth(store, "publish", 2)
    info = marker_info(store)
    unpublished = [rel for rel in info["paths"] if rel not in info["published"]]
    staging = store.root / ".git" / info["staging"]
    rel = unpublished[0]
    copy = store.root / rel
    same = (staging / rel).read_bytes()
    copy.write_bytes(same)  # the user's own, identical bytes
    store.restore_recover(confirm_as_person=True)
    assert copy.read_bytes() == same
    assert not (store.root / info["published"][0]).exists()
    assert not restore_mod.marker_path(store.root).exists()


def test_other_staged_content_is_left_and_reported(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at(store, "committed")
    root = store.root
    rel = "records/%s.md" % RID
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=root, input=b"the user's staged text\n",
                          capture_output=True, check=True).stdout.decode().strip()
    git(root, "update-index", "--cacheinfo", "100644,%s,%s" % (blob, rel))
    result = store.restore_recover(confirm_as_person=True)
    assert rel in result.left_staged
    staged = git(root, "ls-files", "-s", "--", rel).split()
    assert staged[1] == blob
    assert not restore_mod.marker_path(root).exists()


def test_a_locked_index_is_a_step_failure_and_a_retry_works(tmp_path, approve):
    store = project_store(tmp_path / "s")
    before = git(store.root, "rev-parse", "HEAD")
    killed_at(store, "committed")
    lock = store.root / ".git" / "index.lock"
    lock.write_bytes(b"")
    with pytest.raises(StoreError, match="step 5") as exc:
        store.restore_recover(confirm_as_person=True)
    assert "marker stays" in str(exc.value)
    assert restore_mod.marker_path(store.root).exists()
    assert list((store.root / "records").glob("*.md"))  # nothing removed past the failed git step
    lock.unlink()
    store.restore_recover(confirm_as_person=True)
    assert git(store.root, "rev-parse", "HEAD") == before
    assert git(store.root, "status", "--porcelain") == ""


# ------------------------------------- 3. the commit time in the marker

def test_the_marker_records_the_commit_time_before_committing(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at(store, "committed")
    info = marker_info(store)
    assert "commit" not in info and info["commit_time"]
    assert git(store.root, "log", "-1", "--format=%ct") == str(restore_mod.commit_epoch(info["commit_time"]))


def test_an_amend_before_the_id_was_recorded_is_refused(tmp_path, approve):
    store = project_store(tmp_path / "s")
    killed_at(store, "committed")
    git(store.root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--amend",
        "--no-edit", "--no-verify")
    before = snapshot(store)
    with pytest.raises(StoreError, match="committer date"):
        store.restore_recover(confirm_as_person=True)
    assert snapshot(store) == before
