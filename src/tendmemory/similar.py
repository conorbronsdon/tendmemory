"""Existing memories that look like a new claim, for the person reviewing it.

Information only. Nothing here judges, merges or refuses a capture.
"""
from __future__ import annotations

from . import access
from .credentials import find_credentials
from .proposals import plain_file
from .recall import _FILLER, forms, words
from .recordfile import RecordFileError, split_record_file
from .sidecar import personal_data_shapes
from .textsafe import line

MAX_LISTED = 3
# Twice the shared words over the words in both claims. Measured on a working
# store of about 500 memories: at 0.5 about 6 claims in 100 have a match and
# none has more than two. At 0.4 it is 15 in 100.
MIN_OVERLAP = 0.5
# One shared word in two very short claims says little.
MIN_SHARED = 2


def _terms(claim) -> dict:
    return {word: forms(word) for word in words(claim) if word not in _FILLER}


def _overlap(mine: dict, other: dict) -> float:
    """0 to 1. Counted from both sides and the smaller kept, so two words of
    one claim that match the same word of the other count once."""
    def found(a, b):
        present = set().union(*b.values())
        return sum(not accepted.isdisjoint(present) for accepted in a.values())

    if not mine or not other:
        return 0.0
    shared = min(found(mine, other), found(other, mine))
    return 2 * shared / (len(mine) + len(other)) if shared >= MIN_SHARED else 0.0


def _cited(record) -> set:
    sources = record.get("sources")
    return {(s["ref"], s["sha256"]) for s in (sources if isinstance(sources, list) else [])
            if isinstance(s, dict) and isinstance(s.get("ref"), str) and isinstance(s.get("sha256"), str)}


def _showable(record) -> bool:
    """A record this note may repeat. Anything sensitive, closed to every
    reader or malformed is left out, and the note does not say so."""
    if (not isinstance(record, dict) or record.get("sensitive") or "sidecar" in record
            or not all(isinstance(record.get(key), str) for key in ("id", "subject", "claim"))):
        return False
    block = record.get("access")
    if "access" in record and not (isinstance(block, dict) and access.valid_readers(block.get("readers"))
                                   and block["readers"]):
        return False
    text = "\n".join(record[key] for key in ("id", "subject", "claim"))
    return not find_credentials(text) and not personal_data_shapes(text)


def _reason(same: bool, overlap: float) -> str:
    return " and ".join(["cites the same text"] * same + ["similar wording"] * (overlap >= MIN_OVERLAP))


def alike(store, record, other) -> str:
    """Why two records look alike, or "" when they do not or when either one
    may not be compared. It says nothing about which came first."""
    if any(not _showable(r) or access.read_problem(store, r) for r in (record, other)):
        return ""
    return _reason(bool(_cited(record) & _cited(other)), _overlap(_terms(record["claim"]), _terms(other["claim"])))


def similar(store, claim, sources=()) -> list:
    """Up to MAX_LISTED active or replaced memories that cite the same text or
    share many of the claim's words, whatever their subject. The same cited
    text comes first, then the closest wording."""
    mine, cited = _terms(claim), _cited({"sources": list(sources)})
    rows = []
    for directory, path in store.iter_record_files():
        if not plain_file(store, path):
            continue
        try:
            record, _ = split_record_file(store._read_record_text(path))
        except (OSError, ValueError, RecordFileError):
            continue
        wanted = "superseded" if directory == "history" else "active"
        if not isinstance(record, dict) or record.get("status") != wanted or not _showable(record):
            continue
        if access.read_problem(store, record):
            continue
        same, overlap = bool(cited & _cited(record)), _overlap(mine, _terms(record["claim"]))
        why = _reason(same, overlap)
        if not why:
            continue
        row = {"id": line(record["id"]), "status": "replaced" if wanted == "superseded" else "active",
               "subject": line(record["subject"]), "claim": line(record["claim"]),
               "why": why}
        rows.append(((not same, -overlap, wanted != "active", row["id"]), row))
    return [row for _, row in sorted(rows, key=lambda pair: pair[0])[:MAX_LISTED]]
