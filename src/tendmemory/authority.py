"""Authority stamping (docs/DESIGN.md sections 4 and 7, docs/MODULES.md section 4).

Two functions carry the rules:

- stamp_source() gives one source its class from the capture channel and from
  what the kernel verified. Caller input can only lower a class: declaring a
  source external, or a URL locator, makes it untrusted. Nothing the caller
  says raises a class.
- record_authority() is the weakest class among a record's sources and its
  derived_from parents. The kernel recomputes it on every write.

Slice A has no source registry, no transcript reader and no apply step, so no
Verification it builds ever claims a top class. The Verification type is the
seam those later slices fill in.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Highest first, as in record-schema.json #/$defs/authority.
CLASSES = ("system_of_record", "principal_statement", "agent_report", "untrusted")
RANK = {c: len(CLASSES) - i for i, c in enumerate(CLASSES)}  # untrusted=1 .. system_of_record=4
TOP_CLASSES = ("system_of_record", "principal_statement")

CHANNEL_AGENT = "agent"
CHANNEL_EXTERNAL = "external"

_URL = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")


class AuthorityError(ValueError):
    """A write would carry more authority than the kernel can stand behind."""


@dataclass(frozen=True)
class Verification:
    """What the kernel itself verified about one source.

    registry_match: the locator is a source-registry entry and the kernel read
        the quote there (source-registry module, a later slice).
    principal_quote: the quote was matched to the principal's own turn, or
        the principal confirmed it (a later slice).
    """

    registry_match: bool = False
    principal_quote: bool = False


NOTHING_VERIFIED = Verification()


def weakest(classes) -> str:
    classes = list(classes)
    if not classes:
        raise AuthorityError("authority needs at least one source")
    for c in classes:
        if c not in RANK:
            raise AuthorityError("unknown authority class: %r" % (c,))
    return min(classes, key=lambda c: RANK[c])


def is_external_ref(ref: str) -> bool:
    return bool(_URL.match(ref or ""))


def _claim_in_quote(claim: str, quote: str) -> bool:
    norm = lambda s: " ".join(s.split())  # noqa: E731
    return bool(claim) and norm(claim) in norm(quote)


def stamp_source(
    ref: str,
    channel: str,
    quote: str | None,
    claim: str,
    verification: Verification = NOTHING_VERIFIED,
    authority_module: bool = False,
    confirmed: bool = False,
) -> str:
    """The class of one source, from the channel and what was verified."""
    if channel not in (CHANNEL_AGENT, CHANNEL_EXTERNAL):
        raise AuthorityError("unknown capture channel: %r" % (channel,))
    if channel == CHANNEL_EXTERNAL or is_external_ref(ref):
        return "untrusted"
    if not authority_module:
        return "agent_report"
    if verification.registry_match:
        top = "system_of_record"
    elif verification.principal_quote:
        top = "principal_statement"
    else:
        return "agent_report"
    # A top-class source must carry its quote, and the claim must be verbatim
    # in it or confirmed by a principal. Otherwise it is an agent_report.
    if not quote:
        return "agent_report"
    if not (_claim_in_quote(claim, quote) or confirmed):
        return "agent_report"
    return top


def record_authority(source_classes, parent_classes=()) -> str:
    """Weakest class among the sources and the derived_from parents."""
    return weakest(list(source_classes) + list(parent_classes))


def effective_class(record: dict, lookup, _seen=frozenset()) -> str:
    """A stored record's class, recomputed from what it rests on.

    The weakest of its sources' stamps and its parents' own effective
    classes, recursively, capped by its stored authority if that is lower.
    Never reads a parent's stored authority as the answer, so a parent whose
    field is missing or wrong cannot lend a child a higher class. Fails
    closed: a missing parent, a cycle, or an unknown class counts as untrusted.
    """
    classes = [recompute(record, lookup, _seen)]
    stored = record.get("authority")
    if stored is not None:
        classes.append(stored if stored in RANK else "untrusted")
    return weakest(classes)


def recompute(record: dict, lookup, _seen=frozenset()) -> str:
    """Weakest of the record's source stamps and its parents' effective classes."""
    rid = record.get("id")
    if rid in _seen:
        return "untrusted"
    seen = _seen | {rid}
    classes = []
    for s in record.get("sources") or []:
        cls = s.get("authority", "agent_report") if isinstance(s, dict) else "untrusted"
        classes.append(cls if cls in RANK else "untrusted")
    for pid in record.get("derived_from") or []:
        parent = lookup(pid)
        classes.append("untrusted" if not isinstance(parent, dict) else effective_class(parent, lookup, seen))
    return weakest(classes or ["untrusted"])


def check_stored(stored: str | None, recomputed: str) -> None:
    """SPEC section 2, writer rule 1: reject a stored value that is higher."""
    if stored is None:
        return
    if stored not in RANK:
        raise AuthorityError("unknown authority class: %r" % (stored,))
    if RANK[stored] > RANK[recomputed]:
        raise AuthorityError(
            "stored authority %s is higher than the recomputed %s" % (stored, recomputed)
        )
