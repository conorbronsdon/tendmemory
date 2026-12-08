"""Slice B's read paths and the restore marker: get, why, recall, history,
check and impact refuse while a restore is unfinished, including when the
marker appears partway through a read, and none of them reads a receipt."""
import subprocess

import pytest

from tendmemory import restore as restore_mod
from tendmemory.store import StoreError

RID = "staging-db-flaky-mondays"


@pytest.fixture
def store(tmp_path):
    from tendmemory.evalsupport import restore_fixture

    s, _ = restore_fixture(tmp_path / "fx", "no-source/default")
    repo = tmp_path / "src"
    repo.mkdir()
    (repo / "README.md").write_text("source\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, stdin=subprocess.DEVNULL)
    s.source_repo = repo
    return s


def _reads(store):
    from tendmemory import checking, history, recall

    repo = store.source_repo
    return {
        "why": lambda: history.why(store, RID),
        "history": lambda: history.history(store, RID),
        "recall": lambda: recall.recall(store, "staging database mondays"),
        "check": lambda: checking.check_all(store, repo),
        "check --since": lambda: checking.check_since(store, "HEAD", repo),
        "impact": lambda: checking.diff_spans(store, "HEAD", "HEAD", repo),
    }


@pytest.mark.parametrize("name", ["why", "history", "recall", "check", "check --since", "impact"])
def test_slice_b_reads_refuse_while_the_marker_exists(store, name):
    restore_mod.marker_path(store.root).write_text("{}", encoding="utf-8")
    with pytest.raises(StoreError, match="restore did not finish"):
        _reads(store)[name]()


def test_get_refuses_while_the_marker_exists(store):
    restore_mod.marker_path(store.root).write_text("{}", encoding="utf-8")
    got = store.get(RID)
    assert got.record is None and any("restore did not finish" in r for r in got.reasons)


@pytest.mark.parametrize("name", ["why", "recall"])
def test_a_marker_that_appears_during_a_slice_b_read_refuses_it(store, monkeypatch, name):
    from tendmemory import store as store_mod

    _reads(store)[name]()  # served before the marker exists
    real = store_mod.eligibility_reasons

    def overlap(*a, **k):
        restore_mod.marker_path(store.root).write_text("{}", encoding="utf-8")
        return real(*a, **k)

    monkeypatch.setattr(store_mod, "eligibility_reasons", overlap)
    with pytest.raises(StoreError, match="restore did not finish"):
        _reads(store)[name]()


def test_slice_b_reads_never_open_a_receipt(store, monkeypatch):
    from tendmemory import recordfile

    real = recordfile.read_text
    opened = []

    def spy(path, *a, **k):
        opened.append(str(path).replace("\\", "/"))
        return real(path, *a, **k)

    for mod in ("store", "history", "recall", "checking", "restore"):
        m = __import__("tendmemory." + mod, fromlist=["x"])
        if hasattr(m, "read_text"):
            monkeypatch.setattr(m, "read_text", spy)
    store.get(RID)
    for name, read in _reads(store).items():
        read()
    assert opened and not [p for p in opened if "/receipts/" in p]
