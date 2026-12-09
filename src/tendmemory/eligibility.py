"""The one eligibility check for default reads (DESIGN section 5, Recall).

Every default read path calls eligibility_reasons(), through Store.eligible():
`get`, `recall`, and pointer resolution. An empty list means the record may
be returned.

Not checked here yet, with the reason:
- check 4, stale through lineage: lineage staleness marks arrive with
  supersede and apply. Every parent must itself be eligible, so a record
  derived from a superseded or retracted record is already excluded.
- check 5, readers: on the file backend access is the store boundary
  (decision 19), and slice A has no caller identity.
"""
from __future__ import annotations

import copy
from datetime import date

from . import authority as auth
from .schema import record_errors


class _BadDate(ValueError):
    pass


def _d(value, field):
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        # The value is data: the error names the field, never the text.
        raise _BadDate(field) from None


def with_recomputed_authority(record: dict, lookup_parent, authority_module: bool, _auth_memo=None) -> tuple:
    """(copy of record with every source class and the record's authority as
    the kernel recomputes them now, recomputed record authority)."""
    stamped = copy.deepcopy(record)
    classes = auth.source_classes(record, authority_module)
    if isinstance(stamped.get("sources"), list):
        for source, cls in zip(stamped["sources"], classes):
            if isinstance(source, dict):
                source["authority"] = cls
    recomputed = auth.recompute(record, lookup_parent, authority_module, memo=_auth_memo)
    stamped["authority"] = recomputed
    return stamped, recomputed


def core_reasons(record, lookup_parent, authority_module: bool, _auth_memo=None, schema_errors=None) -> list:
    """Check 6: the file passes the core schema with authority recomputed,
    and its stored authority is not above the recomputed value.

    ``schema_errors(record)`` is the core-schema check; by default the
    shipped schema's. A writer passes the check at its store's declared
    spec version, whose messages name a field a later version added."""
    if not isinstance(record, dict):
        return ["fails the core schema"]
    if schema_errors is None:
        if record_errors(record, "minimal", authority=False):
            return ["fails the core schema"]

        def schema_errors(r):
            return record_errors(r, "minimal", authority=False)
    else:
        errors = schema_errors(record)
        if errors:
            return ["fails the core schema (%s)" % "; ".join(errors)]
    reasons = []
    stamped, recomputed = with_recomputed_authority(record, lookup_parent, authority_module, _auth_memo)
    if schema_errors(stamped):
        reasons.append("fails the core schema with authority recomputed as %s" % recomputed)
    try:
        auth.check_stored(record.get("authority"), recomputed)
    except auth.AuthorityError as exc:
        if not only_spans_changed(record, lookup_parent, authority_module):
            reasons.append(str(exc))
    return reasons


def only_spans_changed(record, lookup_parent, authority_module) -> bool:
    """Whether the one reason this read cannot recompute the stored class is
    that registered spans the record itself holds changed since capture
    (choice 57). Such a record is returned at the class the read recomputes,
    labelled; it is never served above it. Any other reason withholds it."""
    verify = getattr(authority_module, "verify", None)
    relax = getattr(verify, "span_changed_only", None)
    if not authority_module or relax is None or not isinstance(record, dict):
        return False
    relaxed = auth.Context(True, relax(record.get("id")))
    try:
        auth.check_stored(record.get("authority"), auth.recompute(record, lookup_parent, relaxed))
    except auth.AuthorityError:
        return False
    # Served at the class this read recomputes, the record must still be a
    # valid record at that class: a rule below principal_statement is not.
    stamped, _ = with_recomputed_authority(record, lookup_parent, authority_module)
    return not record_errors(stamped, "minimal", authority=True)


def eligibility_reasons(record, today: date, lookup_parent, authority_module: bool, _seen=None,
                        _memo=None, _auth_memo=None) -> list:
    """Reasons this record may not be returned by a default read.

    _memo, when given, holds each parent's result by id for one read call,
    so a parent shared by many descendants is checked once."""
    seen = set() if _seen is None else _seen
    if not isinstance(record, dict):
        return ["fails the core schema"]
    reasons = core_reasons(record, lookup_parent, authority_module, _auth_memo)
    if "fails the core schema" in reasons:
        return reasons
    rid = record.get("id")
    if rid in seen:
        return ["derived_from cycle"]
    seen = seen | {rid}
    try:
        reasons += _dated_reasons(record, today)
    except _BadDate as exc:
        reasons.append("names a date that does not exist: %s" % exc)
    if record.get("sensitive"):
        reasons.append("sensitive record, content not available here")
    for pid in record.get("derived_from") or []:
        parent = lookup_parent(pid)
        if parent is None:
            reasons.append("parent %s not found" % pid)
            continue
        if _memo is not None and isinstance(pid, str) and pid in _memo:
            bad = _memo[pid]
        else:
            bad = bool(eligibility_reasons(parent, today, lookup_parent, authority_module, seen, _memo, _auth_memo))
            if _memo is not None and isinstance(pid, str):
                _memo[pid] = bad
        if bad:
            reasons.append("parent %s is not eligible" % pid)
    return reasons


def _dated_reasons(record: dict, today: date) -> list:
    reasons = []
    if record.get("status") != "active":
        reasons.append("status is %s" % record.get("status"))
    start = _d(record.get("valid_from"), "valid_from")
    if start is not None and today < start:
        reasons.append("not valid until %s" % start.isoformat())
    end = _d(record.get("valid_to"), "valid_to")
    if end is not None and today > end:
        reasons.append("validity ended %s" % end.isoformat())
    deadlines = []
    for i, cond in enumerate(record.get("invalidated_if") or []):
        if cond.get("kind") == "date_reached":
            deadlines.append(("date_reached", _d(cond.get("date"), "invalidated_if/%d/date" % i)))
    nr = _d((record.get("review") or {}).get("next_review"), "review/next_review")
    if nr is not None:
        deadlines.append(("next_review", nr))
    if not deadlines:
        reasons.append("has no review date and no date_reached condition")
    for kind, when in deadlines:
        if when is not None and today >= when:
            reasons.append("%s %s has arrived" % (kind, when.isoformat()))
    return reasons
