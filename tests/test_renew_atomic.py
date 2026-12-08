"""Renewal writes records through the atomic replace (issue 19).

A short write (a full disk, say) during `renew` or `renew_by_person` must
leave every record file as it was, leave no temporary file behind, and
commit nothing."""
import errno
import os
from datetime import timedelta

import pytest

from tendmemory import person, recordfile
from tendmemory.store import StoreError

from conftest import git, selected_input


@pytest.fixture
def at_terminal(monkeypatch):
    def ask(prompt):
        return prompt.split("Type ", 1)[1].split(" to confirm", 1)[0]

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", ask)


def _short_write_on_record(monkeypatch, nth=1):
    """The nth record write (data starting with ---) writes half and fails."""
    calls = []

    def write(fd, data):
        if bytes(data[:3]) == b"---":
            calls.append(1)
            if len(calls) == nth:
                os.write(fd, bytes(data)[: len(data) // 2])
                raise OSError(errno.ENOSPC, "No space left on device")
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]

    monkeypatch.setattr(recordfile, "_write_fd", write)
    return calls


def _state(store):
    files = {p.relative_to(store.root).as_posix(): p.read_bytes()
             for p in store.root.rglob("*") if p.is_file() and ".git" not in p.parts}
    return files, git(store.root, "rev-parse", "HEAD")


def _no_temp_files(store):
    return [p for p in store.root.rglob(".tendmem-*") if ".git" not in p.parts] == []


def test_a_short_write_during_renew_leaves_the_record_whole(sstore, clock, monkeypatch):
    rid = sstore.capture(selected_input()).id
    clock.state["now"] += timedelta(days=100)
    before = _state(sstore)
    _short_write_on_record(monkeypatch)
    with pytest.raises((OSError, StoreError)):
        sstore.renew([rid])
    assert _state(sstore) == before
    assert _no_temp_files(sstore)
    assert git(sstore.root, "status", "--porcelain", "--untracked-files=all") == ""


def test_a_short_write_on_the_second_record_restores_the_first(sstore, clock, monkeypatch):
    first = sstore.capture(selected_input()).id
    second = sstore.capture(selected_input(subject="vendor/acme-hosting/approval-status-copy")).id
    clock.state["now"] += timedelta(days=100)
    before = _state(sstore)
    calls = _short_write_on_record(monkeypatch, nth=2)
    with pytest.raises((OSError, StoreError)):
        sstore.renew([first, second])
    assert len(calls) >= 2  # the first record was written before the second failed
    assert _state(sstore) == before
    assert _no_temp_files(sstore)
    assert git(sstore.root, "status", "--porcelain", "--untracked-files=all") == ""


def test_a_short_write_during_renew_by_person_leaves_the_record_whole(sstore, clock, monkeypatch, at_terminal):
    rid = sstore.capture(selected_input()).id
    before = _state(sstore)
    _short_write_on_record(monkeypatch)
    with pytest.raises((OSError, StoreError)):
        sstore.renew_by_person(rid, "2027-12-01", confirm_as_person=True)
    assert _state(sstore) == before
    assert _no_temp_files(sstore)
    assert git(sstore.root, "status", "--porcelain", "--untracked-files=all") == ""


def test_renew_still_writes_and_commits_when_nothing_fails(sstore, clock, at_terminal):
    first = sstore.capture(selected_input()).id
    second = sstore.capture(selected_input(subject="vendor/acme-hosting/approval-status-copy")).id
    clock.state["now"] += timedelta(days=100)
    assert sstore.renew([first, second])["renewed"] == [first, second]
    sstore.renew_by_person(first, "2028-01-01", confirm_as_person=True)
    assert sstore.load(first)[1]["review"]["next_review"] == "2028-01-01"
    assert _no_temp_files(sstore)
    assert git(sstore.root, "status", "--porcelain", "--untracked-files=all") == ""


def _failing_commit(monkeypatch):
    from tendmemory.store import Store

    def fail(self, paths, message, dates=None):
        _git_add(self.root, paths)
        raise StoreError("git commit failed")

    monkeypatch.setattr(Store, "_commit", fail)


def _git_add(root, paths):
    git(root, "add", "--", *[str(p) for p in paths])


def test_a_failed_commit_during_renew_puts_every_record_back(sstore, clock, monkeypatch):
    first = sstore.capture(selected_input()).id
    second = sstore.capture(selected_input(subject="vendor/acme-hosting/approval-status-copy")).id
    clock.state["now"] += timedelta(days=100)
    before = _state(sstore)
    _failing_commit(monkeypatch)
    with pytest.raises(StoreError):
        sstore.renew([first, second])
    assert _state(sstore) == before  # record bytes, and no receipt left behind
    assert _no_temp_files(sstore)
    assert git(sstore.root, "status", "--porcelain", "--untracked-files=all") == ""  # index too


def test_a_failed_commit_during_renew_by_person_puts_the_record_back(sstore, clock, monkeypatch, at_terminal):
    rid = sstore.capture(selected_input()).id
    before = _state(sstore)
    _failing_commit(monkeypatch)
    with pytest.raises(StoreError):
        sstore.renew_by_person(rid, "2027-12-01", confirm_as_person=True)
    assert _state(sstore) == before
    assert _no_temp_files(sstore)
    assert git(sstore.root, "status", "--porcelain", "--untracked-files=all") == ""
