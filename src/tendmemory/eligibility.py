"""The one eligibility check for default reads (DESIGN section 5, Recall).

Every default read path calls eligibility_reasons(), through Store.eligible():
`get`, `recall`, and pointer resolution. An empty list means the record may
be returned.

Store also checks every parent file and, when access-inheritance is on,
the reader declarations. File stores have no caller identity. A record
derived from a superseded or retracted parent is excluded even when the
parent has an eligible successor.
"""
from __future__ import annotations

import copy
from datetime import date

from . import ancestry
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
    stamped, recomputed, _ = _restamp(record, lookup_parent, authority_module, _auth_memo)
    return stamped, recomputed


def _restamp(record, lookup_parent, authority_module, memo):
    """Track edits at the point of assignment, including missing classes."""
    stamped = copy.deepcopy(record)
    changed = False
    classes = auth.source_classes(record, authority_module)
    if isinstance(stamped.get("sources"), list):
        for source, cls in zip(stamped["sources"], classes):
            if isinstance(source, dict):
                if type(source.get("authority")) is not str or source["authority"] != cls:
                    changed = True
                source["authority"] = cls
    recomputed = auth.recompute(record, lookup_parent, authority_module, memo=memo)
    if type(stamped.get("authority")) is not str or stamped["authority"] != recomputed:
        changed = True
    stamped["authority"] = recomputed
    return stamped, recomputed, changed


def core_reasons(record, lookup_parent, authority_module: bool, _auth_memo=None, schema_errors=None,
                 _stamp=None, _valid=False) -> list:
    """Check 6: the file passes the core schema with authority recomputed,
    and its stored authority is not above the recomputed value.

    ``schema_errors(record)`` is the core-schema check; by default the
    shipped schema's. A writer passes the check at its store's declared
    spec version, whose messages name a field a later version added.

    _stamp, when given a list, receives with_recomputed_authority's answer,
    so a read that goes on to serve the record need not work it out again.
    _valid says that schema.surely_valid passed the record for some profile,
    which covers the first of the shipped schema's checks here."""
    if not isinstance(record, dict):
        return ["fails the core schema"]
    if schema_errors is None:
        if not _valid and record_errors(record, "minimal", authority=False):
            return ["fails the core schema"]

        def schema_errors(r):
            return record_errors(r, "minimal", authority=False)
    else:
        errors = schema_errors(record)
        if errors:
            return ["fails the core schema (%s)" % "; ".join(errors)]
    reasons = []
    stamped, recomputed, changed = _restamp(record, lookup_parent, authority_module, _auth_memo)
    if _stamp is not None:
        _stamp.append((stamped, recomputed))
    # An unchanged copy already passed this schema above. Recompute and
    # check the authority on every read, including when its class is stable.
    if changed and schema_errors(stamped):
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
                        _memo=None, _auth_memo=None, _stamp=None, _valid=False) -> list:
    """Reasons this record may not be returned by a default read.

    _memo, when given, holds each parent's result by id for one read call,
    so a parent shared by many descendants is checked once. _stamp and _valid
    are core_reasons's, for this record."""
    if not isinstance(record, dict) or not isinstance(record.get("id"), str):
        return ["fails the core schema"]
    if _seen and record["id"] in _seen:
        return ["derived_from cycle"]
    classes = {} if _auth_memo is None else _auth_memo

    def visit(rid, root):
        row = record if root else lookup_parent(rid)
        if not isinstance(row, dict) or row.get("id") != rid:
            return None  # Distinguish a missing parent from an ineligible one.
        reasons = core_reasons(row, lookup_parent, authority_module, classes, _stamp=_stamp if root else None,
                               _valid=_valid and root)
        if "fails the core schema" not in reasons:
            try:
                reasons += _dated_reasons(row, today)
            except _BadDate as exc:
                reasons.append("names a date that does not exist: %s" % exc)
            if row.get("sensitive"):
                reasons.append("sensitive record, content not available here")
            for pid in row.get("derived_from") or []:
                bad = yield pid
                if bad is None:
                    reasons.append("parent %s not found" % pid)
                elif bad:
                    reasons.append("parent %s is not eligible" % pid)
        return reasons if root else bool(reasons)

    return ancestry.fold(record["id"], visit, memo=_memo, cycle=True, seen=_seen or ())


def deadline(record, today):
    """The first date boundary that will exclude this eligible record.

    As in eligibility._dated_reasons, valid_to is inclusive. A review or
    date_reached condition excludes the record on the day itself. Use the
    store clock, so a browser in another time zone sees the same countdown.
    """
    boundaries = []

    def add(kind, value):
        if value:
            days = (date.fromisoformat(value) - today).days
            if kind == "valid_to":
                days += 1
            boundaries.append({"kind": kind, "date": value, "days_left": days})

    add("valid_to", record.get("valid_to"))
    for condition in record.get("invalidated_if", []):
        if condition["kind"] == "date_reached":
            add("date_reached", condition["date"])
    add("review", (record.get("review") or {}).get("next_review"))
    return min(boundaries, key=lambda b: b["days_left"], default=None)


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
