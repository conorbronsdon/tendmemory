"""Gate check 4: evidence qualifies (docs/DESIGN.md section 5, Gate;
docs/MODULES.md section 4, Gate checks added).

The full gate (checks 1 to 7) is the curators' work. This is the kernel side
of check 4, as one function a gate calls:

- Each evidence item is stamped by the kernel. The proposer's `authority`
  label is ignored. An item is system_of_record only when an approved
  registry entry covers the target's subject, the locator and the selector,
  and the kernel reads that span now with the item's quote and digest. It is
  principal_statement only when it is a session quote a person attested
  (`tendmem attest`). Anything else is untrusted: a page, an unregistered
  file, a session turn nobody attested, an item the kernel cannot read.
- At least one item must outrank the target's class, or be a fresh read of
  one of the target's own sources showing a different span, or be a
  successor from the same authority holder (a principal's attested
  statement against a principal-owned record; a store has one principal).
- Equal-rank evidence from anyone else makes the proposal a flag.

The target's class here is its stored `authority` (choice 61): a gate that
compares against the higher of the stored and recomputed classes is never
easier to pass than one that uses the lower.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import authority as auth
from . import registry as reg
from .reader import is_local_ref
from .spans import span_digest
from .verify import Verifier, is_session_ref, quote_digest


@dataclass(frozen=True)
class ItemStamp:
    ref: object
    cls: str
    read_problem: str | None = None   # why the kernel's read does not match the item (a check 3 signal)
    fresh_read: bool = False          # a fresh read of the target's own source showing a different span


@dataclass
class EvidenceCheck:
    passed: bool
    disposition: str                  # pass, flag, reject, or not_run (authority module off)
    reason: str
    items: list = field(default_factory=list)


def _selector_key(ref, select) -> tuple:
    return (ref, tuple(sorted((k, repr(v)) for k, v in (select or {}).items() if k != "columns")))


def _stamp(verifier: Verifier, target: dict, item) -> ItemStamp:
    if not isinstance(item, dict):
        return ItemStamp(None, "untrusted", "the evidence item is not a mapping")
    ref, select, quote, sha = item.get("ref"), item.get("select"), item.get("quote"), item.get("sha256")
    if not isinstance(ref, str) or auth.is_external_ref(ref):
        return ItemStamp(ref, "untrusted", "no reader for this locator in this version")
    if is_session_ref(ref):
        if select is None and verifier.attestations().attested(item) and sha in (None, quote_digest(quote)):
            return ItemStamp(ref, "principal_statement")
        return ItemStamp(ref, "untrusted", "a session turn the person has not attested")
    if not is_local_ref(ref) or not isinstance(select, dict):
        return ItemStamp(ref, "untrusted", "evidence needs a local locator and a selector the kernel can read")
    read = verifier.read(ref)
    if not read.ok:
        return ItemStamp(ref, "untrusted", read.reason)
    from . import selectors

    selection = selectors.select(read.text, select, ref)
    if not selection.ok:
        return ItemStamp(ref, "untrusted", selection.reason)
    live = span_digest(selection.span)
    if sha != live or not isinstance(quote, str) or span_digest(quote) != live:
        return ItemStamp(ref, "untrusted", "the quote or digest differs from the span the kernel reads now")
    own = {_selector_key(s.get("ref"), s.get("select")): s.get("sha256")
           for s in target.get("sources") or [] if isinstance(s, dict) and isinstance(s.get("select"), dict)}
    key = _selector_key(ref, select)
    fresh = key in own and own[key] != live
    found = verifier.registry_check(target.get("subject"), item)
    if found is None:
        return ItemStamp(ref, "untrusted", None, fresh)
    # The same structured-field rule as a record's own source: a field the
    # entry does not declare structured carries no class.
    usable, _ = reg.claim_scope(found[0], select, found[2])
    if not usable:
        return ItemStamp(ref, "untrusted", None, fresh)
    return ItemStamp(ref, "system_of_record", None, fresh)


def check_evidence(store, target: dict, evidence) -> EvidenceCheck:
    """Gate check 4 for a proposal on `target` citing `evidence`."""
    if not store.config["modules"].get("authority"):
        return EvidenceCheck(False, "not_run", "the authority module is off: check 4 does not run, "
                                               "and nothing is accepted on the strength of evidence")
    if not isinstance(target, dict):
        return EvidenceCheck(False, "reject", "no target record")
    stored = target.get("authority", "agent_report")
    if not isinstance(stored, str) or stored not in auth.RANK:
        return EvidenceCheck(False, "reject", "the target's authority is not a known class")
    verifier = Verifier(store)
    items = [_stamp(verifier, target, e) for e in (evidence if isinstance(evidence, list) else [])]
    rank = auth.RANK[stored]
    for it in items:
        if auth.RANK[it.cls] > rank:
            return EvidenceCheck(True, "pass", "%s outranks the target's %s" % (it.cls, stored), items)
        if it.fresh_read:
            return EvidenceCheck(True, "pass", "a fresh read of the target's own source shows a different span", items)
        if stored == "principal_statement" and it.cls == "principal_statement":
            return EvidenceCheck(True, "pass", "a later statement by the same principal", items)
    if any(auth.RANK[it.cls] == rank for it in items):
        return EvidenceCheck(False, "flag", "equal-rank evidence from another party: a flag for a person", items)
    return EvidenceCheck(False, "reject", "no evidence item qualifies", items)
