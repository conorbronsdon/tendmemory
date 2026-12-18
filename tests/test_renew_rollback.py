"""A failed renewal leaves nothing behind, or says what it left (issue 19).

A receipt is written so that a failure partway (a full disk) leaves no file,
sequence numbers count only receipts that parse, and when a record cannot be
put back after a failure the error names every record left uncommitted and
doctor reports them."""
import errno
import os
from datetime import timedelta

import pytest

from tendmemory import recordfile
from tendmemory import store as store_mod
from tendmemory.store import Store, StoreError

from conftest import git, selected_input


def _state(store):
    files = {p.relative_to(store.root).as_posix(): p.read_bytes()
             for p in store.root.rglob("*") if p.is_file() and ".git" not in p.parts}
    return files, git(store.root, "rev-parse", "HEAD")


def _receipts(store):
    return sorted(p.name for p in (store.root / "receipts").glob("*.json"))


def _two_due(store, clock):
    first = store.capture(selected_input()).id
    second = store.capture(selected_input(subject="vendor/acme-hosting/approval-status-copy")).id
    clock.state["now"] += timedelta(days=100)
    return first, second


def _disk_full_on_receipts(monkeypatch):
    """Every receipt write stores half its bytes, then fails as a full disk
    would, through whichever writer the store uses."""
    def short(fd, data):
        os.write(fd, bytes(data)[: len(data) // 2])
        raise OSError(errno.ENOSPC, "No space left on device")

    real_fd = recordfile._write_fd

    def write_fd(fd, data):
        if bytes(data[:1]) == b"{":
            return short(fd, data)
        return real_fd(fd, data)

    real_lf = store_mod.write_text_lf

    def write_lf(path, text):
        if "receipts" in os.fspath(path):
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text[: len(text) // 2])
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_lf(path, text)

    monkeypatch.setattr(recordfile, "_write_fd", write_fd)
    monkeypatch.setattr(store_mod, "write_text_lf", write_lf)


def test_a_full_disk_during_the_receipt_leaves_no_receipt(sstore, clock, monkeypatch):
    first, second = _two_due(sstore, clock)
    before = _state(sstore)
    with monkeypatch.context() as m:
        _disk_full_on_receipts(m)
        with pytest.raises(OSError):
            sstore.renew([first, second])
    assert _state(sstore) == before
    assert git(sstore.root, "status", "--porcelain", "--untracked-files=all") == ""
    # The next renewal numbers its receipt as if the failed one never was.
    count = len(_receipts(sstore))
    assert sstore.renew([first, second])["renewed"] == [first, second]
    assert len(_receipts(sstore)) == count + 1
    assert _receipts(sstore)[-1].startswith("%06d-" % (count + 1))


def test_a_receipt_that_does_not_parse_takes_no_sequence_number(sstore, clock):
    first, second = _two_due(sstore, clock)
    count = len(_receipts(sstore))
    # What an older version left after a full disk: a truncated receipt.
    (sstore.root / "receipts" / ("%06d-20261001T000000Z-renew.json" % (count + 1))).write_text(
        '{"by": "kernel", "files": {', encoding="utf-8")
    sstore.renew([first])
    new = [n for n in _receipts(sstore) if not n.endswith("20261001T000000Z-renew.json")]
    assert len(new) == count + 1
    assert new[-1].startswith("%06d-" % (count + 1))


def test_a_deeply_nested_receipt_takes_no_sequence_number(sstore, clock):
    """A committed receipt nested past what JSON can parse is not a receipt.
    The next write still runs, and the nested file takes no sequence number."""
    first, second = _two_due(sstore, clock)
    count = len(_receipts(sstore))
    nested = sstore.root / "receipts" / ("%06d-20261001T000001Z-renew.json" % (count + 1))
    depth = 100000
    nested.write_text("[" * depth + "]" * depth, encoding="utf-8", newline="\n")
    git(sstore.root, "add", "--", "receipts/%s" % nested.name)
    git(sstore.root, "commit", "-qm", "hand edit: a nested receipt")
    sstore.renew([first])
    new = [n for n in _receipts(sstore) if n != nested.name]
    assert len(new) == count + 1
    assert new[-1].startswith("%06d-" % (count + 1))


def test_a_symlinked_receipt_takes_no_sequence_number(sstore, clock, tmp_path):
    """A receipt path that is a symlink is not opened. The audit would
    discard it without reading; the sequence scan must not follow it."""
    probe = tmp_path / "probe-target"
    probe.write_text("x", encoding="utf-8")
    try:
        os.symlink(probe, tmp_path / "probe-link")
    except OSError:
        pytest.skip("symlinks are not available here")
    if not (tmp_path / "probe-link").is_symlink():
        pytest.skip("symlinks are not available here")
    first, _second = _two_due(sstore, clock)
    count = len(_receipts(sstore))
    outside = tmp_path / "outside-receipt.json"
    outside.write_text('{"kind": "witness"}\n', encoding="utf-8", newline="\n")
    link = sstore.root / "receipts" / ("%06d-20261001T000002Z-renew.json" % (count + 1))
    os.symlink(outside, link)
    sstore.renew([first])
    new = [n for n in _receipts(sstore) if n != link.name]
    assert len(new) == count + 1
    assert new[-1].startswith("%06d-" % (count + 1))
    assert link.is_symlink()


def test_a_fifo_receipt_takes_no_sequence_number(sstore, clock):
    """A FIFO named as a receipt is not a regular file. The next write
    does not open it, so it neither blocks nor takes a sequence number."""
    if not hasattr(os, "mkfifo"):
        pytest.skip("this platform has no FIFOs")
    import threading

    first, _second = _two_due(sstore, clock)
    count = len(_receipts(sstore))
    fifo = sstore.root / "receipts" / ("%06d-20261001T000003Z-renew.json" % (count + 1))
    os.mkfifo(fifo)
    done = {}

    def run():
        try:
            done["result"] = sstore.renew([first])
        except BaseException as exc:  # the worker must not swallow a failure
            done["exc"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(60)
    assert not worker.is_alive(), "renew blocked opening a FIFO receipt"
    if "exc" in done:
        raise done["exc"]
    new = [n for n in _receipts(sstore) if n != fifo.name]
    assert len(new) == count + 1
    assert new[-1].startswith("%06d-" % (count + 1))


def test_the_sequence_scan_does_not_open_a_path_lstat_says_is_a_link(sstore, clock, monkeypatch):
    """Where the platform cannot plant a real symlink, lstat still decides.
    A path it reports as a link is not opened and takes no sequence number."""
    import stat

    first, _second = _two_due(sstore, clock)
    count = len(_receipts(sstore))
    planted = sstore.root / "receipts" / ("%06d-20261001T000004Z-renew.json" % (count + 1))
    planted.write_text('{"kind": "witness"}\n', encoding="utf-8", newline="\n")
    real_lstat = os.lstat
    opened = []
    real_read = store_mod.read_text

    def lstat(path, *args, **kwargs):
        if os.path.normcase(os.fspath(path)) == os.path.normcase(os.fspath(planted)):
            return os.stat_result((stat.S_IFLNK, 0, 0, 0, 0, 0, 0, 0, 0, 0))
        return real_lstat(path, *args, **kwargs)

    def read_text(path):
        if os.path.normcase(os.fspath(path)) == os.path.normcase(os.fspath(planted)):
            opened.append(os.fspath(path))
        return real_read(path)

    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(store_mod, "read_text", read_text)
    sstore.renew([first])
    assert opened == []
    new = [n for n in _receipts(sstore) if n != planted.name]
    assert len(new) == count + 1
    assert new[-1].startswith("%06d-" % (count + 1))


def _put_back_fails(monkeypatch, store_obj, fail_commit=True):
    """The commit fails, and so does every replace after it (the put-back)."""
    broken = {"on": False}
    real = store_mod.replace_file

    def replace(path, data):
        if broken["on"]:
            raise OSError(errno.EIO, "Input/output error")
        return real(path, data)

    def commit(self, paths, message, dates=None):
        broken["on"] = True
        raise StoreError("git commit failed")

    monkeypatch.setattr(store_mod, "replace_file", replace)
    if fail_commit:
        monkeypatch.setattr(Store, "_commit", commit)
    return broken


def test_a_put_back_that_fails_names_every_record_left_uncommitted(sstore, clock, monkeypatch):
    first, second = _two_due(sstore, clock)
    with monkeypatch.context() as m:
        _put_back_fails(m, sstore)
        with pytest.raises(StoreError) as exc:
            sstore.renew([first, second])
    msg = str(exc.value)
    assert "records/%s.md" % first in msg and "records/%s.md" % second in msg
    assert "uncommitted" in msg
    report = sstore.doctor()
    found = report.errors + report.warnings
    assert any("records/%s.md" % first in e for e in found), found
    assert any("records/%s.md" % second in e for e in found), found


def test_a_failed_write_whose_put_back_fails_names_the_records(sstore, clock, monkeypatch):
    first, second = _two_due(sstore, clock)
    real = store_mod.replace_file
    calls = []

    def replace(path, data):
        calls.append(path)
        if len(calls) >= 2:  # the second record's write, then the first's put-back
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, data)

    with monkeypatch.context() as m:
        m.setattr(store_mod, "replace_file", replace)
        with pytest.raises(StoreError) as exc:
            sstore.renew([first, second])
    msg = str(exc.value)
    assert "records/%s.md" % first in msg and "records/%s.md" % second not in msg
    assert any("records/%s.md" % first in e for e in sstore.doctor().errors)


def test_a_put_back_that_fails_during_renew_by_person_names_the_record(sstore, clock, monkeypatch):
    from tendmemory import person

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask",
                        lambda p: p.split("Type ", 1)[1].split(" to confirm", 1)[0])
    rid = sstore.capture(selected_input()).id
    with monkeypatch.context() as m:
        _put_back_fails(m, sstore)
        with pytest.raises(StoreError) as exc:
            sstore.renew_by_person(rid, "2027-12-01", confirm_as_person=True)
    assert "records/%s.md" % rid in str(exc.value)
    assert any("records/%s.md" % rid in e for e in sstore.doctor().errors)


def test_doctor_is_quiet_on_a_clean_store(sstore, clock):
    first, second = _two_due(sstore, clock)
    sstore.renew([first, second])
    assert not any("uncommitted" in e for e in sstore.doctor().errors)


def test_a_failed_unstage_names_the_staged_files(sstore, clock, monkeypatch):
    first, second = _two_due(sstore, clock)
    real_git = store_mod._git

    def commit(self, paths, message, dates=None):
        git(self.root, "add", "--", *[str(p) for p in paths])
        raise StoreError("git commit failed")

    def fake_git(root, *args, **kw):
        if args and args[0] == "reset":
            import subprocess
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: index.lock exists")
        return real_git(root, *args, **kw)

    with monkeypatch.context() as m:
        m.setattr(Store, "_commit", commit)
        m.setattr(store_mod, "_git", fake_git)
        with pytest.raises(StoreError) as exc:
            sstore.renew([first, second])
    msg = str(exc.value)
    assert "records/%s.md" % first in msg and "records/%s.md" % second in msg, msg
    assert "staged" in msg, msg
    errors = sstore.doctor().errors
    assert any("records/%s.md" % first in e for e in errors), errors
    assert any(e.startswith("receipts/") for e in errors), errors


def test_a_failed_read_of_a_later_record_puts_the_first_back(sstore, clock, monkeypatch):
    """Reading the second record's bytes fails after the first was replaced:
    the first goes back, and nothing is committed."""
    import pathlib

    first, second = _two_due(sstore, clock)
    before = _state(sstore)
    target = sstore.root / "records" / (second + ".md")
    real = pathlib.Path.read_bytes
    armed = {"on": False}

    def read_bytes(self):
        if armed["on"] and self == target:
            raise OSError(errno.EIO, "Input/output error")
        return real(self)

    real_replace = store_mod.replace_file

    def replace(path, data):
        armed["on"] = True  # from the first record's replace on
        return real_replace(path, data)

    with monkeypatch.context() as m:
        m.setattr(pathlib.Path, "read_bytes", read_bytes)
        m.setattr(store_mod, "replace_file", replace)
        with pytest.raises(OSError):
            sstore.renew([first, second])
    assert _state(sstore) == before
    assert git(sstore.root, "status", "--porcelain", "--untracked-files=all") == ""


def test_git_reset_that_cannot_launch_still_cleans_up_and_reports(sstore, clock, monkeypatch):
    first, second = _two_due(sstore, clock)
    records_before = {p.name: p.read_bytes() for p in (sstore.root / "records").glob("*.md")}
    receipts_before = _receipts(sstore)

    def commit(self, paths, message, dates=None):
        git(self.root, "add", "--", *[str(p) for p in paths])
        raise StoreError("git commit failed")

    def unstage(self, paths):
        raise FileNotFoundError(errno.ENOENT, "git: not found")

    with monkeypatch.context() as m:
        m.setattr(Store, "_commit", commit)
        m.setattr(Store, "_unstage", unstage)
        with pytest.raises(StoreError) as exc:
            sstore.renew([first, second])
    msg = str(exc.value)
    assert "still staged" in msg and "records/%s.md" % first in msg, msg
    # The records were put back and the receipt removed despite the failure.
    assert {p.name: p.read_bytes() for p in (sstore.root / "records").glob("*.md")} == records_before
    assert _receipts(sstore) == receipts_before
    assert any("records/%s.md" % first in e for e in sstore.doctor().errors)


_LINK_REASON = "the record file is a link or not a regular file"


def _commit_fails(self, paths, message, dates=None, expect=None):
    raise StoreError("git commit failed")


def _allow_person(monkeypatch):
    from tendmemory import person

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask",
                        lambda p: p.split("Type ", 1)[1].split(" to confirm", 1)[0])


def test_a_linked_record_stays_a_link_when_the_commit_fails(sstore, clock, monkeypatch, tmp_path):
    """A committed link to a valid in-store record is not renewed. A failing
    commit must not replace that link with a regular file."""
    probe = tmp_path / "probe-target"
    probe.write_text("x", encoding="utf-8")
    try:
        os.symlink(probe, tmp_path / "probe-link")
    except OSError:
        pytest.skip("symlinks are not available here")
    if not (tmp_path / "probe-link").is_symlink():
        pytest.skip("symlinks are not available here")
    first, _second = _two_due(sstore, clock)
    path = sstore.root / "records" / (first + ".md")
    held = sstore.root / "held"
    held.mkdir()
    target = held / (first + ".md")
    original = path.read_bytes()
    target.write_bytes(original)
    path.unlink()
    os.symlink(os.path.relpath(target, path.parent), path)
    git(sstore.root, "add", "--", "records/%s.md" % first, "held/%s.md" % first)
    git(sstore.root, "commit", "-qm", "a linked record")
    if not path.is_symlink():
        pytest.skip("git stored the link as a regular file")
    monkeypatch.setattr(Store, "_commit", _commit_fails)
    _allow_person(monkeypatch)
    result = sstore.renew([first])
    assert result["renewed"] == []
    assert (first, _LINK_REASON) in result["kept"]
    with pytest.raises(StoreError, match="is a link or not a regular file"):
        sstore.renew_by_person(first, "2027-12-01", confirm_as_person=True)
    assert path.is_symlink()
    assert target.read_bytes() == original


def test_renew_refuses_a_record_lstat_says_is_a_link_when_the_commit_fails(sstore, clock, monkeypatch):
    """lstat reports the record as a link, and the commit would fail. Renewal
    does not read through it or replace it."""
    import stat

    first, _second = _two_due(sstore, clock)
    path = sstore.root / "records" / (first + ".md")
    before = path.read_bytes()
    real_lstat = os.lstat
    key = os.path.normcase(os.fspath(path))
    opened = []
    real_read = store_mod.read_text

    def lstat(candidate, *args, **kwargs):
        if os.path.normcase(os.fspath(candidate)) == key:
            return os.stat_result((stat.S_IFLNK, 0, 0, 0, 0, 0, 0, 0, 0, 0))
        return real_lstat(candidate, *args, **kwargs)

    def read_text(candidate):
        if os.path.normcase(os.fspath(candidate)) == key:
            opened.append(os.fspath(candidate))
        return real_read(candidate)

    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(store_mod, "read_text", read_text)
    monkeypatch.setattr(Store, "_commit", _commit_fails)
    _allow_person(monkeypatch)
    result = sstore.renew([first])
    assert result["renewed"] == []
    assert (first, _LINK_REASON) in result["kept"]
    with pytest.raises(StoreError, match="is a link or not a regular file"):
        sstore.renew_by_person(first, "2027-12-01", confirm_as_person=True)
    assert opened == []
    assert path.read_bytes() == before


def _link_directory(target, link):
    """Point link at the directory target. On Windows a junction needs no
    symlink privilege."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        return
    os.symlink(target, link, target_is_directory=True)


def test_renew_refuses_a_record_reached_through_a_linked_directory(sstore, clock, monkeypatch, tmp_path):
    """records/ as a link to a directory outside the store is not followed.
    A failing commit must not replace the file behind the link."""
    first, _second = _two_due(sstore, clock)
    records = sstore.root / "records"
    outside = tmp_path / "outside-records"
    original = (records / (first + ".md")).read_bytes()
    os.rename(records, outside)
    try:
        _link_directory(outside, records)
    except OSError:
        pytest.skip("directory links are not available here")
    monkeypatch.setattr(Store, "_commit", _commit_fails)
    result = sstore.renew([first])
    assert result["renewed"] == []
    assert (first, _LINK_REASON) in result["kept"]
    assert (outside / (first + ".md")).read_bytes() == original


def test_the_sequence_scan_skips_receipts_reached_through_a_linked_directory(sstore, clock, tmp_path):
    """receipts/ as a link is not opened, so nothing behind it takes a number."""
    _two_due(sstore, clock)
    receipts = sstore.root / "receipts"
    assert sstore._parsed_receipt_count() >= 1
    outside = tmp_path / "outside-receipts"
    os.rename(receipts, outside)
    (outside / "000099-20261001T000000Z-renew.json").write_text("{}\n", encoding="utf-8", newline="\n")
    try:
        _link_directory(outside, receipts)
    except OSError:
        pytest.skip("directory links are not available here")
    assert sstore._parsed_receipt_count() == 0
