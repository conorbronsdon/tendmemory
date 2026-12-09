"""Capture's per-session off switch (DESIGN section 5, Capture; store test 33).

A session can run with capture off: it reads and recalls, and capture and
propose write nothing. Turning capture off adds protection, so it applies at
once and needs no person.

Two ways to turn it off:

- `TENDMEM_CAPTURE=off` in the environment of a `tendmem` call. Any value
  other than on, 1, true, yes or empty reads as off. It covers only the
  calls that carry it.
- `tendmem session capture-off`. It writes one store-level marker,
  `.local/capture-off.json` (untracked, no receipt), naming the session
  that turned capture off when the runtime identifies it. While the marker
  exists every capture is refused, whatever session id the caller carries,
  a missing or empty one included. A caller cannot turn capture back on by
  dropping or changing its id.

The marker ends with the session, as the runtime reports it:

- Claude Code: its SessionStart hook (`tendmem adapter claude-code-start`)
  receives the session id from the runtime and removes a marker that names
  another session, or none. A resumed or compacted session keeps it.
- Codex has no session hook, so nothing reports a Codex session's end. The
  marker records `CODEX_THREAD_ID` and holds until a person deletes
  `.local/capture-off.json` (or a Claude Code session starts on the store).
- With no runtime identity the same holds. No command turns capture back
  on inside a session.

One marker serves the store: a second session's start clears a marker
another live session left. Per-session markers are a follow-up.

This is a tripwire like the person check: a process with the store's files
can delete the marker. A marker the kernel cannot read (a permission error,
a directory in its place, bad JSON) reads as off.
"""
from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from datetime import timezone

from .store import StoreError

ENV_CAPTURE = "TENDMEM_CAPTURE"
ENV_SESSION = "TENDMEM_SESSION"
ENV_CODEX_THREAD = "CODEX_THREAD_ID"
ON_VALUES = frozenset({"on", "1", "true", "yes", ""})
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


class CaptureOff(StoreError):
    pass


class _Unreadable(Exception):
    pass


def valid_session_id(sid) -> bool:
    return isinstance(sid, str) and SESSION_ID.fullmatch(sid) is not None and ".." not in sid


def identity() -> tuple:
    """(runtime, session id) as the runtime reports it, or (None, None).
    Codex sets CODEX_THREAD_ID on every shell call; the Claude Code hook
    exports TENDMEM_SESSION."""
    thread = os.environ.get(ENV_CODEX_THREAD)
    if thread:
        return "codex", thread
    sid = os.environ.get(ENV_SESSION)
    if sid:
        return "session", sid
    return None, None


def marker_path(store):
    return store.root / ".local" / "capture-off.json"


def read_marker(store):
    """The marker's content, or None when there is none. Anything but a
    missing file is unreadable, and unreadable reads as off."""
    path = marker_path(store)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise _Unreadable(type(exc).__name__) from None
    if not stat.S_ISREG(st.st_mode):
        raise _Unreadable("not a regular file")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise _Unreadable(type(exc).__name__) from None
    if not isinstance(data, dict):
        raise _Unreadable("not a JSON object")
    return data


def capture_off_reason(store, who=None) -> str | None:
    """Why capture is off for the caller, or None when it is on. `who` is a
    (runtime, session id) pair for a caller whose identity is not in the
    environment yet (the session hook)."""
    value = os.environ.get(ENV_CAPTURE)
    if value is not None and value.strip().lower() not in ON_VALUES:
        return "capture is off for this call (%s is not on)" % ENV_CAPTURE
    runtime, sid = who if who is not None else identity()
    if sid is not None and not valid_session_id(sid):
        return "capture is off: the session id is not valid, so the switch cannot be matched"
    try:
        mark = read_marker(store)
    except _Unreadable as exc:
        return "capture is off: the capture switch cannot be read (%s)" % exc
    if mark is None:
        return None
    owner = mark.get("session")
    return "capture is off since %s, turned off in session %s; it holds until that session ends" % (
        mark.get("since") or "an unknown time", owner or "with no runtime identity")


def require_capture_on(store) -> None:
    reason = capture_off_reason(store)
    if reason:
        raise CaptureOff(reason + "; nothing was written")


def turn_off(store) -> dict:
    """Write the store-level marker. Adds protection, so it applies at once."""
    runtime, sid = identity()
    if sid is not None and not valid_session_id(sid):
        raise ValueError("the session id is not valid: 1 to 128 letters, digits, dots, dashes or underscores")
    data = {"session": sid, "runtime": runtime,
            "since": store.clock().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    path = marker_path(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".capture-off-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return data


def new_session(store, sid) -> bool:
    """A new session started, as the runtime reports it (the session hook).
    Removes a marker that names another session, or none. Returns whether
    it removed one."""
    try:
        mark = read_marker(store)
    except _Unreadable:
        return False
    if mark is None or mark.get("session") == sid:
        return False
    try:
        os.remove(marker_path(store))
    except FileNotFoundError:
        return False
    return True

