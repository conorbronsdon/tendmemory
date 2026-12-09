"""Entry points the runtime adapters call (adapters/ in the repository).

`tendmem adapter claude-code-start` is Claude Code's SessionStart hook. It
reads the hook's input (JSON on stdin), exports the session id and the
transcript path to every later shell call in the session through the file
Claude Code names in CLAUDE_ENV_FILE, ends a capture-off switch left by an
earlier session, and prints the hot set, loaded through the kernel, and the
session's capture state; Claude Code adds what the hook prints to the
session's context.

A hook never blocks the session: when there is no store, the hot set cannot
be regenerated, or the exports cannot be written, it says so (on stdout for
the context, on stderr for the export) and exits 0. It never prints a stale
copy of the hot set.
"""
from __future__ import annotations

import json
import os
import shlex
import sys

from . import hotset, session
from .config import ConfigError
from .store import StoreError


def _hook_input() -> dict:
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _export(values: dict) -> None:
    """Append the exports for every later shell call. Claude Code sets
    CLAUDE_ENV_FILE for hooks when its shell is bash; a missing file, or one
    that cannot be written, is reported on stderr and the session goes on
    without the exports."""
    if not values:
        return
    target = os.environ.get("CLAUDE_ENV_FILE")
    if not target:
        print("tendmem: CLAUDE_ENV_FILE is not set, so later calls in this session carry no session "
              "id or transcript: restatement matching is unavailable, and a capture-off switch holds "
              "until a new session's start or a person clears it", file=sys.stderr)
        return
    try:
        with open(target, "a", encoding="utf-8", newline="\n") as fh:
            for key, value in values.items():
                fh.write("export %s=%s\n" % (key, shlex.quote(value)))
    except OSError as exc:
        print("tendmem: could not write CLAUDE_ENV_FILE (%s); later calls in this session carry no "
              "session id or transcript" % type(exc).__name__, file=sys.stderr)


def claude_code_start(store_factory, args) -> int:
    data = _hook_input()
    values = {}
    sid = data.get("session_id")
    if not (isinstance(sid, str) and session.valid_session_id(sid)):
        sid = None
    if sid:
        values[session.ENV_SESSION] = sid
    path = data.get("transcript_path")
    if isinstance(path, str) and path and "\n" not in path:
        values["TENDMEM_TRANSCRIPT"] = path
        values["TENDMEM_TRANSCRIPT_FORMAT"] = "claude-code"
    _export(values)
    try:
        store = store_factory(args)
    except (StoreError, ConfigError, ValueError) as exc:
        print("[tendmem | no store loaded: %s]" % exc)
        return 0
    # Only the runtime's own session id ends a switch an earlier session
    # turned off; a hook run without one leaves it in place.
    if sid and session.new_session(store, sid):
        print("[tendmem | capture was off in an earlier session; this new session starts with it on]")
    load = hotset.load(store)
    if load.ok:
        sys.stdout.write(load.text)
    else:
        print("[hot set | %s]" % load.reason)
    reason = session.capture_off_reason(store, ("session", sid) if sid else None)
    print("capture: off (%s)" % reason if reason else "capture: on")
    return 0
