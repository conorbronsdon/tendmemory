"""The git log the receipt audit reads (Store._audit_receipts), which the
tendmem command starts before it loads the rest of the package.

The audit is unchanged: it checks the same output of the same command. A log
started early names the commit HEAD held then, so it describes that commit
wherever HEAD goes while git reads. It is used only when that is still HEAD's
commit, git finished without an error, the index, the command, the environment
and git's settings are the same, and nothing else changes how git reads a
history. Otherwise the audit runs its own.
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

# A plain branch name. Git refuses to follow HEAD to some others, and a commit
# named outright would be read all the same.
_BRANCH = re.compile(r"refs/heads(?:/(?!\.)(?![^/]*\.\.)[A-Za-z0-9._+-]+(?<!\.lock)(?<!\.)(?=/|$))+")

# take() uses a log only where the store has no replace refs, grafts or shallow
# boundary. Git ignores them here, so one that comes and goes changes nothing.
_PLAIN_HISTORY = {"GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": os.devnull, "GIT_SHALLOW_FILE": ""}

_started = None


def command(root, commit) -> list:
    """The audit's command with HEAD's commit spelled out."""
    split = ARGS.index("--")
    return ["git", "-C", str(root), *_store_git_args(root), *ARGS[:split], commit, *ARGS[split:]]


def _read(path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b""


def settings(root):
    """The store's git configuration, the one thing left that can change the
    log of a fixed commit. None for a store with anything else that can:
    replace refs, grafts, a shallow boundary, configuration in an included
    file, or a shared git dir. Contents, because a rewritten file can keep
    its size and time."""
    dot = Path(root) / ".git"
    if any(os.path.lexists(dot / name) for name in ("commondir", "info/grafts", "shallow")):
        return None
    if any(files for _, _, files in os.walk(dot / "refs" / "replace")):
        return None
    found = [_read(dot / "config"), _read(dot / "config.worktree")]
    if b"refs/replace/" in _read(dot / "packed-refs") or any(b"include" in text.lower() for text in found):
        return None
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
        ref = head[5:].rstrip() if head.startswith("ref: ") else None
        if ref is not None and not _BRANCH.fullmatch(ref):
            return None
        commit = ((dot / ref).read_text(encoding="utf-8") if ref else head).rstrip()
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
        self.head, self.settings = head_key(root), settings(root)
        if self.head is None or self.settings is None:
            raise StoreError("a later change could not be seen")
        self.command = command(root, self.head[0])

    def run(self):
        self.process = subprocess.Popen(self.command, cwd=str(self.root), env={**self.env, **_PLAIN_HISTORY},
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL)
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
                or log.settings != settings(root)):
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
