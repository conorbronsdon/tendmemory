"""Declared audiences for the file backend (MODULES §10).

None is the store-wide audience, the identity for intersection. An empty
set is a real declaration that excludes everyone from default reads. A
file store cannot authenticate a reader or enforce membership in a set.
"""
from __future__ import annotations

from dataclasses import dataclass

from .recordfile import split_record_file

MODULE = "access-inheritance"
EMPTY = "access.readers is empty. No default reader may use this record"
_LEVEL = {"private": 0, "project": 1, "shared": 2}
_Audience = frozenset[str] | None


class AccessError(ValueError):
    """An invalid or unverifiable declaration. Never echo reader names."""


class _Opaque(AccessError):
    """An unopened sidecar is not a declaration of store-wide access."""


@dataclass(frozen=True)
class _Bound:
    readers: _Audience
    scope: tuple[int, str]
    sensitive: bool


def _scope(value):
    if isinstance(value, dict) and set(value) == {"level", "name"}:
        level, name = value.get("level"), value.get("name")
        if isinstance(level, str) and level in _LEVEL and isinstance(name, str) and 1 <= len(name) <= 80:
            return _LEVEL[level], name
    raise AccessError("invalid scope for reader inheritance")


def _within(child, parent):
    # A different name at the same level does not establish containment.
    return child == parent or child[0] < parent[0]


def valid_readers(readers):
    """An explicit audience has the same shape on captures and stored files."""
    return (isinstance(readers, list)
            and all(isinstance(name, str) and name for name in readers)
            and len(set(readers)) == len(readers))


def _declared(record):
    if "access" not in record:
        return None
    block = record["access"]
    readers = block.get("readers") if isinstance(block, dict) else None
    if not valid_readers(readers) or set(block) != {"readers"}:
        raise AccessError("invalid access.readers declaration")
    return frozenset(readers)


def _parents(record):
    from .store import unsafe_id, valid_id

    parents = record.get("derived_from", [])
    if (not isinstance(parents, list)
            or not all(valid_id(pid) and pid.isprintable() and not unsafe_id(pid) for pid in parents)
            or len(set(parents)) != len(parents)):
        raise AccessError("invalid derived_from parent list")
    return parents


def _bound(record, parents, scope, *, derive):
    own = _scope(record.get("scope", scope))
    destination = _scope(scope)
    sensitive = bool(record.get("sensitive"))
    declared = _declared(record)
    allowed = None
    for parent in parents:
        if parent.sensitive and not sensitive:
            raise AccessError("a sensitive parent requires a sensitive descendant")
        if not _within(own, parent.scope) or not _within(destination, parent.scope):
            raise AccessError("derived_from crosses into a wider or unrelated scope")
        if parent.readers is not None:
            allowed = parent.readers if allowed is None else allowed & parent.readers
    # A sensitive stub does not reveal its encrypted reader declaration.
    # Only the caller that already hydrated the record can supply it here.
    if sensitive and "claim" not in record and declared != frozenset():
        raise _Opaque("reader declaration unavailable on a sensitive stub")
    if parents and declared is None:
        if not derive:
            raise AccessError("a derived record needs explicit access.readers")
        if allowed is None:
            raise AccessError("all parents use the store audience. Specify readers for the derived record")
        declared = allowed
    if allowed is not None and not declared.issubset(allowed):
        raise AccessError("access.readers would widen the parent audience")
    return _Bound(declared, own, sensitive)


def _resolve(record, lookup, scope, *, derive=False, memo=None) -> _Audience:
    """Validate ancestors before children. Cache only complete parent results
    within this read. A pending node cannot be reused to satisfy a cycle."""
    if not isinstance(record, dict):
        raise AccessError("cannot read the record's access declaration")
    done = memo if memo is not None else {}
    rid = record.get("id")
    if rid is not None and not isinstance(rid, str):
        raise AccessError("invalid record id for reader inheritance")
    active = {rid}
    parents = _parents(record)
    stack = [(record, parents, iter(parents))]
    while stack:
        current, parents, pending = stack[-1]
        pid = next(pending, None)
        if pid is None:
            bound = _bound(current, [done[p] for p in parents], scope, derive=derive and current is record)
            if current is record:
                return bound.readers
            stack.pop()
            active.remove(current["id"])
            done[current["id"]] = bound
            continue
        if pid in active:
            raise AccessError("derived_from cycle in reader inheritance")
        if pid in done:
            continue
        try:
            parent = lookup(pid)
        except (LookupError, OSError):
            raise AccessError("derived_from parent unavailable") from None
        if not isinstance(parent, dict) or parent.get("id") != pid:
            raise AccessError("derived_from parent missing or mismatched")
        if parent.get("sensitive") and not current.get("sensitive"):
            # Report the violation even for an unopened, opaque parent.
            raise AccessError("a sensitive parent requires a sensitive descendant")
        active.add(pid)
        ancestors = _parents(parent)
        stack.append((parent, ancestors, iter(ancestors)))


def effective(record, lookup, scope, *, memo=None) -> _Audience:
    """Validate a stored record. Return a finite audience or None for store-wide.

    lookup(id) reads an exact parent, never a redirected successor. The memo,
    if shared, belongs to one immutable read snapshot and one store scope.
    """
    return _resolve(record, lookup, scope, memo=memo)


def inherit(store, record):
    """Return a new capture with a canonical explicit audience for derivations.

    The caller separately verifies parent eligibility, source policy and
    sensitivity. This function never edits its input or writes to the store.
    """
    result = dict(record)
    if not store.config["modules"].get(MODULE):
        return result
    readers = _resolve(record, store._parent, store.config["scope"], derive=True)
    if record.get("derived_from"):
        result["access"] = {"readers": sorted(readers)}
    return result


def read_problem(store, record, *, lookup=None, memo=None):
    """The declaration or lineage reason to withhold a default read, if any."""
    if not store.config["modules"].get(MODULE):
        return None
    try:
        readers = effective(record, store._parent if lookup is None else lookup,
                            store.config["scope"], memo=memo)
    except AccessError as exc:
        return str(exc)
    if readers == frozenset():
        return EMPTY
    return None


def lint(store, report):
    """Validate the metadata graph only. No source reads or sidecar loads."""
    if not store.config["modules"].get(MODULE):
        return
    report.info.append("File access is repository-wide. Reader declarations do not authenticate individual readers.")
    reads, memo = store._new_read_memo(), {}
    lookup = store._lookup(reads)
    for directory, path in store.iter_record_files():
        try:
            record, _ = split_record_file(store._read_record_text(path, reads))
        except (OSError, ValueError):
            continue  # The store's normal file lint reports malformed input.
        if record.get("id") != path.stem or record.get("status") == "erased":
            continue
        try:
            effective(record, lookup, store.config["scope"], memo=memo)
        except _Opaque as exc:
            if record.get("derived_from"):
                report.warnings.append(f"{directory}/{path.name}: {exc}")
        except AccessError as exc:
            report.errors.append(f"{directory}/{path.name}: {exc}")
