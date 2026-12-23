"""Per-call keyword postings and local ranking signals (MODULES §14).

The caller owns an eligible snapshot for one recall or batch. Keep only
positions and non-sensitive terms here. Never consult files, record bodies,
usage history, links or other records to score a match.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator, Sequence

from .recall import _Search, word_forms, words
from .store import Eligibility

_Row = tuple[str, Eligibility]
_DATE = re.compile(r"(?<!\w)[0-9]{4}-[0-9]{2}-[0-9]{2}(?!\w)")
_STAGE_CUES = {
    "planned": {"upcoming", "planned"},
    "done": {"past", "done", "completed"},
    "cancelled": {"cancelled", "canceled"},
    "considered": {"considered"},
}


def _fields(record):
    yield record.get("subject")
    yield record.get("claim")
    yield from record.get("entities") or ()


class _Signals:
    """Query-local signals. The regular lexical scorer decides inclusion."""

    def __init__(self, search: _Search):
        self.tokens = words(search.query)
        self.phrase = " " + " ".join(self.tokens) + " " if len(self.tokens) > 1 else None
        self.dates = set(_DATE.findall(search.query))
        stages = [stage for stage, cues in _STAGE_CUES.items() if cues.intersection(self.tokens)]
        self.stage = stages[0] if len(stages) == 1 else None

    def rank(self, base, record):
        if not self.tokens:
            return base  # Browsing uses the ordinary retrieval hints.
        entity = any(words(name) == self.tokens for name in record.get("entities") or ())
        # Tokens cannot contain spaces. Padding enforces word boundaries and
        # searching each field separately prevents cross-field phrases.
        phrase = self.phrase is not None and (entity or any(
            self.phrase in " " + " ".join(words(field)) + " " for field in _fields(record)))
        tie = 0
        if record.get("type") == "episodic":
            if record.get("valid_from") in self.dates:
                tie += 2
            if self.stage and self.stage == record.get("event_stage"):
                tie += 1
        # A phrase is worth one more matching word, an entity name two.
        # Even both time cues together cannot displace a higher relevance.
        return 4 * (base + 4 * entity + 2 * phrase) + tie


class SearchIndex:
    """Index one stable sequence from Store.iter_eligible(), then discard it."""

    def __init__(self, eligible: Sequence[_Row]):
        self._snapshot = id(eligible), len(eligible)
        self._postings: dict[str, set[int]] = defaultdict(set)
        self._private: set[int] = set()
        for i, (_, found) in enumerate(eligible):
            if not found.eligible:
                continue
            if found.record.get("sensitive"):
                self._private.add(i)
                continue
            for field in _fields(found.record):
                for token in word_forms(field):
                    self._postings[token].add(i)

    def _positions(self, search: _Search):
        if not search.terms:
            return range(self._snapshot[1])
        postings = [set().union(*(self._postings.get(form, ()) for form in accepted))
                    for accepted in search.terms.values()]
        if search.all_terms:
            postings.sort(key=len)
            hits = postings[0].intersection(*postings[1:])
        else:
            hits = set().union(*postings)
        hits.update(self._private)  # Always score sensitive rows transiently.
        return sorted(hits)

    def matches(self, search: _Search, eligible: Sequence[_Row]) -> Iterator[tuple[str, Eligibility, int]]:
        """Yield hits in snapshot order. Recall owns section order, hints and budgets."""
        if self._snapshot != (id(eligible), len(eligible)):
            raise ValueError("use the same eligible snapshot for indexing and matching")
        signals = _Signals(search)
        for position in self._positions(search):
            rid, found = eligible[position]
            if found.eligible:
                base = search.score(found.record)
                if base > 0:
                    yield rid, found, signals.rank(base, found.record)
