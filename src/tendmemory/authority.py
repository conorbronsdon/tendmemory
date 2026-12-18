"""Authority stamping (docs/DESIGN.md sections 4 and 7, docs/MODULES.md section 4).

Two functions carry the rules:

- stamp_source() gives one source its class from the capture channel and from
  what the kernel verified. Caller input can only lower a class: declaring a
  source external, or a URL locator, makes it untrusted. Nothing the caller
  says raises a class.
- record_authority() is the weakest class among a record's sources and its
  derived_from parents. The kernel recomputes it on every write.

Stage 2 fills the Verification seam. A read or write that can verify passes
a Context whose verifier the store builds (verify.py): it reads a registered
source now, or finds the person's attestation of a quote. Without a verifier
nothing is verified, so a missed call site withholds a top-class record
rather than serving it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional

from . import ancestry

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
    # Stage 2. claim_confirmed: a person confirmed this exact claim through
    # the kernel (a receipt binds it), not merely a `confirmation` field.
    # claim_scope: for a registered source with named fields, the structured
    # values a verbatim claim must lie in; None means the whole quote.
    claim_confirmed: bool = False
    claim_scope: Optional[tuple] = None
    # Stage 3. remote_registered: an approved registry entry covers this
    # remote locator for the record's subject and the selector reads only
    # fields it declares structured. An outage leaves it set, so the class
    # is capped (choice 100), never untrusted; a live read that does not give
    # back the stored quote and digest clears it (the value is unverified).
    remote_registered: bool = False
    # unregistered_field: the locator is a registered source, but the
    # selector reads a field its entry does not declare structured (choice
    # 67). The source is untrusted, whatever else holds.
    unregistered_field: bool = False


NOTHING_VERIFIED = Verification()


@dataclass(frozen=True)
class Context:
    """Whether the authority module is on, and the verifier a read or write
    uses. It is truthy exactly when the module is on, so every function that
    takes `authority_module` accepts a Context or a plain bool. A bool means
    nothing is verified (fail closed)."""

    module_on: bool
    verify: Optional[Callable] = None   # verify(record, index, source) -> Verification

    def __bool__(self) -> bool:
        return bool(self.module_on)


def _verify(authority_module, record, index, source) -> Verification:
    fn = getattr(authority_module, "verify", None)
    if not authority_module or fn is None or not isinstance(record, dict):
        return NOTHING_VERIFIED
    try:
        v = fn(record, index, source)
    except Exception:  # noqa: BLE001 - a verifier that fails verifies nothing
        return NOTHING_VERIFIED
    return v if isinstance(v, Verification) else NOTHING_VERIFIED


def weakest(classes) -> str:
    classes = list(classes)
    if not classes:
        raise AuthorityError("authority needs at least one source")
    for c in classes:
        if c not in RANK:
            raise AuthorityError("unknown authority class: %r" % (c,))
    return min(classes, key=lambda c: RANK[c])


def _is_remote(ref) -> bool:
    from .remote import is_remote_form

    return isinstance(ref, str) and is_remote_form(ref)


def is_external_ref(ref: str) -> bool:
    return bool(_URL.match(ref or ""))


def _claim_in_quote(claim: str, quote: str) -> bool:
    norm = lambda s: " ".join(s.split())  # noqa: E731
    return bool(claim) and bool(norm(claim)) and norm(claim) in norm(quote)


def _claim_in(claim: str, quote: str, scope) -> bool:
    """Verbatim test. With a scope, the claim must lie in one structured
    value of the source, not anywhere in the quote."""
    if scope is None:
        return _claim_in_quote(claim, quote)
    return any(isinstance(t, str) and _claim_in_quote(claim, t) for t in scope)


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
    # Content a remote reader fetched is external content unless an approved
    # registry entry covers it as a declared structured field
    # (remote-readers): an unregistered locator, or text a registered one
    # yields through any other selector, is untrusted.
    if _is_remote(ref) and not (verification.registry_match or verification.remote_registered):
        return "untrusted"
    if not authority_module:
        return "agent_report"
    if verification.unregistered_field:
        return "untrusted"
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
    scope = verification.claim_scope if verification.registry_match else None
    if not (_claim_in(claim, quote, scope) or confirmed or verification.claim_confirmed):
        return "agent_report"
    return top


def record_authority(source_classes, parent_classes=()) -> str:
    """Weakest class among the sources and the derived_from parents."""
    return weakest(list(source_classes) + list(parent_classes))


def read_class(source, claim, authority_module, confirmed: bool = False, record=None, index=None) -> str:
    """The class of a stored source, recomputed with the capture function.

    Used on every read and on every write of a stored record. The kernel
    re-applies everything it can check: an unstamped or stamped locator with
    a URL scheme is untrusted, a stored untrusted stamp stays untrusted, a
    top class needs the authority module, its quote, a claim verbatim in the
    quote (or in a structured value) or confirmed, and what the verifier in
    `authority_module` establishes now: a registered source read again, or a
    quote a person attested. A stored stamp can lower the result and never
    raises it. Nothing is taken from the stamp as verification. With no
    verifier, a top-class stamp reads as agent_report at most (fails closed).
    When a verifier is present, only a kernel-bound confirmation counts; a
    `confirmation` field alone does not. Anything malformed is untrusted.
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
    verification = NOTHING_VERIFIED
    if getattr(authority_module, "verify", None) is not None:
        verification = _verify(authority_module, record, index, source)
        confirmed = False
    kernel = stamp_source(ref, channel, quote, claim if isinstance(claim, str) else "",
                          verification, bool(authority_module), confirmed)
    return weakest([stored, kernel])


def effective_class(record: dict, lookup, authority_module: bool, _seen=frozenset(), memo=None) -> str:
    """A stored record's class, recomputed from what it rests on.

    The weakest of its sources' read-time classes and its parents' own
    effective classes, recursively, capped by its stored authority if that is
    lower. Never reads a parent's stored authority or stamps as the answer.
    Fails closed: a missing parent, a cycle, or a malformed value counts as
    untrusted.
    """
    if not isinstance(record, dict):
        return "untrusted"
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
    return [read_class(s, record.get("claim", ""), authority_module, confirmed, record=record, index=i)
            for i, s in enumerate(sources)]


def recompute(record: dict, lookup, authority_module: bool, _seen=frozenset(), memo=None) -> str:
    """Weakest of the record's read-time source classes and its parents' effective classes.

    memo, when given, holds each parent's recomputed class by id for one
    read call. That is sound under cycles: a record on a derived_from cycle
    comes out untrusted from whichever member the walk starts, and a record
    off every cycle does not depend on the walk that reached it."""
    return inherited_class(record, lookup, lambda row: source_classes(row, authority_module), _seen, memo)


def inherited_class(record, lookup, classes_for, seen, memo):
    """Use the same ancestry rules for live and bundled evidence.

    Only parents are capped here. The caller compares the root's stored
    class against the recomputed one to detect an overstatement.
    """
    if not isinstance(record, dict) or not isinstance(record.get("id"), str):
        return "untrusted"

    def visit(rid, root):
        row = record if root else lookup(rid)
        if not isinstance(row, dict) or row.get("id") != rid:
            return "untrusted"
        parents = row.get("derived_from", [])
        if not isinstance(parents, list):
            return "untrusted"
        classes = classes_for(row) or ["untrusted"]
        for pid in parents:
            if not isinstance(pid, str):
                return "untrusted"
            classes.append((yield pid))
        stored = row.get("authority")
        if not root and stored is not None:
            classes.append(stored if isinstance(stored, str) and stored in RANK else "untrusted")
        return weakest(classes)

    return ancestry.fold(record["id"], visit, memo=memo, cycle="untrusted", seen=seen)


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
