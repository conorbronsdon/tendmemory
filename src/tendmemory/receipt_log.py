"""The git log the receipt audit reads (Store._audit_receipts), which the
tendmem command starts before it loads the rest of the package.

The audit is unchanged: it checks the same output of the same command. A log
started early is used only when it is the command and environment the audit
would run now, git finished it without an error, and HEAD and the index are
as they were before it started. Otherwise the audit runs its own.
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


def command(root) -> list:
    return ["git", "-C", str(root), *_store_git_args(root), *ARGS]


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
    def __init__(self, root):
        self.command, self.env, self.head = command(root), git_env(), head_key(root)
        if self.head is None:
            raise StoreError("HEAD cannot be compared later")
        self.output = None
        self.process = subprocess.Popen(self.command, cwd=str(root), env=self.env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        # Read as it comes: git stops when the pipe is full.
        self.reader = threading.Thread(target=self._read, daemon=True)
        try:
            self.reader.start()
        except BaseException:
            self.process.kill()
            self.process.communicate()
            raise

    def _read(self):
        try:
            self.output = self.process.stdout.read()
        except (OSError, ValueError):
            self.output = None

    def end(self, kill=False):
        """Wait until git has gone. On Windows git can be a launcher for
        another process, which the end of the output also accounts for. Safe
        to call again, after it finished or was interrupted."""
        if kill:
            self.process.kill()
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
            _started = _Started(root)
    except (OSError, ValueError, RuntimeError, StoreError):
        pass


def take(root) -> str | None:
    """The started log's output, once, or None when the audit must run git."""
    log = _started
    if log is None:
        return None
    try:
        if log.command != command(root) or log.env != git_env() or log.head != head_key(root):
            return None
        # HEAD again once git is done: it may have moved while git was reading.
        if log.end() != 0 or log.output is None or log.head != head_key(root):
            return None
        return io.TextIOWrapper(io.BytesIO(log.output), encoding="utf-8").read()
    except UnicodeDecodeError:
        return None
    finally:
        discard()


def discard() -> None:
    """End a log nothing took, so no git process outlives the command."""
    global _started
    if _started is not None:
        _started.end(kill=True)
        # Forgotten only once it has ended, so an interrupted wait is retried.
        _started = None
