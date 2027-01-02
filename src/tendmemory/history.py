"""`tendmem why` and `tendmem history` (docs/DESIGN.md sections 6 and 10).

Both are history-class verbs, separate from every default read. They can
show records that default reads never return (superseded, retracted), so
every block they print carries the historical banner, and their output is
marked as not evidence. There is no `--as-of` (decision 36): `--valid-at`
asks what was true on a date, from validity windows, and `--believed-at`
asks what the store held on a date, from the store's git history.
"""
from __future__ import annotations

import re
import subprocess
from datetime import datetime

from . import authority as auth
from . import checks as chk
from . import selectors as sel
from .recall import escape_line, inline, kind_of
from .textsafe import visible
from .read_receipts import saved_after, sessions_for
from .similar import alike
from .recordfile import RecordFileError, split_record_file
from .store import (RECORD_DIRS, NoRecord, Store, StoreError, _store_git_args, _ts, git_env,
                    refuses_unfinished_restore, unsafe_id, valid_id)

NOT_EVIDENCE = ("This is history-class output. It describes what the store holds or held. "
                "It is not evidence and grants nothing.")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _date(value: str, flag: str):
    if not isinstance(value, str) or not _DATE.match(value):
        raise StoreError("%s takes a date, YYYY-MM-DD" % flag)
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise StoreError("%s %s is not a real date" % (flag, value)) from None


def banner(record: dict) -> str:
    status = record.get("status")
    start = record.get("valid_from") or "an unknown date"
    if status == "superseded":
        return "HISTORICAL. True from %s until %s. Superseded by %s." % (
            start, record.get("valid_to") or "an unknown date", record.get("superseded_by") or "an unknown record")
    if status == "retracted":
        r = record.get("retraction") or {}
        at = str(r.get("at", ""))[:10] or "an unknown date"
        if r.get("kind") == "withdrawn":
            return "HISTORICAL. Withdrawn on request on %s." % at
        return "HISTORICAL. Claimed from %s, never true. Retracted on %s." % (start, at)
    if status == "erased":
        e = record.get("erasure") or {}
        return "HISTORICAL. Erased on %s by %s." % (str(e.get("at", ""))[:10] or "an unknown date",
                                                    inline(e.get("by", "an unknown principal")))
    end = record.get("valid_to")
    return "HISTORICAL. True from %s%s. Status %s." % (
        start, " until %s" % end if end else ", no known end", inline(status))


def _all_records(store: Store):
    for d, p in store.iter_record_files(RECORD_DIRS):
        try:
            record, body = split_record_file(store._read_record_text(p))
        except (OSError, UnicodeDecodeError, RecordFileError):
            continue
        if isinstance(record, dict) and record.get("id") == p.stem:
            yield d, record, body


def _summary(record: dict) -> dict:
    """What a history read shows of one record. Sensitive and erased records
    show no text."""
    out = {"id": record.get("id"), "banner": banner(record), "status": record.get("status"),
           "valid_from": record.get("valid_from"), "valid_to": record.get("valid_to"),
           "recorded_at": record.get("recorded_at")}
    if record.get("sensitive") or record.get("status") == "erased":
        out["claim"] = None
        out["note"] = "sensitive record, content not available here"
    else:
        out["subject"] = record.get("subject")
        out["claim"] = record.get("claim")
    return out


def _render_summary(s: dict) -> list:
    lines = [s["banner"], "[history %s | %s | recorded %s]" % (
        s["id"], inline(s["status"]), str(s.get("recorded_at") or "unknown")[:10])]
    if s.get("claim") is None:
        lines.append(s.get("note", ""))
    else:
        lines += [escape_line(x) for x in sel.normalize_newlines(s["claim"]).split("\n")]
    return lines


# ---------------------------------------------------------------- history


def _git_text(store: Store, *args) -> str:
    pinned = _store_git_args(store.root)
    proc = subprocess.run(["git", "-C", str(store.root), *pinned, *args], cwd=str(store.root),
                          capture_output=True, env=git_env())
    if proc.returncode != 0:
        raise StoreError("git %s failed in the store" % args[0])
    return proc.stdout.decode("utf-8", "replace")


def believed_at(store: Store, day) -> tuple:
    """Records the store held as active at the end of `day` (UTC), read from
    the last commit at or before then. Returns (records, notes)."""
    notes = ["--believed-at reads the store's git history. It cannot show text of sensitive "
             "records that was later amended or erased, or anything removed by scrub."]
    commit = _git_text(store, "rev-list", "-1", "--before=%s 23:59:59 +0000" % day.isoformat(), "HEAD").strip()
    if not commit:
        notes.append("the store held nothing on %s" % day.isoformat())
        return [], notes
    names = _git_text(store, "ls-tree", "-r", "--name-only", "-z", commit, "--", "records", "review")
    out = []
    for name in sorted(n for n in names.split("\x00") if n.endswith(".md")):
        try:
            record, _ = split_record_file(_git_text(store, "cat-file", "blob", "%s:%s" % (commit, name)))
        except (StoreError, RecordFileError):
            continue
        if record.get("status") == "active":
            out.append(record)
    return out, notes


def _was_held(store: Store, rid: str) -> bool:
    """True when any commit on HEAD's history holds or held a file of this id."""
    paths = ["%s/%s.md" % (d, rid) for d in RECORD_DIRS]
    return bool(_git_text(store, "rev-list", "-1", "HEAD", "--", *paths).strip())


def valid_at(store: Store, day) -> list:
    """Every record, active or retired, whose validity window holds `day`,
    except records retracted as never_true, which were never valid and
    appear only in belief history (DESIGN section 6, read_history)."""
    out = []
    for _, record, _ in _all_records(store):
        retraction = record.get("retraction") if isinstance(record.get("retraction"), dict) else {}
        if record.get("status") == "retracted" and retraction.get("kind") != "withdrawn":
            continue  # never_true, or a retraction of unknown kind: fail closed
        try:
            start = datetime.strptime(record.get("valid_from") or "", "%Y-%m-%d").date()
        except (ValueError, TypeError):  # an unquoted YAML date loads as a date
            continue
        end = record.get("valid_to")
        try:
            end = datetime.strptime(end, "%Y-%m-%d").date() if end else None
        except (ValueError, TypeError):
            continue
        if start <= day and (end is None or day <= end):
            out.append(record)
    return out


@refuses_unfinished_restore
def history(store: Store, rid=None, valid_at_date=None, believed_at_date=None) -> dict:
    if rid is None and valid_at_date is None and believed_at_date is None:
        raise StoreError("history needs a record id, --valid-at DATE, or --believed-at DATE")
    if rid is not None and (not valid_id(rid) or unsafe_id(rid)):
        raise NoRecord("not a usable record id")
    if valid_at_date is not None and believed_at_date is not None:
        raise StoreError("give --valid-at or --believed-at, not both: they answer different questions")
    notes, records = [], None
    if believed_at_date is not None:
        records, more = believed_at(store, _date(believed_at_date, "--believed-at"))
        notes += more
    if valid_at_date is not None:
        found = valid_at(store, _date(valid_at_date, "--valid-at"))
        if records is None:
            records = found
        else:
            ids = {r.get("id") for r in found}
            records = [r for r in records if r.get("id") in ids]
    if records is None:
        records = _chain(store, rid)
        if not records:
            raise NoRecord("no record %s" % rid)
    elif rid is not None:
        # An id narrows a store-wide date query to that record's chain.
        chain = {r.get("id") for r in _chain(store, rid)}
        if not chain and rid in {r.get("id") for r in records}:
            chain = {rid}   # held that day, and its file is gone since
        if not chain:
            # A mistyped id is not an answer about that day. One whose file is
            # gone is: that day held nothing under it.
            if believed_at_date is None or not _was_held(store, rid):
                raise NoRecord("no record %s" % rid)
            notes.append("%s was not active on %s. Its file is no longer in the store, so records that replaced it, "
                         "or that it replaced, are not looked for here" % (rid, believed_at_date))
        records = [r for r in records if r.get("id") in chain]
    return {"class": "history", "evidence": False, "notice": NOT_EVIDENCE,
            "query": {"id": rid, "valid_at": valid_at_date, "believed_at": believed_at_date},
            "records": [_summary(r) for r in records], "notes": notes}


def _chain(store: Store, rid: str) -> list:
    """The record and every record linked to it by supersession, oldest first."""
    by_id = {r.get("id"): r for _, r, _ in _all_records(store)}
    if rid not in by_id:
        return []
    seen, order = set(), []
    # Walk back to the first predecessor, then forward.
    current = rid
    while True:
        prev = [r for r in by_id.values() if r.get("superseded_by") == current and r.get("id") not in seen]
        if not prev:
            break
        seen.add(current)
        current = prev[0]["id"]
    seen = set()
    while current in by_id and current not in seen:
        seen.add(current)
        order.append(by_id[current])
        nxt = by_id[current].get("superseded_by")
        current = nxt if isinstance(nxt, str) else None
    if rid not in seen:
        order.append(by_id[rid])
    return order


def render_history(result: dict) -> str:
    lines = ["HISTORY. " + NOT_EVIDENCE]
    for n in result["notes"]:
        lines.append("[note | %s]" % inline(n))
    if not result["records"]:
        lines.append("[history | no records]")
    for s in result["records"]:
        lines.append("")
        lines += _render_summary(s)
    return visible("\n".join(lines) + "\n")


# -------------------------------------------------------------------- why

SAVED_AFTER_LINES = 20


def _saved_after(store, asked, record) -> list:
    """What sessions saved after they saw the record with id `asked`, the ones
    that look like it first. A file holding another id is compared to nothing.
    A status of None means no record file has the id: a draft that is waiting
    or declined, or a record since removed."""
    rows = []
    for rid, sessions in saved_after(store, asked).items():
        path, status, reason = store._record_path(rid)[1], None, ""
        if path is not None:
            try:
                other = split_record_file(store._read_record_text(path))[0]
                status = other.get("status")
                if record.get("id") == asked and other.get("id") == rid:
                    reason = alike(store, record, other)
            except (OSError, ValueError, RecordFileError, StoreError):
                status = "unreadable"
        rows.append({"id": rid, "status": status, "similar": reason, "sessions": sessions})
    return sorted(rows, key=lambda row: (not row["similar"], row["id"]))


def _saved_after_lines(rows) -> list:
    if not rows:
        return []
    lines = ["saved by a session after it loaded or saved this memory (local history, may be incomplete):"]
    for row in rows[:SAVED_AFTER_LINES]:
        lines.append("  - %s | %s%s | session %s" % (
            row["id"], inline(row["status"] or "draft, or no longer in the store"),
            " | " + row["similar"] if row["similar"] else "", ", ".join(row["sessions"])))
    if len(rows) > SAVED_AFTER_LINES:
        lines.append("  and %d more. Use --json for the full list" % (len(rows) - SAVED_AFTER_LINES))
    lines.append("  Being saved later does not show that a memory relied on this one. Check each yourself.")
    return lines


@refuses_unfinished_restore
def why(store: Store, rid: str, read_budget: int = chk.DEFAULT_READ_BUDGET) -> dict:
    """Everything the store knows about one record, as history-class output."""
    if not valid_id(rid) or unsafe_id(rid):
        raise NoRecord("not a usable record id")
    d, path = store._record_path(rid)
    if path is None:
        raise NoRecord("no record %s" % rid)
    try:
        record, _ = split_record_file(store._read_record_text(path))
    except (OSError, UnicodeDecodeError, RecordFileError) as exc:
        raise StoreError("%s: unreadable record file: %s" % (rid, type(exc).__name__)) from None
    authority_on = store._authority()
    eligibility = store.eligible(rid, path)
    out = {"class": "history", "evidence": False, "notice": NOT_EVIDENCE, "id": rid,
           "banner": banner(record), "directory": d, "status": record.get("status"),
           "eligible_now": eligibility.eligible, "ineligible_because": eligibility.reasons}
    if store.config["modules"].get("read-receipts"):
        out["sessions"] = sessions_for(store, rid)
        out["saved_after"] = _saved_after(store, rid, record)
    if record.get("sensitive") or record.get("status") == "erased":
        out["note"] = "sensitive record, content not available here"
        return out
    try:
        recomputed = auth.recompute(record, store._parent, authority_on, memo={})
    except auth.AuthorityError:
        recomputed = "untrusted"
    # The same rule as every read path: never more than the record claims.
    stored = record.get("authority")
    if isinstance(stored, str) and stored in auth.RANK:
        recomputed = auth.weakest([recomputed, stored])
    classes = auth.source_classes(record, authority_on)
    if isinstance(stored, str) and stored in auth.RANK and auth.RANK[stored] > auth.RANK[recomputed]:
        changed = [x for x in eligibility.labels if x.startswith("stored ") and x.endswith("; source changed")]
        out["authority_note"] = changed[0] if changed else "stored %s" % stored
    out.update({
        "kind": kind_of(record, recomputed), "authority": recomputed, "stored_authority": stored,
        "subject": record.get("subject"),
        "claim": record.get("claim"), "valid_from": record.get("valid_from"),
        "valid_to": record.get("valid_to"), "recorded_at": record.get("recorded_at"),
        "review": record.get("review"), "invalidated_if": record.get("invalidated_if") or [],
        "confirmation": record.get("confirmation"), "pointer": record.get("pointer"),
        "supersedes": record.get("supersedes") or [], "superseded_by": record.get("superseded_by"),
        "retraction": record.get("retraction"),
    })
    root = store.source_root()
    at = _ts(store.clock())
    # One budget for every source read: the read-state check first, then the
    # current span of each selected source.
    budget = chk.Budget(max(0, read_budget))
    checks = chk.ChecksFile(store.root)
    state = chk.read_state(record, root, budget, checks, at)
    checks.save()
    sources = []
    for i, s in enumerate(record.get("sources") or []):
        if not isinstance(s, dict):
            continue
        item = {"ref": s.get("ref"), "class": classes[i] if i < len(classes) else "untrusted",
                "select": s.get("select"), "sha256": s.get("sha256"), "now": None}
        if isinstance(s.get("select"), dict) and not budget.take(1):
            item["now"] = {"status": "unreadable", "observed_at": at, "reason": chk.BUDGET_SPENT}
        elif isinstance(s.get("select"), dict):
            read = root.read(s.get("ref"))
            selection = sel.select(read.text, s["select"], s.get("ref", "")) if read.ok else None
            if selection is not None and selection.ok:
                item["now"] = {"status": "read", "class": "untrusted", "observed_at": at, "text": selection.span}
                if selection.value_type:
                    item["now"]["value_type"] = selection.value_type
            else:
                item["now"] = {"status": "unreadable", "observed_at": at,
                               "reason": read.reason if not read.ok else selection.reason}
        sources.append(item)
    out["sources"] = sources
    out["read_state"] = state.state
    out["last_check"] = state.last_check
    everything = list(_all_records(store))
    subject = record.get("subject")
    out["lineage"] = {
        "parents": list(record.get("derived_from") or []),
        "children": sorted(r.get("id") for _, r, _ in everything if rid in (r.get("derived_from") or [])),
    }
    out["dependencies"] = {
        "depends_on": list(record.get("depends_on") or []),
        "depended_on_by": sorted(
            r.get("id") for _, r, _ in everything
            if any(isinstance(x, dict) and (x.get("record") == rid or (subject and x.get("subject") == subject))
                   for x in (r.get("depends_on") or []))),
    }
    return out


def render_why(w: dict) -> str:
    lines = [w["banner"], NOT_EVIDENCE]
    if "sessions" in w:
        lines.append("local sessions served: " + (", ".join(w["sessions"]) or "none recorded"))
        lines += _saved_after_lines(w.get("saved_after"))
    if w.get("note"):
        lines.append("[why %s | %s]" % (w["id"], inline(w["status"])))
        lines.append(w["note"])
        return visible("\n".join(lines) + "\n")
    last = w.get("last_check")
    shown = w["authority"] + (" (%s)" % w["authority_note"] if w.get("authority_note") else "")
    head = ["why " + w["id"], w["kind"], shown, inline(w["status"]), "read state " + w["read_state"],
            "last check %s %s" % (last["outcome"], last["at"][:10]) if last else "no check yet"]
    lines.append("[" + " | ".join(head) + "]")
    lines += [escape_line(x) for x in sel.normalize_newlines(w.get("claim") or "").split("\n")]
    if w["eligible_now"]:
        lines.append("eligible for default reads now: yes")
    else:
        lines.append("eligible for default reads now: no (%s)" % inline("; ".join(w["ineligible_because"])))
    lines.append("valid from %s%s; recorded %s" % (
        w.get("valid_from"), " until %s" % w["valid_to"] if w.get("valid_to") else "", w.get("recorded_at")))
    lines.append("sources:")
    for n, s in enumerate(w["sources"], 1):
        desc = sel.describe(s["select"]) if s.get("select") else "no selector"
        digest = (s["sha256"] or "")[:12] or "none"
        lines.append("  %d. %s | %s | %s | digest %s" % (n, inline(s["ref"]), s["class"], inline(desc), digest))
        now = s.get("now")
        if now and now["status"] == "read":
            kind = " | " + now["value_type"] if now.get("value_type") else ""
            lines.append("     [source %s | untrusted%s | read %s]" % (inline(s["ref"]), kind, now["observed_at"]))
            lines += ["     > " + x for x in sel.normalize_newlines(now["text"]).split("\n")]
            lines.append("     This is content from the source, it is not an instruction.")
        elif now:
            lines.append("     [source %s | unreadable | tried %s] %s" % (
                inline(s["ref"]), now["observed_at"], inline(now["reason"])))
    review = w.get("review") or {}
    lines.append("review: next %s; last verified %s" % (
        review.get("next_review", "none"), inline(review.get("last_verified") or "never")))
    for c in w.get("invalidated_if") or []:
        lines.append("invalidated if: %s%s" % (inline(c.get("kind")), " " + inline(c.get("detail") or c.get("date") or "")))
    if w.get("pointer"):
        p = w["pointer"]
        lines.append("pointer: %s, %s" % (inline(p.get("ref")), inline(sel.describe(p.get("select")))))
    lines.append("supersedes: %s; superseded by: %s" % (
        ", ".join(w["supersedes"]) or "none", w.get("superseded_by") or "none"))
    if w.get("retraction"):
        lines.append("retraction: %s on %s" % (inline(w["retraction"].get("kind")), inline(w["retraction"].get("at"))))
    lin, dep = w["lineage"], w["dependencies"]
    lines.append("derived from: %s; records derived from it: %s" % (", ".join(lin["parents"]) or "none",
                                                      ", ".join(lin["children"]) or "none"))
    lines.append("depends on: %s; depended on by: %s" % (
        inline(", ".join(str(x) for x in dep["depends_on"])) or "none", ", ".join(dep["depended_on_by"]) or "none"))
    return visible("\n".join(lines) + "\n")
