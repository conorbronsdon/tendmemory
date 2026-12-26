"""The git log the receipt audit reads (Store._audit_receipts), which the
tendmem command starts before it loads the rest of the package.

The audit is unchanged: it checks the same output of the same command. A log
started early names the commit HEAD held then, so it describes that commit
wherever HEAD goes while git reads. It is used only when that is still HEAD's
commit, git finished without an error, and the index, the command, the
environment and the files that change how git reads a history are the same.
Otherwise the audit runs its own.
"""
from __future__ import annotations

import io
import os
import re
import subprocess
import threading
from pathlib import Path

from .gitcalls import StoreError, _store_git_args, git_env

ARGS = ("-c", "log.showRoot=true", "log", "--no-renames", "--full-diff", "--raw",
        "--no-abbrev", "--format=%x1e%H%x1f%s", "--", "receipts")

_started = None


def command(root, commit) -> list:
    """The audit's command with HEAD's commit spelled out."""
    split = ARGS.index("--")
    return ["git", "-C", str(root), *_store_git_args(root), *ARGS[:split], commit, *ARGS[split:]]


def history_key(root):
    """What can change the log of a fixed commit: the store's git
    configuration, replace refs, grafts and a shallow boundary. None when
    some of it is kept elsewhere: an included file, or a shared git dir."""
    dot, found = Path(root) / ".git", []
    if os.path.lexists(dot / "commondir"):
        return None
    for name in ("config", "config.worktree"):
        try:
            text = (dot / name).read_bytes()
        except FileNotFoundError:
            text = b""
        if b"include" in text.lower():
            return None
        found.append(text)
    # Git replaces these files, which also changes the directory of loose refs.
    for name in ("packed-refs", "refs/replace", "info/grafts", "shallow"):
        try:
            info = os.stat(dot / name)
            found.append((info.st_ino, info.st_size, info.st_mtime_ns))
        except FileNotFoundError:
            found.append(None)
    return found


def _kill(process) -> None:
    """End a git that is still running. On Windows it can be a launcher
    whose child does the work, and ending the launcher alone leaves the child."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
        try:
            subprocess.run([str(taskkill), "/T", "/F", "/PID", str(process.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
    process.kill()


def head_key(root):
    """HEAD's commit and the index's stat data, read without git, or
    None when they cannot be read that way: a packed ref, say, or a ref that
    names another ref, whose own file stays the same when HEAD moves."""
    dot = Path(root) / ".git"
    try:
        head = (dot / "HEAD").read_text(encoding="utf-8")
        ref = head[5:].strip() if head.startswith("ref: ") else None
        if ref is not None and (".." in ref or not ref.startswith("refs/")):
            return None
        commit = (dot / ref).read_text(encoding="utf-8").strip() if ref else head.strip()
        index = os.stat(dot / "index")
    except OSError:
        return None
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit):
        return None
    return (commit, index.st_size, index.st_mtime_ns)


class _Started:
    process = reader = output = None

    def __init__(self, root):
        self.root, self.env = root, git_env()
        self.head, self.history = head_key(root), history_key(root)
        if self.head is None or self.history is None:
            raise StoreError("a later change could not be seen")
        self.command = command(root, self.head[0])

    def run(self):
        self.process = subprocess.Popen(self.command, cwd=str(self.root), env=self.env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        # Read as it comes: git stops when the pipe is full.
        reader = threading.Thread(target=self._read, daemon=True)
        reader.start()
        self.reader = reader

    def _read(self):
        try:
            self.output = self.process.stdout.read()
        except (OSError, ValueError):
            self.output = None

    def end(self, kill=False):
        """Wait until git and any child holding its output have gone. Safe
        to call again, after it finished or was interrupted."""
        if self.process is None:
            return None
        if kill:
            _kill(self.process)
        if self.reader is None:
            self._read()
        else:
            self.reader.join()
        self.process.stdout.close()
        return self.process.wait()


def start(root) -> None:
    """Start the log for the store at root, if there is one. Never raises for
    a store it cannot use: opening the store reports that."""
    global _started
    discard()
    try:
        root = Path(root).resolve()
        if (root / "config.yaml").is_file() and (root / ".git").is_dir():
            # Known to discard() before git starts, so an interrupt finds it.
            _started = _Started(root)
            _started.run()
    except (OSError, ValueError, RuntimeError, StoreError):
        discard()


def take(root) -> str | None:
    """The started log's output, once, or None when the audit must run git."""
    log = _started
    if log is None:
        return None
    try:
        if log.command != command(root, log.head[0]) or log.env != git_env() or log.head != head_key(root):
            return None
        # The rest once git is done: it may have changed while git was reading.
        if (log.end() != 0 or log.output is None or log.head != head_key(root)
                or log.history != history_key(root)):
            return None
        return io.TextIOWrapper(io.BytesIO(log.output), encoding="utf-8").read()
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        discard()


def discard() -> None:
    """End a log nothing took, so no git process outlives the command."""
    global _started
    log = _started
    if log is not None:
        log.end(kill=True)
        # Forgotten only once it has ended, so an interrupted wait is retried.
        _started = None
