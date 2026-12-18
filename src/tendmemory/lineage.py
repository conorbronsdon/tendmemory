"""Bounded, offline comparisons of current derived claims and their parents."""
from __future__ import annotations

from collections import Counter

from . import checks
from .curate import _offline, _tokens, priority
from .proposals import material_of, needs_recheck
from .reader import Read
from .store import ACTIVE_DIRS


class _PassRoot:
    """Share one bounded source snapshot with the eligibility verifier."""

    def __init__(self, root, limit):
        self.root_reader = root
        self.limit = limit
        self.reads = {}

    def __getattr__(self, name):
        return getattr(self.root_reader, name)

    def read(self, ref, subject=None):
        key = ref, subject
        if key not in self.reads:
            if len(self.reads) >= self.limit:
                return Read(None, checks.BUDGET_SPENT)
            self.reads[key] = self.root_reader.read(ref, subject)
        return self.reads[key]


def _pool(store):
    # Use the same eligibility and parent tests as get without ever opening
    # a sidecar, redirecting an ID or exposing an ambiguous duplicate.
    rows = store.judge_record_files(include_sensitive=False)
    counts = Counter(rid for rid, _ in rows)
    pool = {}
    scope = store.config["scope"]
    for rid, found in rows:
        if counts[rid] != 1 or not found.eligible or found.labels:
            continue
        record = found.record
        if (record.get("sensitive") or record.get("mode") != "value"
                or record.get("access", {}).get("readers") == []
                or record.get("scope", scope) != scope
                or store._record_path(rid)[0] not in ACTIVE_DIRS):
            continue
        pool[rid] = found
    return pool


def _family(child, pool, cap):
    """All ancestors, so a selected parent is itself safe to compare.
    Missing or excluded nodes suppress the comparison, never a partial plan."""
    family, pending = {}, [child]
    while pending:
        rid = pending.pop()
        if rid in family:
            continue
        if rid not in pool:
            return None
        if len(family) >= cap:
            return []  # budget exhausted
        family[rid] = None
        pending.extend(reversed(pool[rid].record.get("derived_from", [])))
    return list(family)


def _entry(found):
    # Include no quotes, source references, reader names, freeform bodies
    # or other edges. The digest still binds the entire record file.
    rec = found.record
    fields = ("id", "subject", "mode", "claim", "stance", "valid_from", "valid_to", "derived_from")
    return {"id": rec["id"], "base_sha256": found.sha256, "material": material_of(rec),
            "record": {key: rec[key] for key in fields if key in rec}, "body": ""}


@_offline
def select_families(store, budget):
    # @_offline restores the previous shared root on every exit.
    root = _PassRoot(store.source_root(), budget["source_reads"])
    store._shared_root = root
    pool = _pool(store)
    snapshot = {rid: ("records", row.record, row.sha256) for rid, row in pool.items()}
    due = needs_recheck(store, "lineage", snapshot)
    children = [rid for rid, row in pool.items() if row.record.get("derived_from")]
    today = store.today()
    children.sort(key=lambda rid: priority(pool[rid].record, False, today))

    selected, verified, deferred = {}, {}, []
    used = 0

    def include(child, cap):
        nonlocal used
        group = _family(child, pool, cap)
        if group is None:
            return None
        fresh = [rid for rid in group if rid not in selected]
        if not group or len(selected) + len(fresh) > cap:
            return False
        if any(verified.get(rid) is False for rid in fresh):
            return None
        entries = [_entry(pool[rid]) for rid in fresh]
        size = sum(_tokens(entry) for entry in entries)
        if used + size > budget["tokens"]:
            return False
        # Compare any checkable sources before releasing the claims.
        # Do not publish spans or write the source-check cache from a plan.
        pending = {rid: checks.checkable_sources(pool[rid].record) for rid in fresh if rid not in verified}
        requests = {(s["ref"], pool[rid].record.get("subject"))
                    for rid, sources in pending.items() for _, s in sources}
        if len(root.reads.keys() | requests) > root.limit:
            return False
        for rid, sources in pending.items():
            verified[rid] = True
            for _, source in sources:
                read = root.read(source["ref"], pool[rid].record.get("subject"))
                if checks.compare(source, read).outcome != checks.VERIFIED:
                    verified[rid] = False
                    break
        if not all(verified[rid] for rid in fresh):
            return None
        used += size
        selected.update(zip(fresh, entries))
        return True

    # Rechecks can reserve at most half the record cap. Neither the forced
    # group nor its context can bypass the token or source caps.
    rechecks = []
    limit = max(1, budget["records"] // 2)
    for check in due:
        ids = check["records"]
        if len(ids) != 2 or ids[0] not in pool or ids[1] not in pool[ids[0]].record.get("derived_from", []):
            continue
        if include(ids[0], limit):
            rechecks.append(dict(check, forced=ids))
    for child in children:
        if child not in selected and include(child, budget["records"]) is False:
            deferred.append(child)
    return {"selected": list(selected.values()), "not_reached": deferred, "renewable": [],
            "reads": len(root.reads), "tokens": used, "budget": budget,
            "rechecks": rechecks, "rechecks_shown": rechecks}
