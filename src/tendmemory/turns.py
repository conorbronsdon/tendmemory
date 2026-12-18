"""On-demand history for exact turn quotes still eligible in this store."""
from __future__ import annotations

import os
import stat
from pathlib import Path

from . import runtime_transcripts, session
from .schema import RECORD_SCHEMA
from .spans import span_digest
from .store import StoreError, refuses_unfinished_restore
from .textsafe import line

MAX_BYTES = 8 * 1024 * 1024
MAX_TEXT = RECORD_SCHEMA["$defs"]["source"]["properties"]["quote"]["maxLength"]
ROLES = ("user", "assistant", "tool")
NOTICE = ("Untrusted history. Check the current source before acting. "
          "Runtime logs may retain withdrawn or erased text.")


def _load(path, fmt, sid):
    """Read one explicit file. No runtime discovery or derived cache."""
    try:
        path = Path(path)
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES:
            raise ValueError
        with path.open("rb") as stream:
            if not os.path.samestat(before, os.fstat(stream.fileno())):
                raise ValueError
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError
        text = raw.decode("utf-8")
        # Conversion drops runtime metadata. Reject a conflicting session
        # before assigning citations, even if the same quote occurs twice.
        for row in runtime_transcripts._objects(text):
            if row.get("session", sid) != sid or row.get("sessionId", sid) != sid:
                raise ValueError
            if row.get("type") == "session_meta":
                payload = row.get("payload")
                if not isinstance(payload, dict) or payload.get("id") != sid:
                    raise ValueError
        return runtime_transcripts.convert(text, fmt)
    except (ValueError, RecursionError, OSError, TypeError, OverflowError):
        raise StoreError("expected one readable session file in the selected format, at most 8 MiB") from None


def _citations(store, sid):
    prefix = "session:" + sid + "/turn-"
    allowed = {}
    for rid, found in store.judge_record_files(include_sensitive=False):
        if not found.eligible or found.record.get("sensitive"):
            continue
        for source in found.record.get("sources") or []:
            ref, quote = source.get("ref", ""), source.get("quote")
            if (ref.startswith(prefix) and quote and len(quote) <= MAX_TEXT
                    and source.get("sha256") == span_digest(quote)):
                allowed.setdefault((ref, quote), set()).add(rid)
    return allowed


@refuses_unfinished_restore
def find_turns(store, sid, path, *, fmt="kernel", query=None, first=None, last=None,
               role=None, limit=10, list_only=False):
    """Rebuild a per-call citation index. Uncited neighbors are never returned."""
    if not session.valid_session_id(sid) or fmt not in runtime_transcripts.FORMATS:
        raise ValueError("invalid session or transcript format")
    if role is not None and role not in ROLES:
        raise ValueError("unknown role")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be between 1 and 50")
    if type(list_only) is not bool or sum([query is not None, first is not None, list_only]) != 1:
        raise ValueError("choose one of query, first turn or list")
    if query is not None and (not isinstance(query, str) or not query.strip() or len(query) > 4096):
        raise ValueError("provide a nonblank search of at most 4096 characters")
    if last is not None and first is None:
        raise ValueError("--last requires --first")
    if first is not None and last is None:
        last = first
    if last is not None and (type(first) is not int or type(last) is not int or
                             first < 1 or not first <= last < first + 50):
        raise ValueError("choose a range of 1 to 50 turns starting at turn 1 or later")
    session.require_capture_on(store)
    result = {"notice": NOTICE, "session": sid, "results": [], "more": False}
    allowed = _citations(store, sid)
    if not allowed:
        return result
    turns = _load(path, fmt, sid)
    # A withdrawal while the transcript was being read must take effect.
    current = _citations(store, sid)
    session.require_capture_on(store)
    needle = query.casefold() if query else ""
    for n, row in enumerate(turns, 1):
        if first is not None and not first <= n <= last:
            continue
        speaker, text = row.get("role"), row.get("text")
        if speaker not in ROLES or (role and speaker != role) or not text or len(text) > MAX_TEXT:
            continue
        ref = f"session:{sid}/turn-{n}"
        key = (ref, text)
        ids = allowed.get(key, set()) & current.get(key, set())
        if not ids or needle not in text.casefold():
            continue
        if len(result["results"]) == limit:
            result["more"] = True
            break
        item = {"ref": ref, "turn": n, "role": speaker, "record": min(ids)}
        if not list_only:
            item["text"] = text
        result["results"].append(item)
    return result


def render_turns(result):
    lines = [NOTICE]
    for item in result["results"]:
        lines.append("[history | %s | %s | %s]" % (item["ref"], item["role"], line(item["record"])))
        if "text" in item:
            lines.extend("> " + line(part) for part in item["text"].split("\n"))
    if not result["results"]:
        lines.append("No eligible turn matched.")
    if result["more"]:
        lines.append("More matches available. Narrow the search or increase --limit.")
    return "\n".join(lines) + "\n"
