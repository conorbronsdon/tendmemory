"""Read-only review cadence advice from current local selections."""
from __future__ import annotations

from collections import Counter

from . import checks, config
from .curate import priority
from .lineage import _PassRoot
from .reader import Read
from .store import ACTIVE_DIRS, Store, StoreError, refuses_unfinished_restore


class _Inspection(Store):
    def _queue_below_profile(self, rid):
        pass  # Eligibility must leave the derived queues alone.


class _Snapshot(_PassRoot):
    limited = False

    def read(self, ref, subject=None):
        problem = self.root_reader.link_problem(ref)
        if problem:
            return Read(None, problem)
        result = super().read(ref, subject)
        if (ref, subject) not in self.reads:
            self.limited = True
        return result


def _advice(days, volatility, consequence, checked, changed):
    current = days[volatility][consequence]
    faster = {"static": "slow", "slow": "fast"}.get(volatility)
    candidate = days[faster][consequence] if faster else current
    return {"volatility": volatility, "consequence": consequence,
            "checked": checked, "changed": changed, "current_days": current,
            "suggested_days": candidate if changed and candidate < current else None,
            "consider_pointer": bool(changed and volatility in ("slow", "fast")
                                     and consequence in ("medium", "high"))}


@refuses_unfinished_restore
def suggest(store):
    """Report evidence by policy cell. Never renew, change config or publish a check."""
    view = _Inspection(store.root, clock=store.clock, runtime=store.runtime)
    if view.config_warning:
        raise StoreError("check the store configuration with tendmem doctor first")
    if not view.config["modules"].get("cost-ledger"):
        raise StoreError("interval suggestions require the cost-ledger module")
    budget = config.curation(view.config)
    limit = min(budget["records"], config.DEFAULT_CURATION["records"])
    reads = min(budget["source_reads"], config.DEFAULT_CURATION["source_reads"])
    # Share the offline cap with the authority verifier, including parent reads.
    root = _Snapshot(view.source_root(remote_sources=False), reads)
    view._shared_root = root
    rows = view.judge_record_files(include_sensitive=False)
    counts = Counter(rid for rid, _ in rows)
    partial = any(found.unreadable or counts[rid] != 1 for rid, found in rows)
    scope = view.config["scope"]
    candidates = []
    for rid, found in rows:
        if not found.eligible or counts[rid] != 1 or found.authority == "untrusted":
            continue
        record = found.record
        if (record.get("mode") != "value" or record.get("sensitive") or record.get("derived_from")
                or "below profile" in found.labels or record.get("scope", scope) != scope
                or (record.get("access") or {}).get("readers") == []
                or view._record_path(rid)[0] not in ACTIVE_DIRS):
            continue
        candidates.append(record)

    today = view.today()
    candidates.sort(key=lambda record: priority(record, False, today))
    checked, changed = Counter(), Counter()
    unknown = 0
    remaining = checks.Budget(reads)
    for record in candidates[:limit]:
        sources = checks.checkable_sources(record, remote=False)
        if not sources or len(sources) != len(record["sources"]):
            unknown += 1
            continue
        if not remaining.take(len(sources)):
            partial = True
            continue
        outcomes = [checks.compare(s, root.read(s["ref"], record.get("subject"))).outcome
                    for _, s in sources]
        if any(state not in (checks.VERIFIED, checks.CHANGED) for state in outcomes):
            unknown += 1
            continue
        review = record.get("review") or {}
        key = review.get("volatility", "slow"), review.get("consequence", "low")
        checked[key] += 1
        if checks.CHANGED in outcomes:
            changed[key] += 1
    groups = [_advice(view.config["review_days"], v, c, checked[v, c], changed[v, c])
              for v in config.VOLATILITY for c in config.CONSEQUENCE if checked[v, c]]
    return {"partial": partial or root.limited or len(candidates) > limit, "source_reads": len(root.reads),
            "checked": sum(checked.values()), "unknown": unknown, "changed": sum(changed.values()),
            "groups": groups}


def render(report):
    lines = ["Local review advice (nothing written)",
             "{checked} checked, {changed} changed, {unknown} unknown, {source_reads} source reads".format(**report)]
    if report["partial"]:
        lines.append("Partial scan. Check the store and its curation limits before drawing conclusions.")
    for group in report["groups"]:
        line = "{volatility}, {consequence} consequence: {changed}/{checked} changed.".format(**group)
        if group["suggested_days"] is not None:
            line += " Consider {suggested_days} days instead of {current_days}.".format(**group)
        if group["consider_pointer"]:
            line += " Consider reading the source through a pointer."
        lines.append(line)
    return "\n".join(lines)
