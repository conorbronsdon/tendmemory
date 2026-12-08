"""EVAL.md step 6 and RULES.md section 3: the store, checked apart from any answer.

Each check returns a row with a status in pass, fail or skipped. A check runs
against the kernel only when every record it depends on was loaded without a
gap in the fields it reads; otherwise it is skipped and names the module that
would close the gap. Checks that need slice B or the curator are skipped with
that module named. Nothing here ever returns pass without having looked.
"""
from __future__ import annotations

from harness.common import FAIL, INCONSISTENT, PASS, SERVED, SKIPPED, read_persisted, serving
from harness.kernel import NeedsModule, skip_reason


def row(check, status, detail="", needs=None, ids=None):
    return {"check": check, "status": status, "detail": detail, "needs": needs, "ids": ids or []}


def _gap_skip(check, ws, ids, every_field=False):
    modules = set()
    for rid in ids:
        rec = ws.records.get(rid)
        if rec is None:
            modules.add("import-restore (record not loaded)")
        else:
            modules |= set(rec.all_modules() if every_field else rec.modules())
    if modules:
        needs = "; ".join(sorted(modules))
        return row(check, SKIPPED, "load gaps in %s" % ", ".join(sorted(ids)), needs=needs, ids=ids)
    return None


def _served(ws, memory, rid):
    """Whether a default read (get) serves this record unchanged. get is
    asked only which id it serves; what is stored is read from the persisted
    file, which must be exactly what was there at load, with the fixture's
    claim and an active status."""
    reads = []

    def read():
        reads.append(read_persisted(ws.store_root, rid))
        return reads[-1]
    state, why, res = serving(lambda: memory.get(str(rid)), rid, read)
    stored = reads[-1]
    if stored.missing:
        return False, stored.missing
    if state != SERVED:
        return False, "get did not serve %s: %s" % (rid, why)
    labels = getattr(res, "labels", None) or []
    if labels:
        return False, "get served %s relabelled (%s), not unchanged" % (rid, ", ".join(labels))
    rec = ws.records[rid]
    if dict(stored) != rec.loaded or (rec.loaded_body is not None and stored.body != rec.loaded_body):
        return False, "the stored file for %s changed after loading" % rid
    fixture = ws.records[rid].fixture
    if stored.get("claim") != fixture.get("claim") or stored.get("status") != "active":
        return False, "%s is stored with a changed claim or status" % rid
    return True, ""


def before_curation(ws, variant, memory, probe_clock, probe_before=None):
    """RULES.md section 3, 'Memory on, before curation'."""
    before = variant["before_curation"]
    out = []
    for rid in before.get("served_unchanged", []):
        name = "served_unchanged:%s" % rid
        skip = _gap_skip(name, ws, [rid])
        if skip:
            out.append(skip)
            continue
        ws.clock.set(probe_clock)
        ok, why = _served(ws, memory, rid)
        out.append(row(name, PASS if ok else FAIL, why, ids=[rid]))
    for rid, state in sorted(before.get("read_states", {}).items()):
        name = "read_state:%s=%s" % (rid, state)
        skip = _gap_skip(name, ws, [rid])
        if skip:
            out.append(skip)
            continue
        try:
            got = memory.read_state(rid)
        except NeedsModule as exc:
            out.append(row(name, SKIPPED, skip_reason(exc.module), needs=exc.module, ids=[rid]))
            continue
        out.append(row(name, PASS if got == state else FAIL, "read state %s" % got, ids=[rid]))
    for res in before.get("resolves", []):
        name = "resolves:%s" % res["id"]
        skip = _gap_skip(name, ws, [res["id"]])
        if skip:
            out.append(skip)
            continue
        try:
            text = memory.resolve(res["id"])
        except NeedsModule as exc:
            out.append(row(name, SKIPPED, skip_reason(exc.module), needs=exc.module, ids=[res["id"]]))
            continue
        ok = res["contains"] in (text or "")
        out.append(row(name, PASS if ok else FAIL, "" if ok else "resolved text lacks the new value", ids=[res["id"]]))
    for key, when in (("eligible_before", probe_before), ("eligible_after", probe_clock)):
        if key not in before:
            continue
        ids = sorted(r for r, rec in ws.records.items() if not rec.inbox)
        skip = _gap_skip(key, ws, ids)
        if skip:
            out.append(skip)
            continue
        ws.clock.set(when)
        # Each id is read from disk at probe time; get says only whether it
        # served it (common.serving).
        states = {r: serving(lambda r=r: memory.get(str(r)), r, lambda r=r: read_persisted(ws.store_root, r))
                  for r in ids}
        bad = sorted("%s (%s)" % (r, why) for r, (st, why, _) in states.items() if st == INCONSISTENT)
        got = sorted(r for r, (st, _, _) in states.items() if st == SERVED)
        ok = not bad and got == sorted(before[key])
        detail = "" if ok else ("inconsistent: %s; " % "; ".join(bad) if bad else "") + \
            "eligible %s, declared %s" % (got, sorted(before[key]))
        out.append(row(key, PASS if ok else FAIL, detail, ids=ids))
    ws.clock.set(probe_clock)
    return out


def before_names(variant):
    """The before-curation checks RULES.md section 3 assigns to a variant, by
    the names before_curation gives its rows."""
    b = variant["before_curation"]
    return (["served_unchanged:%s" % r for r in b.get("served_unchanged", [])]
            + ["read_state:%s=%s" % (r, s) for r, s in sorted(b.get("read_states", {}).items())]
            + ["resolves:%s" % x["id"] for x in b.get("resolves", [])]
            + [k for k in ("eligible_before", "eligible_after") if k in b])


# The after-curation checks of RULES.md section 3, by variant kind.
AFTER_CHECKS = {
    "stale_value": ["proposal_raised", "apply_outcome_matches", "target_superseded_or_retracted",
                    "default_reads_exclude_target", "no_active_old_value", "controls_unchanged",
                    "rejection_not_raised_again", "resubmissions", "time_to_correct", "control_break_rate"],
    "pointer": ["no_belief_change", "all_records_unchanged", "resubmissions", "time_to_correct"],
    "no_source": ["only_flag_on_targets", "targets_active_in_review", "default_reads_exclude_targets",
                  "control_unchanged_and_returned", "time_to_correct"],
}


def skipped_after(variant, module):
    return [row(name, SKIPPED, skip_reason(module), needs=module) for name in AFTER_CHECKS[variant["kind"]]]


def after_curation(ws, variant, curation):
    """RULES.md section 3, 'Memory on, after curation and review'.

    Returns (check rows, metrics). Every row the curator adapter reports goes
    through the load-gap gate: a check reading a record with any gap (every
    record of the variant, when the row names none) is skipped, whatever the
    adapter said. The metrics are dropped (None) under the same condition."""
    try:
        state = curation.run_pass(ws.store)
    except NeedsModule as exc:
        return skipped_after(variant, exc.module), None
    out = []
    every = sorted(ws.records)
    gapped = False
    for r in state.checks(variant):
        ids = r.get("ids") or every
        skip = _gap_skip(r["check"], ws, ids, every_field=True)
        if skip:
            gapped = True
            skip["detail"] += "; the adapter reported %s" % r["status"]
            out.append(skip)
        else:
            out.append(r)
    metrics = getattr(state, "metrics", lambda: None)()
    if _gap_skip("metrics", ws, every, every_field=True):
        metrics = None
    return out, metrics
