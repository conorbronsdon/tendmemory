"""Advisory subject comparisons for lint (MODULES section 8).

The caller supplies only the active subject index built during its normal
file scan. No reading sidecars, looking at claims or changing eligibility.
"""
from __future__ import annotations

import re
from collections import defaultdict

from .credentials import find_credentials
from .schema import RECORD_SCHEMA
from .sidecar import personal_data_shapes

_SUBJECT = RECORD_SCHEMA["properties"]["subject"]
_WORD = re.compile("[a-z0-9]+")
_LIMIT = 50


def _singular(match) -> str:
    word = match.group()
    if len(word) < 4 or not word.isalpha():
        return word
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("sses", "ches", "shes", "xes", "zes", "statuses", "aliases", "buses")):
        return word[:-2]
    if word.endswith(("ss", "us", "is", "ics")):
        return word
    return word.removesuffix("s")


def _safe_id(rid) -> bool:
    from .store import unsafe_id, valid_id

    return (valid_id(rid) and rid.isprintable() and not unsafe_id(rid)
            and not find_credentials(rid) and not personal_data_shapes(rid))


def _siblings(paths):
    """Same leaf, one parent a qualified form of its sibling.

    A shared field alone is too common, e.g. every vendor might have an
    approval-status. Check for a sibling such as acme and acme-hosting,
    keeping the rest of the path and any numbers intact.
    """
    for path, rid in paths.items():
        prefix, _, leaf = path.rpartition("/")
        ancestor, slash, parent = prefix.rpartition("/")
        stem, _, qualifier = parent.rpartition("-")
        if len(stem) < 3 or len(qualifier) < 3 or not qualifier.isalpha():
            continue
        other = paths.get(ancestor + slash + stem + "/" + leaf)
        if other:
            yield rid, other, "same field under related sibling prefixes"


def _spelling(paths):
    """One letter added, dropped, substituted or transposed.

    Index each eligible position in one pass. For substitution the omitted
    letter must be at the SAME position in both words. Hold only one
    position's shortened strings at a time, and one representative per
    match. Even a very crowded prefix never triggers pairwise comparisons.
    """
    positions = defaultdict(list)
    for path, rid in paths.items():
        for match in _WORD.finditer(path):
            word = match.group()
            if len(word) < 4 or not word.isalpha():
                continue  # Ignore version changes, numeric IDs and short labels.
            for i in range(match.start(), match.end()):
                if len(word) >= 5:
                    positions[i].append(path)
                # Inspect a transposition from only one direction.
                if i + 1 < match.end() and path[i] > path[i + 1]:
                    swapped = path[:i] + path[i + 1] + path[i] + path[i + 2:]
                    if swapped in paths:
                        yield rid, paths[swapped], "transposed letters"

    for i, words in positions.items():
        seen = {}
        for path in words:
            rid = paths[path]
            shorter = path[:i] + path[i + 1:]
            if shorter in paths:
                yield rid, paths[shorter], "one extra letter"
            if shorter in seen:
                yield rid, seen[shorter], "one different letter"
            else:
                seen[shorter] = rid


def _candidates(active_subjects):
    scopes = defaultdict(dict)
    for (subject, scope), ids in sorted(active_subjects.items()):
        if len(subject) > _SUBJECT["maxLength"] or not re.fullmatch(_SUBJECT["pattern"], subject):
            continue
        # Exact duplicates already have a separate error. Pick one safe ID
        # per subject for comparisons with differently named subjects.
        rid = min((rid for rid in ids if _safe_id(rid)), default=None)
        if rid is None:
            continue
        key = _WORD.sub(_singular, subject.replace(".", "-").replace("_", "-"))
        first = scopes[scope].setdefault(key, rid)
        if first != rid:
            yield first, rid, "singular, plural or separator variation"

    for paths in scopes.values():
        if len(paths) > 1:
            yield from _siblings(paths)
            yield from _spelling(paths)


def warn_near_duplicates(active_subjects: dict, report) -> None:
    """Add bounded, deterministic advice. Emit only validated IDs and fixed text."""
    seen = set()
    for first, second, reason in _candidates(active_subjects):
        pair = tuple(sorted((first, second)))
        if first == second or pair in seen:
            continue
        if len(seen) == _LIMIT:
            report.warnings.append("More possible near-duplicate subjects remain. "
                                   "Check the first %d pairs and run lint again." % _LIMIT)
            return
        seen.add(pair)
        report.warnings.append("Possible near-duplicate subjects (%s). Compare "
                               "tendmem why %s --json and tendmem why %s --json." % (reason, *pair))
