"""A store that can be read but not written answers reads and refuses writes, promptly.

tempfile retries "access is denied" about two billion times on Windows, so
each simulated denial here gives up after a few tries, and the real one runs
in a subprocess with a time limit.
"""
from __future__ import annotations

import errno
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tendmemory import ci, drift, hotset, recordfile, session, staging
from tendmemory.cli import main
from tendmemory.recall import recall
from tendmemory.store import Store

from conftest import basic_input


class Retried(BaseException):
    """Not an Exception, so no handler in the code under test can hide it."""


@pytest.fixture
def denied(monkeypatch):
    """Deny every exclusive create, as a read-only sandbox does. The list of
    paths tried is returned; trying more than a few means it would hang."""
    tried = []
    real_open, real_mkdir = os.open, os.mkdir

    def refuse(path):
        tried.append(Path(path).name)
        if len(tried) > 8:
            raise Retried
        raise PermissionError(errno.EACCES, "Access is denied", str(path))

    def fake_open(path, flags, *args, **kw):
        return refuse(path) if flags & os.O_EXCL else real_open(path, flags, *args, **kw)

    def fake_mkdir(path, *args, **kw):
        return real_mkdir(path, *args, **kw) if os.path.isdir(path) else refuse(path)

    def start():
        monkeypatch.setattr(os, "open", fake_open)
        monkeypatch.setattr(os, "mkdir", fake_mkdir)
        return tried

    return start


def test_recall_answers_when_its_cache_cannot_be_saved(standard, denied):
    rid = standard.capture(basic_input()).id
    folder = standard.root / ".derived"
    (folder / "queue").mkdir(parents=True, exist_ok=True)
    tried = denied()
    found = recall(standard, "quick test")
    assert [entry["id"] for entry in found.entries] == [rid]
    # One try for each cache file, then the answer.
    assert len(tried) == 2 and all(name.startswith(".tendmem-") for name in tried)
    assert not (folder / "checks.json").exists()


def test_each_staged_write_is_refused_on_the_first_denial(standard, tmp_path, denied):
    (standard.root / ".derived" / "queue").mkdir(parents=True, exist_ok=True)
    (standard.root / ".local").mkdir(exist_ok=True)
    hotset.index_path(standard).parent.mkdir(parents=True, exist_ok=True)
    writes = (
        lambda: recordfile.replace_file(tmp_path / "a", b"x"),
        lambda: recordfile.create_file(tmp_path / "b", b"x"),
        lambda: ci.replace_file(tmp_path / "c", "x", "report"),
        lambda: hotset._write(standard, "text"),
        lambda: session.turn_off(standard),
        lambda: Store.init(tmp_path / "new"),
    )
    tried = denied()
    for write in writes:
        del tried[:]
        with pytest.raises(PermissionError):
            write()
        assert len(tried) == 1
    assert hotset.load(standard).text is None
    del tried[:]
    drift._queue(standard.root, {"some-id": ["mark"]}, "2026-12-12T12:00:00Z")  # derived data: skipped
    assert len(tried) == 1


def test_a_taken_name_is_tried_again_and_not_forever(tmp_path, monkeypatch):
    names = iter(["taken", "folder", "free"])
    monkeypatch.setattr(staging.secrets, "token_hex", lambda n: next(names))
    (tmp_path / "x-taken").write_text("kept", encoding="utf-8")
    (tmp_path / "x-folder").mkdir()
    fd, path = staging.make_file(tmp_path, "x-")
    os.close(fd)
    assert Path(path) == tmp_path / "x-free"
    monkeypatch.setattr(staging.secrets, "token_hex", lambda n: "taken")
    with pytest.raises(FileExistsError):
        staging.make_file(tmp_path, "x-")
    with pytest.raises(FileExistsError):
        staging.make_dir(tmp_path, "x-")
    assert (tmp_path / "x-taken").read_text(encoding="utf-8") == "kept"


def test_a_long_report_name_still_fits(tmp_path):
    # 255 is the usual limit for one name. The directory is short enough on
    # Linux and macOS; Windows also limits the whole path.
    name = "r" * (240 if os.name != "nt" else min(240, 245 - len(str(tmp_path))))
    assert ci.replace_file(tmp_path / name, "text", "report").read_text(encoding="utf-8") == "text"


def test_a_refused_write_is_one_line_not_a_traceback(standard, denied, capsys):
    denied()
    assert main(["--store", str(standard.root), "capture", "--subject", "a/b", "--claim", "A claim",
                 "--external-source", "https://example.com/a", "--quote", "A claim",
                 "--invalidated-if", "source_changed:It changes."]) == 1
    err = capsys.readouterr().err
    assert err.startswith("refused: access denied: ") and "Traceback" not in err and err.count("\n") == 1


@pytest.mark.skipif(os.name != "nt", reason="a deny entry is a Windows access rule")
def test_recall_ends_in_a_folder_windows_denies_writes_to(standard):
    rid = standard.capture(basic_input()).id
    folder = standard.root / ".derived"
    (folder / "queue").mkdir(parents=True, exist_ok=True)
    (folder / "checks.json").unlink(missing_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("TENDMEM_")}
    env["PYTHONPATH"] = str(Path(recordfile.__file__).parents[1])

    def run():
        return subprocess.run([sys.executable, "-m", "tendmemory.cli", "--store", str(standard.root),
                               "recall", "quick test"], env=env, capture_output=True, text=True,
                              encoding="utf-8", timeout=60)

    # The same command, naming every new file it asks the system for.
    watched = ("import os, sys\nreal = os.open\n"
               "def watch(path, flags, *a, **kw):\n"
               "    if flags & os.O_EXCL: print('create', path, file=sys.stderr)\n"
               "    return real(path, flags, *a, **kw)\n"
               "os.open = watch\nfrom tendmemory.cli import main\nsys.exit(main(sys.argv[1:]))")

    # Everyone: no new files or folders here or below.
    subprocess.run(["icacls", str(folder), "/deny", "*S-1-1-0:(OI)(CI)(WD,AD)"], check=True, capture_output=True)
    try:
        with pytest.raises(PermissionError):
            (folder / "probe").write_bytes(b"")
        done = subprocess.run([sys.executable, "-c", watched, "--store", str(standard.root), "recall", "quick test"],
                              env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
    finally:
        subprocess.run(["icacls", str(folder), "/remove:d", "*S-1-1-0"], check=True, capture_output=True)
    assert done.returncode == 0, done.stderr
    assert rid in done.stdout and not (folder / "checks.json").exists()
    assert any(line.startswith("create ") and str(folder) in line for line in done.stderr.splitlines())
    # The same command saves the cache once it may.
    assert rid in run().stdout and (folder / "checks.json").exists()
