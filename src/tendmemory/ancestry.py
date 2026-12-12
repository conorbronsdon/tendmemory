"""Walk a derived_from graph without using the Python call stack."""
from __future__ import annotations


def fold(root, visit, *, memo, cycle, seen=()):
    """Evaluate a record and its ancestors depth first.

    visit(key, is_root) yields the next parent key it needs and receives
    that parent's result. It returns the completed result for its key.
    Each check supplies its own fail-closed result for edges back into the
    current path. Only completed ancestors enter the per-read memo. The
    root can be a draft or another file with the same id, so it must be
    evaluated separately and its result never replaces a parent's.
    """
    done = {} if memo is None else memo
    active = set(seen)
    if root in active:
        return cycle
    active.add(root)
    stack = [(root, visit(root, True))]
    result = None
    while stack:
        key, frame = stack[-1]
        try:
            parent = frame.send(result)
        except StopIteration as finished:
            result = finished.value
            stack.pop()
            if not stack:
                return result
            active.remove(key)
            done[key] = result
            continue
        if parent in active:
            result = cycle
        elif parent in done:
            result = done[parent]
        else:
            active.add(parent)
            stack.append((parent, visit(parent, False)))
            result = None
