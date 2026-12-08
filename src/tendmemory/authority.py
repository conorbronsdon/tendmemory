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


def read_class(source, claim, authority_module: bool, confirmed: bool = False) -> str:
    """The class of a stored source, recomputed with the capture function.

    Used on every read and on every write of a stored record. The kernel
    re-applies everything it can check without the source itself: an
    unstamped or stamped locator with a URL scheme is untrusted, a stored
    untrusted stamp stays untrusted, a top class needs the authority module,
    its quote, and a claim verbatim in the quote or confirmed. A stored stamp
    can lower the result and never raises it. Nothing is taken from the stamp
    as verification: this version has no source registry or transcript reader
    to repeat the top-class checks, so a stored system_of_record or
    principal_statement stamp reads as agent_report at most (fails closed).
    Anything malformed is untrusted.
    """
    if not isinstance(source, dict):
        return "untrusted"
    stored = source.get("authority", "agent_report")
    if not isinstance(stored, str) or stored not in RANK:
        return "untrusted"
    ref = source.get("ref", "")
    quote = source.get("quote")
    if not isinstance(ref, str) or (quote is not None and not isinstance(quote, str)):
        return "untrusted"
    channel = CHANNEL_EXTERNAL if stored == "untrusted" else CHANNEL_AGENT
    kernel = stamp_source(ref, channel, quote, claim if isinstance(claim, str) else "",
                          NOTHING_VERIFIED, authority_module, confirmed)
    return weakest([stored, kernel])


def effective_class(record: dict, lookup, authority_module: bool, _seen=frozenset(), memo=None) -> str:
    """A stored record's class, recomputed from what it rests on.

    The weakest of its sources' read-time classes and its parents' own
    effective classes, recursively, capped by its stored authority if that is
    lower. Never reads a parent's stored authority or stamps as the answer.
    Fails closed: a missing parent, a cycle, or a malformed value counts as
    untrusted.
    """
    classes = [recompute(record, lookup, authority_module, _seen, memo)]
    stored = record.get("authority")
    if stored is not None:
        classes.append(stored if isinstance(stored, str) and stored in RANK else "untrusted")
    return weakest(classes)


def source_classes(record: dict, authority_module: bool) -> list:
    sources = record.get("sources")
    if not isinstance(sources, list):
        return ["untrusted"]
    confirmed = isinstance(record.get("confirmation"), dict)
    return [read_class(s, record.get("claim", ""), authority_module, confirmed) for s in sources]


def recompute(record: dict, lookup, authority_module: bool, _seen=frozenset(), memo=None) -> str:
    """Weakest of the record's read-time source classes and its parents' effective classes.

    memo, when given, holds each parent's recomputed class by id for one
    read call. That is sound under cycles: a record on a derived_from cycle
    comes out untrusted from whichever member the walk starts, and a record
    off every cycle does not depend on the walk that reached it."""
    if not isinstance(record, dict):
        return "untrusted"
    rid = record.get("id")
    if not isinstance(rid, str) or rid in _seen:
        return "untrusted"
    seen = _seen | {rid}
    classes = source_classes(record, authority_module)
    parents = record.get("derived_from") or []
    if not isinstance(parents, list):
        return "untrusted"
    for pid in parents:
        parent = lookup(pid) if isinstance(pid, str) else None
        if not isinstance(parent, dict):
            classes.append("untrusted")
        elif memo is not None and pid in memo:
            classes.append(memo[pid])
        else:
            cls = effective_class(parent, lookup, authority_module, seen, memo)
            if memo is not None:
                memo[pid] = cls
            classes.append(cls)
    return weakest(classes or ["untrusted"])


def check_stored(stored: str | None, recomputed: str) -> None:
    """SPEC section 2, writer rule 1: reject a stored value that is higher."""
    if stored is None:
        return
    if not isinstance(stored, str) or stored not in RANK:
        raise AuthorityError("unknown authority class: %r" % (stored,))
    if RANK[stored] > RANK[recomputed]:
        raise AuthorityError(
            "stored authority %s is higher than the recomputed %s" % (stored, recomputed)
        )
