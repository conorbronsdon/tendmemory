"""`tendmem sample` (DESIGN section 7, poisoning resistance).

Shows a person a random sample of the records a default read would return,
weighted toward low-class and recent ones, where planted content is most
likely to sit. The draw goes through the one eligibility check
(`Store.iter_eligible`), so it never shows a record no read would serve, and
each entry carries the effective class a read serves, not the stored one.

The sample is weighted without replacement (each record gets the key
u ** (1 / weight) for a uniform u, and the largest keys win), so a record
appears at most once. `seed` makes a draw repeatable. Nothing is written.
"""
from __future__ import annotations

import random
from datetime import datetime, timezone

from .store import Store

# Lower classes weigh more: they are where planted content enters.
CLASS_WEIGHT = {"untrusted": 8, "agent_report": 4, "principal_statement": 2, "system_of_record": 1}
# A record recorded within this many days counts as recent.
RECENT_DAYS = 30
RECENT_FACTOR = 2


def weight(authority, age_days) -> float:
    w = CLASS_WEIGHT.get(authority, CLASS_WEIGHT["untrusted"])
    if age_days is None or age_days <= RECENT_DAYS:
        w *= RECENT_FACTOR
    return float(w)


def _age_days(record, now) -> int | None:
    text = record.get("recorded_at")
    try:
        when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0, (now - when).days)


def _unique(store: Store) -> list:
    """Eligible records by id, one entry per id: a file left under the same
    name in two directories is drawn once."""
    seen = {}
    for rid, found in store.iter_eligible():
        seen.setdefault(rid, found)
    return sorted(seen.items(), key=lambda item: item[0])


def sample(store: Store, n: int, seed=None) -> list:
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise ValueError("sample size must be a whole number of at least 1")
    rng = random.Random(seed)
    now = store.clock()
    keyed = []
    for rid, found in _unique(store):
        record = found.record
        age = _age_days(record, now)
        w = weight(found.authority, age)
        keyed.append((rng.random() ** (1.0 / w), rid, found, age))
    keyed.sort(key=lambda k: (-k[0], k[1]))
    out = []
    for _, rid, found, age in keyed[:n]:
        record = found.record
        out.append({
            "id": rid,
            "class": found.authority,
            "recorded_at": str(record.get("recorded_at") or "")[:10],
            "age_days": age,
            "mode": record.get("mode"),
            "subject": record.get("subject"),
            "claim": record.get("claim"),
            "labels": list(found.labels),
        })
    return out


def total(store: Store) -> int:
    return len(_unique(store))
