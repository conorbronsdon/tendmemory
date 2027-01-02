"""Entry points the runtime adapters call (adapters/ in the repository).

`tendmem adapter claude-code-start` is Claude Code's SessionStart hook. It
reads the hook's input (JSON on stdin), exports the session id and the
transcript path to every later shell call in the session through the file
Claude Code names in CLAUDE_ENV_FILE, and prints the hot set, loaded
through the kernel, and the session's capture state; Claude Code adds what
the hook prints to the session's context. It never clears a capture-off
switch (session.py).

`tendmem adapter session-start` loads the same kernel hot set and source
change cue for the other runtimes. The cue is an advisory comparison of
two source commits, never a verification result or new evidence.

A hook never blocks the session: when there is no store, the hot set cannot
be regenerated, or the exports cannot be written, it says so (on stdout for
the context, on stderr for the export) and exits 0. It never prints a stale
copy of the hot set.
"""
from __future__ import annotations

import copy
import hashlib
import itertools
import json
import os
import re
import shlex
import sys

from . import checking, checks, hotset, reader, session
from .config import ConfigError
from .credentials import find_credentials
from .read_receipts import _local_only
from .recordfile import replace_file
from .store import RECORD_ID_RE, StoreError
from .textsafe import line


MAX_SOURCE_READS = 32
MAX_IDS = 5
MAX_ROOT_ENTRIES = 1000
_SEVERAL = ("not compared: source_root looks like a folder of Git checkouts, a layout this check does not support yet"
            " | verify with tendmem recall --resolve SUBJECT")
_MARK = re.compile(rb"([a-f0-9]{64}) ([a-f0-9]{40}|[a-f0-9]{64})\n")


def _baseline(store, path):
    """Only the ignored, local cache. Never accept an arbitrary revision."""
    if store._crosses_a_link(path) or not _local_only(store, path):
        raise StoreError("session baseline is not local")
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if not store._is_plain_file(path) or st.st_nlink != 1:
        raise StoreError("unsafe session baseline")
    with path.open("rb") as stream:
        raw = stream.read(160)
    if not _MARK.fullmatch(raw):
        raise StoreError("invalid session baseline")
    return raw


def _compare(root, base, head, records):
    # Hot first, then id. A missing or corrupt marker never supplies an
    # id, source path or command. Only the current eligibility scan can.
    candidates = [(rid, rec) for rid, rec in records
                  if RECORD_ID_RE.fullmatch(rid) and not find_credentials(rid)]
    candidates.sort(key=lambda pair: (not (pair[1].get("retrieval") or {}).get("hot"), pair[0]))
    report = checking.diff_records(root, base, head, candidates, budget=checks.Budget(MAX_SOURCE_READS))
    ids = [a.id for a in report.affected]
    parts = []
    if ids:
        shown = ", ".join(ids[:MAX_IDS])
        if len(ids) > MAX_IDS:
            shown += " and %d more" % (len(ids) - MAX_IDS)
        status = "changed or unavailable" if report.unreadable else "changed"
        parts.append("committed spans %s for %s" % (status, shown))
    if report.limited:
        parts.append("partial check (read budget reached)")
    if report.unreadable and not ids:
        parts.append("some spans unavailable")
    if parts:
        parts.append("verify with tendmem recall --resolve SUBJECT")
    return " | ".join(parts)


def _holds_repositories(path) -> bool:
    """Whether a source root that is not a work tree has one directly under
    it. Looks at names only, through no link, and runs no Git there."""
    with os.scandir(path) as entries:
        for entry in itertools.islice(entries, MAX_ROOT_ENTRIES):
            if entry.is_dir(follow_symlinks=False) and os.path.lexists(os.path.join(entry.path, ".git")):
                return True
    return False


def _changes(store, records, epoch, who):
    root = store.source_root()
    if not root.configured:
        return ""
    if root.problem() or root.root_link_problem():
        return "source Git history unavailable"
    if not reader.is_work_tree(root.root):
        return _SEVERAL if _holds_repositories(root.root) else "source Git history unavailable"
    head = reader.resolve_commit(root.root, "HEAD")
    key = hashlib.sha256(os.fsencode(os.path.normcase(root.root))).hexdigest()
    current = ("%s %s\n" % (key, head)).encode("ascii")
    if not _MARK.fullmatch(current):
        return "source Git history unavailable"

    private = bool(session.capture_off_reason(store, who))
    path = store.root / ".derived" / "session-start"
    previous = _baseline(store, path)
    if current == previous:
        return ""
    compared = False
    if previous is None:
        summary = "source baseline saved for next start"
    else:
        previous_key, base = previous.decode("ascii").split()
        summary = "source baseline reset"
        if previous_key == key:
            try:
                prior = reader.resolve_commit(root.root, base)
            except reader.GitError:
                # The last commit may have disappeared after a history rewrite.
                prior = None
            if prior == base:
                summary = _compare(root, base, head, records)
                compared = True
    # Capture can turn off while the source comparison runs.
    if private or session.capture_off_reason(store, who):
        return summary if compared else ""
    store._read_end(epoch)
    # A concurrent start may already have moved this checkpoint.
    if _baseline(store, path) != previous:
        return "source baseline changed during load"
    replace_file(path, current)
    return summary


def session_start(store, *, session_id=None, hook=False) -> int:
    """One hot load and at most one bounded, local, id-only cue."""
    # Isolate the load from a live reader on the calling store. This
    # includes authority verification, which also consults source_root().
    view = copy.copy(store)
    why = "nothing loaded. Run tendmem doctor for details."
    enabled = os.environ.get("TENDMEM_SESSION_CHECK", "on").strip().lower() in session.ON_VALUES
    records = [] if enabled else None
    try:
        view._shared_root = store.source_root(remote_sources=False)
        epoch = view._read_begin()
        load = hotset.load(view, session_id=session_id, session_records=records)
        if not load.ok:
            if load.over_budget:
                why = "over budget, nothing loaded. Run tendmem hot."
            raise StoreError("hot set unavailable")
        summary = ""
        if enabled:
            try:
                who = ("session", session_id) if session_id else None
                summary = _changes(view, records, epoch, who)
            except (StoreError, OSError, ValueError, RuntimeError, reader.GitError):
                # A missing comparison must not discard an otherwise valid
                # load. Never send paths or exception text to the model.
                summary = "comparison unavailable"
        view._read_end(epoch)
    except (StoreError, OSError, ValueError, RuntimeError):
        print("[hot set | %s]" % why, file=sys.stdout if hook else sys.stderr)
        return 0 if hook else 1
    sys.stdout.write(load.text)
    if summary:
        print("[source check | %s]" % summary)
    return 0


def _hook_input() -> dict:
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _export(values: dict) -> bool:
    """Append the exports for every later shell call. Claude Code sets
    CLAUDE_ENV_FILE for hooks when its shell is bash; a missing file, or one
    that cannot be written, is reported on stderr and the session goes on
    without the exports. Returns whether later calls will carry them."""
    if not values:
        return True
    target = os.environ.get("CLAUDE_ENV_FILE")
    if not target:
        print("tendmem: CLAUDE_ENV_FILE is not set, so later calls in this session carry no session "
              "id or transcript: restatement matching is unavailable", file=sys.stderr)
        return False
    try:
        with open(target, "a", encoding="utf-8", newline="\n") as fh:
            for key, value in values.items():
                fh.write("export %s=%s\n" % (key, shlex.quote(value)))
    except OSError as exc:
        print("tendmem: could not write CLAUDE_ENV_FILE (%s); later calls in this session carry no "
              "session id or transcript" % type(exc).__name__, file=sys.stderr)
        return False
    return True


def claude_code_question(store_factory, args) -> int:
    """Claude Code's PreToolUse and PostToolUse hook for its question tool:
    a click on a question Tend wrote can record a review decision
    (review_chat). Any other question is left alone."""
    from . import review_chat

    # The hook's input is UTF-8 whatever the console's code page is.
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="strict")
    out = review_chat.hook(lambda: store_factory(args), _hook_input())
    if out is not None:
        print(json.dumps(out))
    return 0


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
    # The plugin names the store in the hook's own arguments. Later shell
    # calls have to use that store too, whatever the shell started with.
    chosen = getattr(args, "store", None)
    if isinstance(chosen, str) and chosen and "\n" not in chosen:
        values["TENDMEM_STORE"] = os.path.abspath(chosen)
        if getattr(args, "runtime", None):
            values["TENDMEM_RUNTIME"] = args.runtime
    exported = _export(values)
    if "TENDMEM_STORE" in values and not exported:
        # Without these a later call could write to whatever store the shell
        # names, and a capture could not be checked against the transcript.
        note = ("[tendmem | later shell calls carry neither this store nor the transcript. Right after "
                "tendmem, add --store %s" % shlex.quote(line(values["TENDMEM_STORE"])))
        if "TENDMEM_TRANSCRIPT" in values:
            note += (" and after tendmem capture add --transcript %s --transcript-format claude-code"
                     % shlex.quote(line(values["TENDMEM_TRANSCRIPT"])))
        print(note + ". Do this in every command this session.]")
    try:
        store = store_factory(args)
    except (StoreError, ConfigError, OSError, ValueError, RuntimeError):
        print("[tendmem | no store loaded. Check TENDMEM_STORE and run tendmem doctor.]")
        return 0
    if sid and data.get("source") == "compact":
        from .file_hook import context_lost

        try:
            context_lost(store, sid)
        except (StoreError, OSError, ValueError):
            pass  # The optional file hook may stay quiet. The start goes on.
    session_start(store, session_id=sid or "", hook=True)
    reason = session.capture_off_reason(store, ("session", sid) if sid else None)
    # The local diagnostic can name the session that opted out. Keep it
    # out of other sessions and the context sent to a model.
    print("capture: off" if reason else "capture: on")
    return 0
