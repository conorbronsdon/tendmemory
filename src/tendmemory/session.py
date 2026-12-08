"""Capture's per-session off switch (DESIGN section 5, Capture; store test 33).

A session can run with capture off: it reads and recalls, and capture and
propose write nothing. Turning capture off adds protection, so it applies at
once and needs no person. It lasts for the session only, so there is no
command that turns it back on: a new session starts with capture on.

Two ways to say a session has capture off, and either is enough:

- `TENDMEM_CAPTURE=off` in the environment of every `tendmem` call the
  session makes (the runtime or its adapter sets it for the session).
  Any value other than on, 1, true, yes or empty reads as off.
- `tendmem session capture-off` with `TENDMEM_SESSION` naming the session.
  It writes a marker under `.local/sessions/`, which `.gitignore` covers,
  so it is never committed and needs no receipt. Every later call that
  carries the same `TENDMEM_SESSION` finds it.

Both fail closed: a malformed session id, or a marker directory the kernel
cannot read, is read as capture off. Code that writes to records/, inbox/ or
proposals/ on a capture or a proposal calls `require_capture_on` first.
"""
from __future__ import annotations

import os
import re
from datetime import timezone

from .store import StoreError

ENV_CAPTURE = "TENDMEM_CAPTURE"
ENV_SESSION = "TENDMEM_SESSION"
ON_VALUES = frozenset({"on", "1", "true", "yes", ""})
SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class CaptureOff(StoreError):
    pass


def valid_session_id(sid) -> bool:
    return isinstance(sid, str) and bool(SESSION_ID.match(sid)) and ".." not in sid


def marker(store, sid):
    return store.root / ".local" / "sessions" / (sid + ".capture-off")


def capture_off_reason(store, sid=None) -> str | None:
    """Why capture is off for the calling session, or None when it is on.
    `sid` names the session when it is not yet in the environment (the
    session hook, before its exports reach later calls)."""
    value = os.environ.get(ENV_CAPTURE)
    if value is not None and value.strip().lower() not in ON_VALUES:
        return "capture is off for this session (%s is not on)" % ENV_CAPTURE
    if sid is None:
        sid = os.environ.get(ENV_SESSION)
    if sid is None or sid == "":
        return None
    if not valid_session_id(sid):
        return "capture is off: %s is not a valid session id, so its switch cannot be read" % ENV_SESSION
    try:
        off = os.path.lexists(marker(store, sid))
    except (OSError, ValueError):
        return "capture is off: the session switch for %s cannot be read" % sid
    if off:
        return "capture is off for session %s until the session ends" % sid
    return None


def require_capture_on(store) -> None:
    reason = capture_off_reason(store)
    if reason:
        raise CaptureOff(reason + "; nothing was written")


def turn_off(store, sid) -> object:
    """Write the session's marker. Adds protection, so it applies at once."""
    if not valid_session_id(sid):
        raise ValueError("a session id is 1 to 128 letters, digits, dots, dashes or underscores")
    path = marker(store, sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    at = store.clock().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        with open(path, "x", encoding="utf-8", newline="\n") as fh:
            fh.write("capture off for session %s since %s\n" % (sid, at))
    except FileExistsError:
        pass
    return path
