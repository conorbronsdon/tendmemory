"""Assumptions on records and read-only retraction forecasts (MODULES §17).

This graph has no eligibility or ranking authority. Build it for one read
from record files only, never from hydrated records. A changed assumption
can label its owner. That label is not itself a change to propagate.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass

from . import checks
from .recordfile import parsed_file_errors, split_record_file
from .store import RECORD_DIRS, StoreError, refuses_unfinished_restore, unsafe_id, valid_id

LABEL = "depends on a changed record"
UNCHECKED = "depends on a record not checked"
NOTICE = "Forecast from readable record metadata only. This is not evidence. No changes made."
# A record id is store-wide. Subject and locator names are local to a scope.
_Key = tuple[str, str, tuple]


def _key(kind, value, scope) -> _Key:
    return kind, value, () if kind == "record" else scope


def affected_by_reads(store, eligible, changes) -> set[str]:
    """Match fresh in-call changes against direct assumptions, in either query order."""
    keys = set()
    for record, outcomes in changes:
        if record.get("sensitive"):
            continue
        scope = store.scope_key(record)
        keys.add(_key("record", record["id"], scope))
        if record.get("subject"):
            keys.add(_key("subject", record["subject"], scope))
        keys.update(_key("ref", s.ref, scope) for s in outcomes if s.outcome == checks.CHANGED)
    return {rid for rid, found in eligible
            if any(_key(kind, value, store.scope_key(found.record)) in keys
                   for edge in found.record.get("depends_on") or [] for kind, value in edge.items())}


def assumptions(store, eligible) -> dict:
    """What a fresh recall has to check for each record with assumptions: the
    eligible records they name, as {id: {(assumed id, ref or None)}}. The ref
    is set when only that source matters. Sensitive records are left out, as
    in affected_by_reads."""
    edges = {rid: {_key(kind, value, store.scope_key(found.record))
                   for edge in found.record.get("depends_on") or [] for kind, value in edge.items()}
             for rid, found in eligible if found.record.get("depends_on")}
    named = {key: set() for keys in edges.values() for key in keys}
    for rid, found in eligible if named else ():
        record = found.record
        if record.get("sensitive"):
            continue
        scope = store.scope_key(record)
        names = [("record", rid), ("subject", record.get("subject"))]
        names += [("ref", s.get("ref")) for s in record.get("sources") or [] if isinstance(s, dict)]
        for kind, value in names:
            key = _key(kind, value, scope) if value else None
            if key in named:
                named[key].add((rid, value if kind == "ref" else None))
    return {rid: set().union(*(named[key] for key in keys)) for rid, keys in edges.items()}


@dataclass(frozen=True)
class _Node:
    path: str
    status: str
    recorded_at: str
    retracted_at: str
    successor: str | None
    keys: tuple[_Key, ...]
    parents: tuple[str, ...]
    assumptions: tuple[_Key, ...]
    changed_keys: tuple[_Key, ...]


def _node(store, path, record, cache, root):
    rid = record["id"]
    scope = store.scope_key(record)
    keys = [_key("record", rid, scope)]
    changed = ()
    if not record.get("sensitive"):
        if record.get("subject"):
            keys.append(_key("subject", record["subject"], scope))
        for source in record.get("sources", []):
            if source.get("ref"):
                keys.append(_key("ref", source["ref"], scope))
        if cache and record["status"] == "active":
            key = checks.source_key(record, root)
            last = cache.last(rid, key) if key["sources"] else None
            if last and last["outcome"] == checks.CHANGED:
                # The completed outcome is per record. A session quote or
                # other unchecked locator cannot be the changed span.
                checked = {s[0] for s in key["sources"]}
                changed = tuple(k for k in keys if k[0] != "ref" or k[1] in checked)
    assumptions = tuple(_key(kind, value, scope) for edge in record.get("depends_on", [])
                        for kind, value in edge.items())
    return _Node(path, record["status"], record.get("recorded_at", ""),
                 record.get("retraction", {}).get("at", ""), record.get("superseded_by"),
                 tuple(keys), tuple(record.get("derived_from", [])), assumptions, changed)


def _usable(rid):
    return valid_id(rid) and rid.isprintable() and not unsafe_id(rid)


def _scan(store, *, hints=False) -> dict[str, _Node]:
    cache = checks.completed_cache(store) if hints else None
    root = store.source_root(remote_sources=False) if cache else None
    nodes, seen = {}, set()
    dirs = [d for d in RECORD_DIRS if not store._crosses_a_link(store.root / d / ".gitkeep")]
    for directory, path in store.iter_record_files(dirs):
        rid = path.stem
        if not _usable(rid):
            continue
        if rid in seen:
            nodes.pop(rid, None)  # Never choose between conflicting copies.
            continue
        seen.add(rid)
        try:
            record, body = split_record_file(store._read_record_text(path))
            if (record.get("id") != rid or parsed_file_errors(record, body)
                    or store._declared_core_errors(record)):
                continue
            nodes[rid] = _node(store, f"{directory}/{path.name}", record, cache, root)
        except (OSError, ValueError, RecursionError, TypeError):
            # A broken file is lint's concern. It cannot create a label.
            continue
    return nodes


def _descendants(nodes, seeds):
    """Propagate loss of a derivation parent, never an assumption warning."""
    children = defaultdict(set)
    for rid, node in nodes.items():
        if node.status == "active":
            for parent in node.parents:
                children[parent].add(rid)
    reached = set(seeds)
    queue = deque(reached)
    while queue:
        for rid in children[queue.popleft()]:
            if rid not in reached:
                reached.add(rid)
                queue.append(rid)
    return reached - seeds


def _affected(nodes, targets):
    """One pass over names, then one over edges, even for a shared locator."""
    stale = _descendants(nodes, targets) if targets else set()
    current, changed, latest = set(), set(), {}
    for rid, node in nodes.items():
        if node.status == "active":
            current.update(node.keys)
            changed.update(node.changed_keys)
        if rid in stale or (rid in targets and node.status == "active"):
            changed.update(node.keys)
        elif rid in targets:
            # A precise id stays retired. A subject or locator can have a
            # new holder. Ignore retirements preceding the dependent when
            # that name is still held. UTC timestamps are fixed-width.
            changed.add(node.keys[0])
            successor = nodes.get(node.successor)
            at = node.retracted_at or (successor.recorded_at if successor else "")
            if at:
                for key in node.keys[1:]:
                    latest[key] = max(latest.get(key, ""), at)
            else:
                changed.update(node.keys[1:])  # Unknown retirement time advises review.
    flagged = set()
    for rid, node in nodes.items():
        if node.status != "active" or rid in targets or rid in stale:
            continue
        for key in node.assumptions:
            if key in changed or (key in latest and (key not in current or latest[key] >= node.recorded_at)):
                flagged.add(rid)
                break
    return stale, flagged


@refuses_unfinished_restore
def changed_ids(store) -> set[str]:
    """Active dependents needing review. No new source reads or queue writes."""
    if not store.config["modules"].get("dependencies"):
        return set()
    nodes = _scan(store, hints=True)
    retired = {rid for rid, node in nodes.items() if node.status in ("superseded", "retracted")}
    _, flagged = _affected(nodes, retired)
    return flagged


def lint(store, report):
    """Report dangling assumptions without printing subject or locator text."""
    if not store.config["modules"].get("dependencies"):
        return
    nodes = _scan(store)
    known = {key for node in nodes.values() for key in node.keys}
    for node in nodes.values():
        if node.status != "active":
            continue
        for index, key in enumerate(node.assumptions):
            if key not in known:
                report.warnings.append(
                    f"{node.path}: depends_on[{index}] ({key[0]}) has no matching record")


@refuses_unfinished_restore
def whatif(store, rid: str) -> dict:
    """Forecast the effect of retiring an exact id, including a historical id."""
    if not store.config["modules"].get("dependencies"):
        raise StoreError("dependencies is off. Enable it with tendmem config set modules.dependencies on")
    if not _usable(rid):
        raise StoreError("whatif needs a valid record id")
    nodes = _scan(store)
    if rid not in nodes:
        raise StoreError("no readable record with that id. Run tendmem lint to check the store")
    stale, flagged = _affected(nodes, {rid})
    return {"id": rid, "stale": sorted(stale), "flagged": sorted(flagged),
            "evidence": False, "notice": NOTICE}


def _command(args):
    from .cli import _json_out, _store

    result = whatif(_store(args), args.id)
    if args.json:
        _json_out(result)
    else:
        print(result["notice"])
        print("Retraction of " + result["id"])
        print("Would become stale (derived)")
        print("\n".join("  " + rid for rid in result["stale"]) or "  none")
        print("Would be flagged for review (eligibility unchanged)")
        print("\n".join("  " + rid for rid in result["flagged"]) or "  none")
    return 0


def add_parser(sub):
    parser = sub.add_parser("whatif", help="forecast which records a retraction would affect")
    parser.add_argument("id", help="record id to consider retracting")
    parser.add_argument("--json", action="store_true")
    parser.set_defaults(func=_command)
