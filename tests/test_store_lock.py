"""The store lock ends with the write that held it, and with nothing sooner.

A write can be killed at any point: at a prompt, between two files, or while
git is committing. The next write goes ahead only when nothing of the last
one is running and nothing of it is left half done (DESIGN decision 54).
"""
from __future__ import annotations

import contextlib
import itertools
import json
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from tendmemory import person, proposals, remotes, review, scrub, storelock
from tendmemory import curate as cur
from tendmemory.cli import main
from tendmemory.store import Store, StoreError

from conftest import basic_input, git

COUNT = itertools.count(1)

HOLD = """
import os, sys, time
from tendmemory import storelock
from tendmemory.store import Store
storelock.command = {command!r}
store = Store(sys.argv[1])
with store._lock():
    {body}
    print(os.getpid(), flush=True)
    time.sleep(60)
"""


@contextlib.contextmanager
def another_process(store, body="pass", command="review"):
    """A real process that takes the lock, runs body, and waits to be killed."""
    code = HOLD.format(command=command, body=body)
    proc = subprocess.Popen([sys.executable, "-c", code, str(store.root)], stdout=subprocess.PIPE, text=True)
    try:
        # In a virtual environment on Windows, the process started here is a
        # launcher and the one with the lock is its child.
        proc.owner = int(proc.stdout.readline())
        yield proc
    finally:
        end(proc)
        proc.stdout.close()


def end(proc):
    """Kill the process that holds the lock, with no chance to clean up."""
    if proc.poll() is None:
        with contextlib.suppress(OSError, AttributeError):
            os.kill(proc.owner, getattr(signal, "SIGKILL", signal.SIGTERM))
        proc.wait(30)


def lock_file(store):
    return store.root / ".git" / "tendmem.lock"


def left_by(store, **over):
    """The owner file of a write on this system that has ended."""
    try:
        handle = storelock._acquire(store.root / ".git" / "tendmem.oslock")
        locked_file = storelock._file_id(handle)
        storelock._release(handle)
    except storelock._Unsupported:
        locked_file = None
    owner = dict(storelock._owner(locked_file), command="review", pid=1)
    owner.update(over)
    lock_file(store).write_bytes(storelock._bytes(owner))
    return owner


def writes(store):
    """One ordinary write, which makes one commit."""
    n = next(COUNT)
    return store.capture(basic_input(claim="Fact %d." % n, subject="test/fact-%d" % n)).id


def commits(store):
    return int(git(store.root, "rev-list", "--count", "HEAD"))


def test_a_killed_write_does_not_block_the_next_one(standard):
    with another_process(standard) as proc:
        with pytest.raises(StoreError, match=r"locked by another write \(`tendmem review`, process %d, started"
                           % proc.owner):
            writes(standard)
        end(proc)
        assert lock_file(standard).exists()
        assert writes(standard)
    assert not lock_file(standard).exists()


def test_two_threads_of_one_process_exclude_each_other(standard):
    refused = []

    def other():
        try:
            writes(standard)
        except StoreError as exc:
            refused.append(str(exc))

    with standard._lock():
        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
    assert len(refused) == 1 and "locked by another write" in refused[0]
    assert writes(standard)


SLOW_GIT = """
import subprocess, sys, time
from pathlib import Path
Path(sys.argv[1]).write_text("started", encoding="utf-8")
time.sleep(3)
sys.exit(subprocess.run(["git", *sys.argv[2:]]).returncode)
"""


@pytest.mark.parametrize("verb", ["add", "commit"])
def test_a_git_command_that_outlives_its_write_keeps_the_lock(standard, tmp_path, verb):
    """The write is killed while its git command runs. No other write starts
    until that git command is done, and then it finds a whole commit or a
    refusal that names what was left."""
    slow, started = tmp_path / "slow_git.py", tmp_path / "started"
    slow.write_text(SLOW_GIT, encoding="utf-8")
    body = textwrap.indent(textwrap.dedent("""
        import subprocess
        real = subprocess.run
        def run(cmd, *a, **kw):
            if cmd[0] == "git" and %r in cmd:
                cmd = [sys.executable, %r, %r, *cmd[1:]]
            return real(cmd, *a, **kw)
        subprocess.run = run
        (store.root / "rejections.jsonl").write_text("{}\\n", encoding="utf-8")
        print(os.getpid(), flush=True)
        store._commit([store.root / "rejections.jsonl"], "tendmem review: a test\\n")
    """) % (verb, str(slow), str(started)), "    ")
    before = commits(standard)
    with another_process(standard, body) as proc:
        deadline = time.monotonic() + 30
        while not started.exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)
        end(proc)
        killed = time.monotonic()
        with pytest.raises(StoreError, match="locked by another write"):
            writes(standard)
        assert commits(standard) == before
        while True:
            try:
                writes(standard)
                message = None
                break
            except StoreError as exc:
                message = str(exc)
                if "locked by another write" not in message:
                    break
            assert time.monotonic() < killed + 30
            time.sleep(0.05)
    if verb == "commit":
        # Git finished the commit, so the store is whole and the write went ahead.
        assert message is None and commits(standard) == before + 2
    else:
        # The commit after the add never ran. What the add staged is named.
        assert "stopped partway" in message and "rejections.jsonl" in message
        assert commits(standard) == before and lock_file(standard).exists()


def test_a_half_finished_write_is_named_and_stays_refused_until_it_is_dealt_with(standard):
    owner = left_by(standard)
    path = standard.root / "receipts" / "half.json"
    path.write_text("{}", encoding="utf-8")
    for _ in range(2):
        with pytest.raises(StoreError, match="stopped partway.*receipts/half.json"):
            writes(standard)
        assert storelock.read_owner(lock_file(standard)) == owner
    path.unlink()
    assert writes(standard)
    assert not lock_file(standard).exists()


def test_a_failed_write_is_not_blamed_on_an_older_one_that_had_finished(standard):
    left_by(standard)  # killed after its commit, before it removed its file
    path = standard.root / "receipts" / "half.json"
    with pytest.raises(RuntimeError):
        with standard._lock():
            path.write_text("{}", encoding="utf-8")
            raise RuntimeError("this write fails")
    assert not lock_file(standard).exists()  # as after any write that failed by itself


def test_a_lock_git_left_behind_is_named_and_never_deleted(standard):
    left_by(standard)
    index = standard.root / ".git" / "index.lock"
    index.write_text("", encoding="utf-8")
    with pytest.raises(StoreError, match=r"git left \.git/index\.lock"):
        writes(standard)
    assert index.exists() and lock_file(standard).exists()
    index.unlink()
    assert writes(standard)


def test_an_unfinished_history_rewrite_waits_for_a_person(standard):
    with another_process(standard, "storelock.mark_unfinished(store.root / '.git')", "scrub"):
        pass
    for _ in range(2):
        with pytest.raises(StoreError, match="`tendmem scrub`.*started to rewrite history"):
            writes(standard)
    lock_file(standard).unlink()
    assert writes(standard)


def test_scrub_marks_its_lock_before_it_rewrites_history(standard, at_prompt, monkeypatch):
    rid = standard.capture(basic_input()).id
    seen = []

    def owner():
        return storelock.read_owner(lock_file(standard)).get("unfinished")

    real = scrub._rewrite
    at_prompt["during"] = lambda: seen.append(owner())
    monkeypatch.setattr(scrub, "_rewrite", lambda *a: (seen.append(owner()), real(*a))[1])
    standard.scrub([rid], confirm_as_person=True, rewrite_history=True)
    # Killed at the prompt it blocks nobody; killed after, it waits for a person.
    assert seen == [None, True] and not lock_file(standard).exists()


def test_a_scrub_that_fails_after_it_began_keeps_later_writes_out(standard, at_prompt, monkeypatch):
    rid = standard.capture(basic_input()).id

    def failed(*args):
        raise StoreError("git gc failed")

    monkeypatch.setattr(scrub, "_verify", failed)
    with pytest.raises(StoreError, match="history is already rewritten"):
        standard.scrub([rid], confirm_as_person=True, rewrite_history=True)
    git(standard.root, "checkout", "-q", "--", ".")
    for _ in range(2):
        with pytest.raises(StoreError, match="started to rewrite history"):
            writes(standard)
    lock_file(standard).unlink()
    assert writes(standard)


def test_a_git_lock_stops_an_erase_from_finishing_too(standard):
    left_by(standard, command="erase", erases="one")
    index = standard.root / ".git" / "index.lock"
    index.write_text("", encoding="utf-8")
    with pytest.raises(StoreError, match="git left"), standard._lock(erases="one"):
        pass
    assert index.exists()


def test_only_an_erase_of_the_same_record_may_finish_an_interrupted_one(standard):
    with standard._lock(erases="one"):
        assert storelock.read_owner(lock_file(standard))["erases"] == "one"
    owner = left_by(standard, command="erase", erases="one")
    half = standard.root / "receipts" / "half.json"
    half.write_text("{}", encoding="utf-8")
    with pytest.raises(StoreError, match="stopped partway"):
        writes(standard)
    with pytest.raises(StoreError, match="stopped partway"), standard._lock(erases="two"):
        pass
    with standard._lock(erases="one"):
        assert storelock.read_owner(lock_file(standard)) != owner
    # It left something undone, so the next write is still told.
    assert storelock.read_owner(lock_file(standard)) == owner
    with standard._lock(erases="one"):
        half.unlink()
    assert not lock_file(standard).exists()
    left_by(standard, command="review")
    half.write_text("{}", encoding="utf-8")
    with pytest.raises(StoreError, match="stopped partway"), standard._lock(erases="one"):
        pass


@pytest.mark.parametrize("content", [
    b"", b"{", b"[]", b"\xff\xfe", b'{"format": "tendmem-lock/2"}', b"[" * 5000,
], ids=["older-version", "cut-short", "wrong-shape", "not-text", "newer-format", "nested"])
def test_a_lock_that_does_not_say_who_made_it_is_refused(standard, content):
    lock_file(standard).write_bytes(content)
    with pytest.raises(StoreError, match="does not say what made it; remove that file"):
        writes(standard)
    assert lock_file(standard).read_bytes() == content


@pytest.mark.parametrize("change", [
    {key: value} for key in ("os", "host", *storelock._PROOF) for value in ("another", None)
], ids=lambda c: "-".join(map(str, *c.items())))
def test_a_lock_from_a_system_that_may_not_share_ours_is_refused(standard, change):
    system = dict(storelock._system(), **change)
    left_by(standard, system={k: v for k, v in system.items() if v is not None})
    with pytest.raises(StoreError, match="cannot tell whether that one is still running"):
        writes(standard)
    assert lock_file(standard).exists()


def test_an_owner_file_copied_from_another_copy_of_the_store_is_refused(standard, tmp_path):
    """The other copy's writer holds the other copy's lock, not ours."""
    other = tmp_path / "copy"
    shutil.copytree(standard.root, other)
    with Store(other)._lock():
        shutil.copyfile(other / ".git" / "tendmem.lock", lock_file(standard))
        with pytest.raises(StoreError, match="cannot tell"):
            writes(standard)
        assert lock_file(standard).exists()


def test_a_copy_of_the_lock_file_has_another_id(standard, tmp_path):
    path = standard.root / ".git" / "tendmem.oslock"
    ids = []
    for _ in range(2):
        handle = storelock._acquire(path)
        ids.append(storelock._file_id(handle))
        storelock._release(handle)
    shutil.copyfile(path, tmp_path / "copy")
    handle = storelock._acquire(tmp_path / "copy")
    ids.append(storelock._file_id(handle))
    storelock._release(handle)
    assert ids[0] and ids[0] == ids[1] != ids[2]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows refuses to replace the file while it is open")
@pytest.mark.parametrize("moment", ["before the lock", "after the lock"])
def test_a_lock_file_replaced_while_it_is_locked_never_lets_two_writes_in(standard, monkeypatch, moment):
    path = standard.root / ".git" / "tendmem.oslock"

    def replace():
        (path.parent / "new").touch()
        os.replace(path.parent / "new", path)

    if moment == "before the lock":
        real = storelock.fcntl.flock

        def flock(fd, how):
            monkeypatch.setattr(storelock.fcntl, "flock", real)
            replace()
            return real(fd, how)

        monkeypatch.setattr(storelock.fcntl, "flock", flock)
        with pytest.raises(StoreError, match="locked by another write"):
            writes(standard)
        assert writes(standard)
        return
    real_id = storelock._file_id

    def file_id(fd):
        monkeypatch.setattr(storelock, "_file_id", real_id)
        replace()
        return real_id(fd)

    monkeypatch.setattr(storelock, "_file_id", file_id)
    with standard._lock():
        with pytest.raises(StoreError, match="cannot tell"):
            writes(standard)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_windows_refuses_to_replace_the_lock_file_while_it_is_locked(standard, tmp_path):
    path = standard.root / ".git" / "tendmem.oslock"
    (tmp_path / "new").touch()
    with standard._lock(), pytest.raises(PermissionError):
        os.replace(tmp_path / "new", path)


@pytest.mark.parametrize("locked_file", [None, "1:1"])
def test_an_owner_that_locked_another_file_is_refused(standard, locked_file):
    left_by(standard, locked_file=locked_file)
    with pytest.raises(StoreError, match="cannot tell"):
        writes(standard)


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_a_change_an_index_flag_hides_still_stops_the_next_write(standard, flag):
    rid = writes(standard)
    path = standard._record_path(rid)[1]
    name = path.relative_to(standard.root).as_posix()
    git(standard.root, "update-index", flag, name)
    left_by(standard)
    assert writes(standard)  # the flag alone is no reason to refuse
    left_by(standard)
    path.write_text(path.read_text(encoding="utf-8") + "half\n", encoding="utf-8", newline="\n")
    assert not git(standard.root, "status", "--porcelain").strip()
    with pytest.raises(StoreError, match="not committed: " + name):
        writes(standard)


def test_a_new_file_an_ignore_rule_hides_still_stops_the_next_write(standard):
    exclude = standard.root / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("*.half\n", encoding="utf-8")
    left_by(standard)
    (standard.root / "records" / "new.half").write_text("x", encoding="utf-8")
    assert not git(standard.root, "status", "--porcelain").strip()
    with pytest.raises(StoreError, match="not committed: records/new.half"):
        writes(standard)


def test_a_change_only_in_the_index_stops_the_next_write(standard):
    rid = writes(standard)
    path = standard._record_path(rid)[1]
    before = path.read_bytes()
    path.write_bytes(before + b"half\n")
    git(standard.root, "add", "-A")
    path.write_bytes(before)
    left_by(standard)
    with pytest.raises(StoreError, match="not committed: records/"):
        writes(standard)


def test_a_git_lock_stops_restore_recovery_too(standard, monkeypatch):
    left_by(standard)
    monkeypatch.setattr(standard, "_unfinished_restore", lambda: "a restore is unfinished")
    with standard._lock(unfinished_restore_ok=True):
        pass
    left_by(standard)
    (standard.root / ".git" / "index.lock").write_text("", encoding="utf-8")
    with pytest.raises(StoreError, match="git left"), standard._lock(unfinished_restore_ok=True):
        pass


def test_two_systems_with_nothing_to_tell_them_apart_do_not_share_locks(standard, monkeypatch):
    """No proof on either side is not a match."""
    monkeypatch.setattr(storelock, "_running_system", dict)
    left_by(standard)
    with pytest.raises(StoreError, match="cannot tell"):
        writes(standard)


def test_this_system_can_be_told_apart():
    assert all(storelock._system().get(key) for key in storelock._PROOF)
    assert storelock._system() == storelock._system()


def test_without_an_operating_system_lock_nothing_is_taken_over(standard, monkeypatch):
    def unsupported(path):
        raise storelock._Unsupported

    left_by(standard)
    monkeypatch.setattr(storelock, "_acquire", unsupported)
    with pytest.raises(StoreError, match="cannot tell"):
        writes(standard)
    lock_file(standard).unlink()
    with standard._lock():
        # A later write that does have the lock may not trust this one's.
        assert storelock.read_owner(lock_file(standard))["os_locked"] is False
        with pytest.raises(StoreError, match="cannot tell"):
            writes(standard)
    left_by(standard, os_locked=False)
    monkeypatch.undo()
    with pytest.raises(StoreError, match="cannot tell"):
        writes(standard)


def test_the_owner_file_holds_the_command_name_and_no_arguments(standard, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["tendmem", "capture", "--claim", "PRIVATE"])
    monkeypatch.setattr(storelock, "command", "capture")
    with standard._lock():
        text = lock_file(standard).read_text(encoding="utf-8")
    assert json.loads(text)["command"] == "capture" and "PRIVATE" not in text


def test_an_older_version_is_kept_out_while_a_write_runs(standard):
    """Older versions create this file and stop when it exists."""
    with standard._lock():
        with pytest.raises(FileExistsError):
            os.open(str(lock_file(standard)), os.O_CREAT | os.O_EXCL | os.O_WRONLY)


# ------------------------------------------------ asking outside the lock


@pytest.fixture
def at_prompt(monkeypatch):
    """Run a function while the person is at the prompt, then answer it."""
    state = {"during": lambda: None, "asked": 0}

    def ask(prompt):
        state["asked"] += 1
        state["during"]()
        return prompt.rsplit("Type ", 1)[1].split(" to confirm", 1)[0]

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", ask)
    monkeypatch.setattr(person, "show", lambda text: None)
    return state


def test_a_reset_is_refused_when_the_window_changed_during_the_question(standard, at_prompt):
    """An unrelated memory does not count, a new pass or decision does."""
    at_prompt["during"] = lambda: writes(standard)
    cur.reset_flag_only(standard, confirm_as_person=True)
    rid = standard.capture(basic_input()).id
    run = cur.retract(standard, rid, "withdrawn")
    at_prompt["during"] = lambda: review.decide(standard, run.run, reject=[run.items[0]["id"]],
                                                person=lambda *a: None)
    before = commits(standard)
    with pytest.raises(person.PersonRequired, match="changed while you were asked"):
        cur.reset_flag_only(standard, confirm_as_person=True)
    assert commits(standard) == before + 1  # the decision, and no reset


def test_a_review_given_iterators_still_records_after_the_question(standard, at_prompt):
    rid = standard.capture(basic_input()).id
    run = cur.retract(standard, rid, "withdrawn")
    review.decide(standard, run.run, reject=(i["id"] for i in run.items), confirm_as_person=True)
    assert at_prompt["asked"] == 1
    data = proposals.load_run(standard, run.run)
    assert proposals.decided(standard, run.run, data) == {run.items[0]["id"]: "rejected"}


def test_another_write_goes_ahead_while_a_review_waits_for_its_answer(standard, at_prompt):
    rid = standard.capture(basic_input()).id
    run = cur.retract(standard, rid, "withdrawn")
    item = run.items[0]["id"]
    done = []
    at_prompt["during"] = lambda: done.append(writes(standard))
    out = review.decide(standard, run.run, accept=[item], statements={item: "I no longer want this."},
                        confirm_as_person=True)
    assert len(done) == 1 and at_prompt["asked"] == 1
    assert review.apply(standard, run.run, out["review_sha256"]).applied == [item]


def test_an_item_decided_elsewhere_during_the_prompt_is_refused(standard, at_prompt):
    rid = standard.capture(basic_input()).id
    run = cur.retract(standard, rid, "withdrawn")
    item = run.items[0]["id"]

    def reject_it():
        at_prompt["during"] = lambda: None
        review.decide(standard, run.run, reject=[item], confirm_as_person=True)

    at_prompt["during"] = reject_it
    with pytest.raises(StoreError, match="already decided"):
        review.decide(standard, run.run, accept=[item], statements={item: "I no longer want this."},
                      confirm_as_person=True)
    assert not lock_file(standard).exists()


def test_a_record_that_changed_during_the_prompt_is_not_renewed(standard, at_prompt):
    rid = standard.capture(basic_input()).id
    _, path = standard._record_path(rid)

    def edit():
        path.write_text(path.read_text(encoding="utf-8") + "\nAn edit.\n", encoding="utf-8")

    at_prompt["during"] = edit
    before = commits(standard)
    with pytest.raises(person.PersonRequired, match="changed while you were asked"):
        standard.renew_by_person(rid, "2027-06-01", True)
    assert commits(standard) == before and "2027-06-01" not in path.read_text(encoding="utf-8")


def test_each_question_of_an_attempt_is_asked_once_and_in_order(at_prompt, monkeypatch):
    asked, runs = [], []
    real = person.ask
    monkeypatch.setattr(person, "ask", lambda prompt: (asked.append(prompt), real(prompt))[1])

    def attempt(check):
        runs.append(1)
        check("one", "First", bind=1)
        check("two", "Second", bind=2)
        return "done"

    assert person.ask_outside_lock(True, attempt) == "done"
    assert [p.split()[0] for p in asked] == ["First", "Second"] and len(runs) == 3


def test_a_refused_answer_writes_nothing(standard, monkeypatch):
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: "no")
    rid = standard.capture(basic_input()).id
    before = commits(standard)
    with pytest.raises(person.PersonRequired, match="did not match"):
        standard.renew_by_person(rid, "2027-06-01", True)
    assert commits(standard) == before and not lock_file(standard).exists()


@pytest.mark.parametrize("command", [("remote", "remove", "one"), ("remote", "add", "two", "https://example.com/two.git")])
def test_a_store_without_its_own_git_folder_is_refused_in_words(standard, capsys, command):
    """It used to end in a traceback, at the lock."""
    remotes.add(standard, "one", "https://example.com/one.git")
    (standard.root / ".git").rename(standard.root.parent / "kept.git")
    before = {p.relative_to(standard.root): p.read_bytes() for p in standard.root.rglob("*") if p.is_file()}
    capsys.readouterr()
    assert main(["--store", str(standard.root), *command]) == 1
    assert ("refused: the store at %s has no .git folder of its own, so tendmem cannot write to it. "
            "Put the folder back from a backup" % standard.root) in capsys.readouterr().err
    assert {p.relative_to(standard.root): p.read_bytes() for p in standard.root.rglob("*") if p.is_file()} == before
