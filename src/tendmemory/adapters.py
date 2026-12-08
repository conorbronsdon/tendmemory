"""Entry points the runtime adapters call (adapters/ in the repository).

`tendmem adapter claude-code-start` is Claude Code's SessionStart hook. It
reads the hook's input (JSON on stdin), exports the session id and the
transcript path to every later shell call in the session through the file
Claude Code names in CLAUDE_ENV_FILE, and prints the hot set, loaded through
the kernel, and the session's capture state; Claude Code adds what the hook
prints to the session's context.

A hook never blocks the session: when there is no store, or the hot set
cannot be regenerated, it prints that nothing was loaded and why, and exits
0. It never prints a stale copy of the hot set.
"""
from __future__ import annotations

import json
import os
import shlex
import sys

from . import hotset, session
from .store import StoreError
from .config import ConfigError


def _hook_input() -> dict:
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _export(values: dict) -> None:
    target = os.environ.get("CLAUDE_ENV_FILE")
    if not target or not values:
        return
    with open(target, "a", encoding="utf-8", newline="\n") as fh:
        for key, value in values.items():
            fh.write("export %s=%s\n" % (key, shlex.quote(value)))


def claude_code_start(store_factory, args) -> int:
    data = _hook_input()
    values = {}
    sid = data.get("session_id")
    if isinstance(sid, str) and session.valid_session_id(sid):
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
    load = hotset.load(store)
    if load.ok:
        sys.stdout.write(load.text)
    else:
        print("[hot set | %s]" % load.reason)
    reason = session.capture_off_reason(store, values.get(session.ENV_SESSION))
    print("capture: off (%s)" % reason if reason else "capture: on")
    return 0
