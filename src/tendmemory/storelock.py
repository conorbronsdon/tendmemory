"""The store's write lock (DESIGN decision 54).

Two files in `.git`:

- `tendmem.oslock` is locked through the operating system, which lets go of
  it when the last process holding it ends, however it ends. It stays on
  disk. The git commands a write runs hold it too (child_kwargs), so when a
  write is killed the lock lasts until the git command it had started is done.
- `tendmem.lock` exists while a write runs. Older versions of this tool know
  only this file. It names its owner.

A `tendmem.lock` found while holding the operating system's lock was left by a
write that has ended, if that write held the same lock. Its text says whether
it did. Two systems that share a folder, such as Windows and WSL or two
containers, may not see each other's locks, so a file from another system is
never taken over, and neither is one that does not say.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .recordfile import replace_file

LOCK = "tendmem.lock"
OS_LOCK = "tendmem.oslock"
FORMAT = "tendmem-lock/1"

# The command this process runs, for the message another write prints. Only
# the command's name: its arguments can hold a claim.
command = None

_held = threading.local()


class Locked(Exception):
    pass


class _Unsupported(Exception):
    """This file system has no lock that ends with its process."""


# ------------------------------------------------ the operating system's lock

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _GENERIC_READ, _OPEN_ALWAYS, _NORMAL = 0x80000000, 4, 0x80
    _SHARING_VIOLATION = 32
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    _FILE_ID_INFO = 18

    def _acquire(path):
        """Open path sharing it with nobody. Unlike a byte-range lock, this
        is held by every process that has the handle. A virus scanner can
        have the file open for a moment, so a refusal is tried again."""
        for left in reversed(range(10)):
            handle = _k32.CreateFileW(str(path), _GENERIC_READ, 0, None, _OPEN_ALWAYS, _NORMAL, None)
            if handle != wintypes.HANDLE(-1).value:
                os.set_handle_inheritable(handle, True)
                return handle
            code = ctypes.get_last_error()
            if code != _SHARING_VIOLATION:
                raise OSError(None, ctypes.FormatError(code), str(path), code)
            if left:
                time.sleep(0.03)
        return None

    def _release(handle):
        _k32.CloseHandle(handle)

    def _file_id(handle) -> str | None:
        class FileIdInfo(ctypes.Structure):
            _fields_ = [("volume", ctypes.c_uint64), ("id", ctypes.c_ubyte * 16)]

        found = FileIdInfo()
        if not _k32.GetFileInformationByHandleEx(handle, _FILE_ID_INFO, ctypes.byref(found), ctypes.sizeof(found)):
            return None
        return "%x:%s" % (found.volume, bytes(found.id).hex()) if any(found.id) else None

    def child_kwargs() -> dict:
        handles = getattr(_held, "locks", None)
        if not handles:
            return {}
        info = subprocess.STARTUPINFO()
        info.lpAttributeList = {"handle_list": list(handles)}
        return {"startupinfo": info}
else:
    import fcntl

    _NO_LOCKS = {errno.ENOLCK, errno.ENOSYS, errno.EINVAL, errno.EBADF, errno.ENOTSUP, errno.EOPNOTSUPP}

    def _acquire(path):
        """Lock path. Another file can be put in its place while this one is
        opened and locked. Then the lock is on a file no other write will
        try, so it does not count."""
        fd = os.open(str(path), os.O_RDONLY | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in (errno.EWOULDBLOCK, errno.EACCES):
                return None
            if exc.errno in _NO_LOCKS:
                raise _Unsupported from None
            raise
        try:
            current = os.stat(str(path), follow_symlinks=False)
        except FileNotFoundError:
            current = None
        if current is None or not os.path.samestat(current, os.fstat(fd)):
            _release(fd)
            return None
        return fd

    def _release(fd):
        # Unlocked, not only closed: a finished write frees the store even if
        # something it started still has the descriptor.
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    def _file_id(fd) -> str | None:
        found = os.fstat(fd)
        return "%x:%x" % (found.st_dev, found.st_ino) if found.st_ino else None

    def child_kwargs() -> dict:
        fds = getattr(_held, "locks", None)
        return {"pass_fds": tuple(fds)} if fds else {}

_file_id.__doc__ = """Which file this handle has open, as opposed to a copy of it, or None.
Asked of the handle and not the path, which can come to name another file.
An id is not used again while a process has the file open, so if the writer
that recorded this id still ran, we could not have locked the file."""

child_kwargs.__doc__ = """subprocess arguments that make a child hold the locks this thread holds.
Every git command that can change the store takes them. One that only reads
objects may not: it leaves nothing for the next write to trip on."""


# --------------------------------------------------------------- the owner file


def _digest(text: str) -> str:
    # Machine ids are not for sharing, so a digest stands for one.
    return hashlib.sha256(("tendmem " + text).encode("utf-8")).hexdigest()[:16]


if sys.platform == "win32":
    _PROOF = ("machine", "boot")

    def _running_system() -> dict:
        """The machine id, and when Windows started, to 100 nanoseconds. The
        start time moves when the clock is set, and the bias undoes that."""
        import winreg

        class TimeOfDay(ctypes.Structure):  # SYSTEM_TIMEOFDAY_INFORMATION
            _fields_ = [("boot", ctypes.c_int64), ("now", ctypes.c_int64), ("zone_bias", ctypes.c_int64),
                        ("zone", ctypes.c_uint32), ("reserved", ctypes.c_uint32),
                        ("boot_bias", ctypes.c_uint64), ("sleep_bias", ctypes.c_uint64)]

        out, info = {}, TimeOfDay()
        if ctypes.WinDLL("ntdll").NtQuerySystemInformation(3, ctypes.byref(info), ctypes.sizeof(info), None) == 0:
            out["boot"] = str(info.boot - info.boot_bias)
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            out["machine"] = _digest(str(winreg.QueryValueEx(key, "MachineGuid")[0]))
        return out
elif sys.platform == "darwin":
    _PROOF = ("boot",)

    def _running_system() -> dict:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        value, size = ctypes.create_string_buffer(64), ctypes.c_size_t(64)
        if libc.sysctlbyname(b"kern.bootsessionuuid", value, ctypes.byref(size), None, ctypes.c_size_t(0)):
            raise OSError(ctypes.get_errno(), "no boot session id")
        return {"boot": value.value.decode("ascii")}
else:
    _PROOF = ("boot", "mounts")

    def _running_system() -> dict:
        """The boot id is random at each start of the kernel, so equal ones
        are one running kernel. A container or a WSL distribution on that
        kernel has mounts of its own, and may not share our locks."""
        return {"boot": Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip(),
                "mounts": os.readlink("/proc/self/ns/mnt")}


def _system() -> dict:
    """Which running system this is, as far as it decides who shares our locks."""
    out = {"os": sys.platform, "host": socket.gethostname()}
    with contextlib.suppress(OSError, ValueError, AttributeError):
        out.update(_running_system())
    return out


def _owner(locked_file, erases=None) -> dict:
    """locked_file is the _file_id of the file we locked, or None."""
    return {"format": FORMAT, "os_locked": bool(locked_file), "locked_file": locked_file,
            "command": command, "erases": erases, "pid": os.getpid(),
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "system": _system()}


def _bytes(owner: dict) -> bytes:
    return (json.dumps(owner, indent=2, sort_keys=True) + "\n").encode("utf-8")


def read_owner(path):
    """The owner path names, or None when it does not name one."""
    try:
        with open(path, "rb") as fh:
            data = json.loads(fh.read(4096))
    except (OSError, ValueError, RecursionError):
        return None
    if (not isinstance(data, dict) or data.get("format") != FORMAT or not isinstance(data.get("system"), dict)
            or not isinstance(data.get("pid"), int) or not isinstance(data.get("os_locked"), bool)
            or not isinstance(data.get("at"), str)):
        return None
    if not (isinstance(data.get("command"), str) and re.fullmatch(r"[a-z][a-z-]{0,30}", data["command"])):
        data["command"] = None
    return data


def mark_unfinished(git_dir) -> None:
    """Say in the owner file that this write has started something git status
    does not show. Unless the write then succeeds, no other write goes ahead
    until a person has looked."""
    path = Path(git_dir) / LOCK
    replace_file(path, _bytes(dict(read_owner(path) or _owner(False), unfinished=True)))


def _shared_our_lock(owner: dict, locked_file) -> bool:
    """Whether the write that made this owner file had to lock the very file
    we now hold, so that it has ended. A sync tool can copy the owner file
    into another copy of the store, where it says nothing about our lock."""
    return bool(owner["os_locked"] and locked_file and owner.get("locked_file") == locked_file
                and _same_system(owner["system"]))


def _same_system(theirs: dict) -> bool:
    """True only with proof. A restart is not told apart from another computer
    that looks like this one, so a lock from before it is left for a person."""
    ours = _system()
    return all(ours.get(k) and theirs.get(k) == ours[k] for k in ("os", "host", *_PROOF))


def describe(owner: dict) -> str:
    where = "" if owner["system"].get("host") == socket.gethostname() else " on %s" % owner["system"].get("host")
    if owner["system"].get("os") != sys.platform:
        where += " (%s)" % owner["system"].get("os")
    return "%s, process %d%s, started %s" % (
        "`tendmem %s`" % owner["command"] if owner["command"] else "a tendmem write", owner["pid"], where,
        owner["at"])


def _busy(path, owner) -> Locked:
    return Locked("store is locked by another write (%s). Wait for it to finish, or answer it if it is asking "
                  "you something" % (describe(owner) if owner else path))


def _not_ours(path, owner) -> Locked:
    if owner is None:
        return Locked("store is locked by another write (%s), which does not say what made it; remove that file "
                      "if no write is running" % path)
    return Locked("store is locked by another write (%s). This process cannot tell whether that one is still "
                  "running; if it is not, remove %s" % (describe(owner), path))


def _remove(path) -> None:
    """Remove the owner file. Windows refuses while another process reads it.
    One that stays is harmless: the next write finds its owner gone."""
    for left in reversed(range(20)):
        try:
            os.remove(path)
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if left:
                time.sleep(0.01)


# --------------------------------------------------------------------- the lock


@contextlib.contextmanager
def hold(git_dir, left_behind, erases=None):
    """Hold the store's lock, or raise Locked at once.

    left_behind(owner, entering) runs when the write that made the owner file
    has ended without removing it. It returns why this write may not go
    ahead, or None. A refusal leaves the owner file, so later writes are
    refused too. When this write fails, an old owner file whose write had
    left something unfinished (entering False says so) goes back while that is
    still so. One whose write had finished does not: what is unfinished now is
    this write's.

    erases is the id of the record this write erases. The owner file names
    it, so that only an erase of the same record finishes this one."""
    path = Path(git_dir) / LOCK
    try:
        handle = _acquire(Path(git_dir) / OS_LOCK)
    except _Unsupported:
        handle = None
    else:
        if handle is None:
            raise _busy(path, read_owner(path))
        locks = _held.__dict__.setdefault("locks", [])
        locks.append(handle)
    try:
        gone = None
        locked_file = None if handle is None else _file_id(handle)
        ours = _bytes(_owner(locked_file, erases))
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0))
        except FileExistsError:
            gone = read_owner(path)
            if gone is None or not _shared_our_lock(gone, locked_file):
                raise _not_ours(path, gone) from None
            problem = left_behind(gone, True)
            if problem:
                raise Locked(problem) from None
            if not left_behind(gone, False):
                gone = None
            replace_file(path, ours)
        else:
            try:
                os.write(fd, ours)
            finally:
                os.close(fd)
        done = False
        try:
            yield
            done = True
        finally:
            if not done and (read_owner(path) or {}).get("unfinished"):
                pass  # mark_unfinished: the file stays, and says so
            elif gone is not None and left_behind(gone, False):
                replace_file(path, _bytes(gone))
            else:
                _remove(path)
    finally:
        if handle is not None:
            locks.remove(handle)
            _release(handle)
