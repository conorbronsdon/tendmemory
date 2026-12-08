"""What the kernel can verify about a source now (docs/MODULES.md section 4).

The store builds one Verifier per read or write call and hands it to the
authority functions inside an `authority.Context`. Two top-class paths, and
each is repeated by every read, with nothing taken from the stored stamp:

- system_of_record: the source names a selector, an approved registry entry
  covers the record's subject, this locator and that selector, the kernel
  reads the file now, the selector matches exactly once, and the live span,
  the quote and the stored digest are one span. A structured field must hold
  the claim, or a person must have confirmed it. A source whose span changed
  or cannot be read is not system_of_record at this read.
- principal_statement: the source is a session turn (`session:` locator)
  whose quote a person attested through the kernel (`tendmem attest`, the
  person gate). The attestation is a receipt binding the locator and the
  quote's digest. A transcript handed to the kernel never raises a class: on
  the CLI the caller who would hand it is the agent.

A `confirmation` counts only when a receipt from `tendmem attest` binds it:
the record id, the digest of the claim as it is now, and the same `by` and
`at`. A confirmation field written by hand, or left over from a claim that
was edited since, confirms nothing.

Within one call each file is read once and the receipts are read once.
"""
from __future__ import annotations

import hashlib
import json

from . import authority as auth
from . import registry as reg
from . import selectors
from .reader import is_local_ref
from .recordfile import read_text
from .spans import span_digest

SESSION_PREFIX = "session:"
ATTEST_KIND = "attest"
RESOLVED_UNTRUSTED = "untrusted"


def claim_digest(claim) -> str | None:
    if not isinstance(claim, str):
        return None
    return hashlib.sha256(claim.encode("utf-8")).hexdigest()


def quote_digest(quote) -> str | None:
    if not isinstance(quote, str) or not quote:
        return None
    return span_digest(quote)


def is_session_ref(ref) -> bool:
    return isinstance(ref, str) and ref.startswith(SESSION_PREFIX) and len(ref) > len(SESSION_PREFIX)


class Attestations:
    """The person's attestations, read from the store's receipts."""

    def __init__(self, receipts, principal: str):
        self.statements = set()     # (ref, quote digest)
        self.confirmations = set()  # (record id, claim digest, by, at)
        for data in receipts:
            if not isinstance(data, dict) or data.get("kind") != ATTEST_KIND or data.get("by") != principal:
                continue
            for item in data.get("statements") or []:
                if isinstance(item, dict) and isinstance(item.get("ref"), str) \
                        and isinstance(item.get("quote_sha256"), str):
                    self.statements.add((item["ref"], item["quote_sha256"]))
            conf = data.get("confirmation")
            if isinstance(conf, dict) and isinstance(data.get("id"), str) \
                    and isinstance(data.get("claim_sha256"), str):
                self.confirmations.add((data["id"], data["claim_sha256"], conf.get("by"), conf.get("at")))

    def confirms(self, record: dict) -> bool:
        conf = record.get("confirmation")
        if not isinstance(conf, dict):
            return False
        return (record.get("id"), claim_digest(record.get("claim")), conf.get("by"), conf.get("at")) \
            in self.confirmations

    def attested(self, source: dict) -> bool:
        return (source.get("ref"), quote_digest(source.get("quote"))) in self.statements


def load_receipts(store) -> list:
    out = []
    for p in store._receipt_paths():
        try:
            out.append(json.loads(read_text(p)))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
    return out


class Verifier:
    """verify(record, index, source) -> authority.Verification, for one call."""

    def __init__(self, store, memo=None):
        self.store = store
        self.cache = memo if memo is not None else {}
        modules = store.config["modules"]
        self.authority_on = bool(modules.get("authority"))
        self.registry_on = self.authority_on and bool(modules.get("source-registry"))

    # ---------------------------------------------------------- per call
    def _once(self, key, make):
        if key not in self.cache:
            self.cache[key] = make()
        return self.cache[key]

    def entries(self):
        return self._once("registry", lambda: self.store.registry().usable_entries())

    def attestations(self) -> Attestations:
        return self._once("attestations",
                          lambda: Attestations(load_receipts(self.store), self.store.config["principal"]))

    def _root(self):
        return self._once("root", self.store.source_root)

    def read(self, ref):
        return self._once(("read", ref), lambda: self._root().read(ref))

    # ------------------------------------------------------------- verify
    def registry_check(self, subject, source):
        """(entry, live span, file text) when the source is the registered
        span read now, or None."""
        if not self.registry_on or not isinstance(source, dict):
            return None
        ref, select = source.get("ref"), source.get("select")
        if not is_local_ref(ref) or not isinstance(select, dict):
            return None
        entry = reg.entry_for(self.entries(), subject, ref, select)
        if entry is None:
            return None
        read = self.read(ref)
        if not read.ok:
            return None
        selection = selectors.select(read.text, select, ref)
        if not selection.ok:
            return None
        return entry, selection.span, read.text

    def resolved_class(self, subject, ref, select) -> str:
        """The class text read through a pointer renders with: the source's
        class only when the approved registry covers the subject, locator and
        selector and every field returned is declared structured."""
        if not self.registry_on or not is_local_ref(ref) or not isinstance(select, dict):
            return RESOLVED_UNTRUSTED
        entry = reg.entry_for(self.entries(), subject, ref, select)
        if entry is None or not reg.rendered_fields_structured(entry, select):
            return RESOLVED_UNTRUSTED
        return "system_of_record"

    def __call__(self, record, index, source) -> auth.Verification:
        if not self.authority_on or not isinstance(record, dict) or not isinstance(source, dict):
            return auth.NOTHING_VERIFIED
        confirmed = self.attestations().confirms(record)
        found = self.registry_check(record.get("subject"), source)
        if found is not None:
            entry, span, text = found
            quote, sha = source.get("quote"), source.get("sha256")
            live = span_digest(span)
            if isinstance(quote, str) and quote and sha == live and span_digest(quote) == live:
                usable, scope = reg.claim_scope(entry, source["select"], text)
                if usable:
                    return auth.Verification(registry_match=True, claim_confirmed=confirmed, claim_scope=scope)
        if is_session_ref(source.get("ref")) and self.attestations().attested(source):
            sha = source.get("sha256")
            if sha is None or sha == quote_digest(source.get("quote")):
                return auth.Verification(principal_quote=True, claim_confirmed=confirmed)
        return auth.Verification(claim_confirmed=confirmed)


def context(store, memo=None) -> auth.Context:
    """The authority context for one read or write call."""
    on = bool(store.config["modules"].get("authority"))
    return auth.Context(on, Verifier(store, memo) if on else None)
