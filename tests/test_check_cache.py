"""The disposable comparison cache should never determine whether a read succeeds."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from tendmemory import checks, recordfile

KEY = {"source_root": None, "sources": []}
AT = "2026-12-12T12:00:00Z"


def saved(store, name):
    cache = checks.ChecksFile(store.root)
    cache.record(name, KEY, checks.CHANGED, AT)
    cache.save()
    return cache


def test_discard_ambiguous_cache(sstore):
    cache = saved(sstore, "before")
    text = cache.path.read_text(encoding="utf-8")
    cache.path.write_text(text.replace('"version": 3', '"version": 2, "version": 3'), encoding="utf-8")
    assert checks.ChecksFile(sstore.root).last("before", KEY) is None


@pytest.mark.parametrize("which", ["path", "queue_path"])
def test_linked_cache_leaf_is_not_loaded_or_replaced(sstore, tmp_path, which):
    cache = saved(sstore, "before")
    path = getattr(cache, which)
    moved = tmp_path / "elsewhere.json"
    path.rename(moved)
    before = moved.read_bytes()
    try:
        path.symlink_to(moved)
    except OSError:
        pytest.skip("requires symlinks")
    fresh = checks.ChecksFile(sstore.root)
    if which == "path":
        assert fresh.last("before", KEY) is None
    else:
        assert not fresh.queue
    saved(sstore, "after")
    assert path.is_symlink() and moved.read_bytes() == before


def test_failed_cache_save_leaves_complete_previous_files(sstore, monkeypatch):
    cache = saved(sstore, "before")
    old = [p.read_bytes() for p in (cache.path, cache.queue_path)]

    def fail(*args):
        raise OSError("no room")

    monkeypatch.setattr(recordfile, "_write_fd", fail)
    saved(sstore, "after")
    assert old == [p.read_bytes() for p in (cache.path, cache.queue_path)]
    assert not list(cache.path.parent.rglob(".tendmem-*.tmp"))


def test_concurrent_snapshots_use_separate_staging_files(sstore):
    cache = saved(sstore, "before")
    scratch = cache.path.with_name("checks.json.tmp")
    scratch.write_bytes(b"unrelated")
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda n: saved(sstore, "record-%d" % n), range(10)))
    # A disposable snapshot is last-writer-wins. Every visible file must be complete.
    assert "before" in json.loads(cache.path.read_bytes())["records"]
    assert "before" in json.loads(cache.queue_path.read_bytes())
    assert scratch.read_bytes() == b"unrelated"
    assert not list(cache.path.parent.rglob(".tendmem-*.tmp"))


def test_a_momentary_sharing_conflict_does_not_empty_the_cache(sstore, monkeypatch):
    """Windows refuses to open a file while another process replaces it. Read
    as empty, the next save would drop the other entries and the queue."""
    saved(sstore, "before")
    real, refused = checks.read_text, set()

    def busy_once(path):
        if path not in refused:
            refused.add(path)
            raise PermissionError("being replaced")
        return real(path)

    monkeypatch.setattr(checks, "read_text", busy_once)
    cache = saved(sstore, "after")
    assert refused == {cache.path, cache.queue_path}
    assert set(json.loads(cache.path.read_bytes())["records"]) == {"before", "after"}
    assert set(json.loads(cache.queue_path.read_bytes())) == {"before", "after"}


def test_a_link_swapped_in_during_the_wait_is_not_followed(sstore, monkeypatch):
    """The link check holds for every attempt, not only the first."""
    from tendmemory import store

    saved(sstore, "before")
    real, reads = store.plain_file_under, []

    def refused(path):
        reads.append(path)
        raise PermissionError("being replaced")

    monkeypatch.setattr(checks, "read_text", refused)
    monkeypatch.setattr(store, "plain_file_under", lambda root, path: path not in reads and real(root, path))
    cache = checks.ChecksFile(sstore.root)
    assert reads == [cache.path, cache.queue_path]
    assert cache.last("before", KEY) is None and not cache.queue


def test_a_lock_that_outlasts_the_retries_does_not_empty_the_cache(sstore, monkeypatch):
    before = saved(sstore, "before")
    old = [p.read_bytes() for p in (before.path, before.queue_path)]

    def locked(path):
        raise PermissionError("still being replaced")

    with monkeypatch.context() as held:
        held.setattr(checks, "read_text", locked)
        cache = checks.ChecksFile(sstore.root)
    cache.record("after", KEY, checks.CHANGED, AT)
    cache.save()
    assert old == [p.read_bytes() for p in (cache.path, cache.queue_path)]
