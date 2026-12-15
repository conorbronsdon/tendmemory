"""Rehearse the session-start source cue in a disposable vendor demo."""
from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from . import adapters, demo, sdk
from .store import StoreError, commit_identity


def _start(store, setting):
    out = io.StringIO()
    with patch.dict(os.environ, TENDMEM_SESSION_CHECK=setting), redirect_stdout(out), redirect_stderr(io.StringIO()):
        code = adapters.session_start(store, session_id="startup-pair")
    return out.getvalue() if code == 0 else ""


def _pair(store, rid, cue):
    # Off must leave the checkpoint untouched so on sees the same change.
    off = _start(store, "off")
    on = _start(store, "on")
    repeat = _start(store, "on")
    return (rid in off and "[source check" not in off
            and on == off + ("[source check | " + cue + "]\n" if cue else "")
            and repeat == off)


def _exercise(sample):
    target = demo.VALUE_IDS[0]
    pointer = demo.POINTER_ID
    stores = (("value", sample.store, target), ("pointer", sample.pointer_store, pointer))
    rows = []

    def check(case, passed):
        rows.append({"case": case, "passed": bool(passed)})

    def live(status, date):
        entry = sdk.lookup(sample.pointer_store, pointer, fresh=True).entry or {}
        source = entry.get("resolved") or {}
        return (entry.get("read_state") == "verified" and source.get("status") == "read"
                and source.get("class") == "untrusted"
                and (source.get("text") or "").split() == ["Status:", status, "Date:", date])

    def values():
        return [(sdk.lookup(sample.store, rid).entry or {}).get("read_state") for rid in demo.VALUE_IDS]

    for kind, store, rid in stores:
        check(kind + "-baseline", _pair(store, rid, "source baseline saved for next start"))
        check(kind + "-unchanged", _pair(store, rid, ""))
    check("original-values", values() == ["verified"] * len(demo.VALUE_IDS))
    check("verified-before-change", sdk.lookup(sample.store, target, fresh=True).entry is not None)
    check("original-pointer", live("Pending", "2026-10-05"))

    demo.mutate(sample)
    verify = " | verify with tendmem recall --resolve SUBJECT"
    check("changed-value-only", _pair(sample.store, target, "committed spans changed for " + target + verify))
    check("unchanged-pointer-evidence", _pair(sample.pointer_store, pointer, ""))
    check("changed-row-and-controls", values() == ["source changed", "verified", "verified"])
    stale = sdk.lookup(sample.store, target, fresh=True)
    check("withheld-after-change", stale.entry is None and not stale.render() and stale.sha256 is None)
    check("live-pointer-after-change", live("Approved", "2026-11-18"))

    # Move only the throwaway demo register. A working-tree move alone
    # would not exercise the adapter's comparison of committed spans.
    identity = commit_identity(sample.src)
    demo._src_git(sample.src, identity, "mv", "--", demo.REGISTER, "ops/archived.md")
    demo._src_git(sample.src, identity, "commit", "-q", "--no-verify", "-m", "archive register")
    for kind, store, rid in stores:
        ids = demo.VALUE_IDS if kind == "value" else (pointer,)
        cue = "committed spans changed or unavailable for " + ", ".join(ids) + verify
        check(kind + "-missing-source", _pair(store, rid, cue))
    check("missing-values", values() == ["unverifiable"] * len(demo.VALUE_IDS))
    entry = sdk.lookup(sample.pointer_store, pointer, resolve=True).entry or {}
    source = entry.get("resolved") or {}
    check("no-pointer-fallback", entry.get("read_state") == "unverifiable"
          and source.get("status") == "unreadable" and source.get("text") is None)
    check("withheld-while-unavailable", sdk.lookup(sample.pointer_store, pointer, fresh=True).entry is None)
    demo._src_git(sample.src, identity, "mv", "--", "ops/archived.md", demo.REGISTER)
    demo._src_git(sample.src, identity, "commit", "-q", "--no-verify", "-m", "recover register")
    check("recovered-pointer", live("Approved", "2026-11-18"))
    check("no-stale-revival", sdk.lookup(sample.store, target, fresh=True).entry is None)
    return rows


def main():
    def clock():
        return datetime(2026, 11, 19, 10, tzinfo=timezone.utc)

    env = {"TENDMEM_REMOTE_OFFLINE": "1"}
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = "Tend Rehearsal"
        env[f"GIT_{role}_EMAIL"] = "rehearsal@example.invalid"
    try:
        with patch.dict(os.environ, env), tempfile.TemporaryDirectory(prefix="tend-startup-") as path:
            rows = _exercise(demo.build(path, clock=clock))
    except (OSError, StoreError, subprocess.SubprocessError):
        rows = [{"case": "rehearsal-unavailable", "passed": False}]
    failures = sum(not row["passed"] for row in rows)
    print(json.dumps({"format": "tendmemory-startup-pair/1", "valid_eval_result": False,
                      "checks": rows, "failures": failures}, indent=2))
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
