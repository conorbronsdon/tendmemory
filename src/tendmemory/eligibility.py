"""The one eligibility check for default reads (DESIGN section 5, Recall).

Every default read path calls eligibility_reasons(). An empty list means the
record may be returned. Slice A has one default read path, `get`.

Not checked here yet, with the reason:
- check 4, stale through lineage: lineage staleness arrives with supersede
  and apply. Parents are checked for eligibility.
- check 5, readers: on the file backend access is the store boundary
  (decision 19), and slice A has no caller identity.
"""
from __future__ import annotations

from datetime import date

from . import authority as auth
from .schema import record_errors


def _d(value):
    if value is None:
        return None
    return date.fromisoformat(value) if isinstance(value, str) else None


def eligibility_reasons(record: dict, today: date, lookup_parent, _seen=None) -> list:
    """Reasons this record may not be returned by a default read."""
    seen = set() if _seen is None else _seen
    rid = record.get("id")
    if rid in seen:
        return ["derived_from cycle"]
    seen = seen | {rid}
    reasons = []
    core = record_errors(record, "minimal", authority=False)
    if core:
        reasons.append("fails the core schema")
        return reasons
    if record.get("status") != "active":
        reasons.append("status is %s" % record.get("status"))
    start = _d(record.get("valid_from"))
    if start is not None and today < start:
        reasons.append("not valid until %s" % start.isoformat())
    end = _d(record.get("valid_to"))
    if end is not None and today > end:
        reasons.append("validity ended %s" % end.isoformat())
    deadlines = []
    for cond in record.get("invalidated_if") or []:
        if cond.get("kind") == "date_reached":
            deadlines.append(("date_reached", _d(cond.get("date"))))
    nr = _d((record.get("review") or {}).get("next_review"))
    if nr is not None:
        deadlines.append(("next_review", nr))
    if not deadlines:
        reasons.append("has no review date and no date_reached condition")
    for kind, when in deadlines:
        if when is not None and today >= when:
            reasons.append("%s %s has arrived" % (kind, when.isoformat()))
    if record.get("sensitive"):
        reasons.append("sensitive record, content not available here")
    parent_classes = []
    for pid in record.get("derived_from") or []:
        parent = lookup_parent(pid)
        if parent is None:
            reasons.append("parent %s not found" % pid)
            continue
        parent_classes.append(parent.get("authority", "agent_report"))
        if eligibility_reasons(parent, today, lookup_parent, seen):
            reasons.append("parent %s is not eligible" % pid)
    sources = [s.get("authority", "agent_report") for s in record.get("sources") or []]
    try:
        recomputed = auth.record_authority(sources, parent_classes)
        auth.check_stored(record.get("authority"), recomputed)
    except auth.AuthorityError as exc:
        reasons.append(str(exc))
    return reasons
