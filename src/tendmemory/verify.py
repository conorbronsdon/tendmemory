"""What the kernel can verify about a source now (docs/MODULES.md section 4).

The store builds one Verifier per read or write call and hands it to the
authority functions inside an `authority.Context`. Two top-class paths, and
each is repeated by every read, with nothing taken from the stored stamp:

- system_of_record: the source names a selector, an approved registry entry
  covers the record's subject, this locator and that selector, the kernel
  reads the file now, the selector matches exactly once, and the live span,
  the quote and the stored digest are one span. A structured field must hold
  the claim, or a person must have confirmed it. A source whose span changed
  or cannot be read is not system_of_record at this read. A record whose
  witnessed span changed is returned at the recomputed class, labelled
  (choice 57, `span_changed_only`); it is never served above it.
- principal_statement: the source is a session turn (`session:` locator)
  whose quote a person attested through the kernel (`tendmem attest`, the
  person gate). The attestation is a receipt binding the locator and the
  quote's digest. A transcript handed to the kernel never raises a class: on
  the CLI the caller who would hand it is the agent.

A `confirmation` counts only when an attest receipt binds it, written by
`tendmem attest` or by the apply of a correction whose wording a person
confirmed (choice 107): the record id, the digest of the claim as it is now, and the same `by` and
`at`. A confirmation field written by hand, or left over from a claim that
was edited since, confirms nothing.

Within one call each file is read once and the receipts are read once.
"""
from __future__ import annotations

import hashlib
import json

from . import authority as auth
from . import config as cfg
from . import registry as reg
from . import selectors
from .reader import has_reader, is_remote_ref
from .spans import quote_matches, span_digest

SESSION_PREFIX = "session:"
ATTEST_KIND = "attest"
WITNESS_KIND = "witness"
RESOLVED_UNTRUSTED = "untrusted"


def claim_digest(claim) -> str | None:
    if not isinstance(claim, str):
        return None
    return hashlib.sha256(claim.encode("utf-8")).hexdigest()


def quote_digest(quote) -> str | None:
    if not isinstance(quote, str) or not quote:
        return None
    return span_digest(quote)


def span_identity(source) -> tuple | None:
    """(locator, selector, digest) of a selected source, as a witness binds it."""
    if not isinstance(source, dict) or not isinstance(source.get("select"), dict):
        return None
    try:
        select = json.dumps(source["select"], sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    return (source.get("ref"), select, source.get("sha256"))


def is_session_ref(ref) -> bool:
    return isinstance(ref, str) and ref.startswith(SESSION_PREFIX) and len(ref) > len(SESSION_PREFIX)


class Attestations:
    """The person's attestations, read from the store's receipts."""

    def __init__(self, receipts, principal: str):
        self.statements = set()     # (ref, quote digest)
        self.confirmations = set()  # (record id, claim digest, by, at)
        # (record id, claim digest, locator, selector, digest) ->
        # [(approved registry digest, structured fields)] (choice 57)
        self.witnessed_spans = {}
        for data in receipts:
            if not isinstance(data, dict) or data.get("by") != principal:
                continue
            if data.get("kind") == WITNESS_KIND:
                digest = data.get("registry_sha256")
                if not isinstance(digest, str):
                    continue
                for item in data.get("spans") or []:
                    ident = span_identity(item)
                    if ident and isinstance(data.get("id"), str) and isinstance(data.get("claim_sha256"), str) \
                            and isinstance(item.get("fields"), list):
                        self.witnessed_spans.setdefault((data["id"], data["claim_sha256"]) + ident, []).append(
                            (digest, item["fields"]))
                continue
            if data.get("kind") != ATTEST_KIND:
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

    def witnessed(self, record: dict, source: dict) -> list:
        """[(approved registry digest, structured fields)] for each time the
        kernel read this exact span live under the registry, as
        system_of_record, for this record and this claim (choice 57)."""
        ident = span_identity(source)
        if ident is None:
            return []
        return self.witnessed_spans.get((record.get("id"), claim_digest(record.get("claim"))) + ident, [])

    def attested(self, source: dict) -> bool:
        return (source.get("ref"), quote_digest(source.get("quote"))) in self.statements


def load_receipts(store) -> list:
    """Receipts that count: only those a kernel commit added (choice 66)."""
    return [data for _, data in store.counted_receipts()[0]]


class Verifier:
    """verify(record, index, source) -> authority.Verification, for one call."""

    def __init__(self, store, memo=None, span_changed_for=None):
        self.store = store
        self.cache = memo if memo is not None else {}
        modules = store.config["modules"]
        self.authority_on = bool(modules.get("authority"))
        self.registry_on = self.authority_on and bool(modules.get("source-registry"))
        # Set only by span_changed_only(): the record whose own registered
        # spans may have changed since capture (choice 57).
        self.span_changed_for = span_changed_for

    def span_changed_only(self, record_id) -> "Verifier":
        """A verifier for one question: would this record recompute to its
        stored class if each registered span it holds that changed since the
        kernel witnessed it still read as it did then (choice 57)? Every
        other check runs as usual. A read never serves at the result; it only
        decides between returning the record at its recomputed class,
        labelled, and withholding it."""
        return Verifier(self.store, self.cache, span_changed_for=record_id)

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

    def read(self, ref, subject=None):
        return self._once(("read", ref, subject), lambda: self._root().read(ref, subject=subject))

    def linked(self, ref) -> bool:
        """A registered path is never verified through a link (choice 67)."""
        return self._once(("linked", ref), lambda: self._root().link_problem(ref)) is not None

    # ------------------------------------------------------------- verify
    def registry_check(self, subject, source):
        """(entry, live selection, file text) when the source is the registered
        span read now, or None."""
        if not self.registry_on or not isinstance(source, dict):
            return None
        ref, select = source.get("ref"), source.get("select")
        if not has_reader(ref) or not isinstance(select, dict):
            return None
        entry = reg.entry_for(self.entries(), subject, ref, select)
        if entry is None or self.linked(ref):
            return None
        read = self.read(ref, subject)
        if not read.ok:
            return None
        selection = selectors.select(read.text, select, ref)
        if not selection.ok:
            return None
        return entry, selection, read.text

    def remote_registered(self, subject, source) -> bool:
        """An approved entry covers this remote source for the subject, and
        its selector reads only declared structured fields. No read."""
        ref, select = source.get("ref"), source.get("select")
        if not self.registry_on or not is_remote_ref(ref) or not isinstance(select, dict):
            return False
        entry = reg.entry_for(self.entries(), subject, ref, select)
        return entry is not None and reg.rendered_fields_structured(entry, select)

    def _remote_unverified(self, subject, source) -> bool:
        """The live read of this remote source succeeded and does not give
        back its stored quote and digest. A failed read is not this: an
        outage proves nothing, and choice 100 caps it instead."""
        ref, select = source.get("ref"), source.get("select")
        read = self.read(ref, subject)
        if not read.ok:
            return False
        selection = selectors.select(read.text, select, ref)
        quote, sha = source.get("quote"), source.get("sha256")
        if not selection.ok or not isinstance(quote, str) or not isinstance(sha, str):
            return True
        live = selection.sha256
        return not (sha == live and quote_matches(source))

    def _changed_since_witnessed(self, record, source):
        """The entry, when this source is a registered span the kernel
        witnessed as system_of_record for this record and claim, whose live
        span now differs or no longer matches once; else None. The registry
        must still be approved and cover it, and the file must be readable."""
        if not self.registry_on or not isinstance(source, dict):
            return None
        ref, select, quote, sha = source.get("ref"), source.get("select"), source.get("quote"), source.get("sha256")
        if not has_reader(ref) or not isinstance(select, dict) or not isinstance(quote, str) or not quote:
            return None
        if not quote_matches(source):
            return None
        bindings = self.attestations().witnessed(record, source)
        if not bindings:
            return None
        entry = reg.entry_for(self.entries(), record.get("subject"), ref, select)
        if entry is None or self.linked(ref):
            return None
        # The registry approved now must be the one the kernel witnessed
        # under, or a later approval that still lists the witnessed fields
        # as structured.
        approved = self.store.config.get(cfg.REGISTRY_KEY)
        if not any(digest == approved or reg.still_covers(entry, fields) for digest, fields in bindings):
            return None
        read = self.read(ref, record.get("subject"))
        if not read.ok:
            # A remote reader that fails (no network, a rate limit) is not
            # evidence of anything; the witnessed record is served below its
            # stored class, labelled, rather than withheld, as a changed span
            # is (remote-readers). A local file that cannot be read withholds.
            if is_remote_ref(ref):
                self.cache.setdefault("remote_unreadable", set()).add(record.get("id"))
                return entry
            return None
        selection = selectors.select(read.text, select, ref)
        if selection.ok and selection.sha256 == sha:
            return None
        return entry

    def resolved_class(self, subject, ref, select) -> str:
        """The class text read through a pointer renders with: the source's
        class only when the approved registry covers the subject, locator and
        selector and every field returned is declared structured."""
        if not self.registry_on or not has_reader(ref) or not isinstance(select, dict):
            return RESOLVED_UNTRUSTED
        entry = reg.entry_for(self.entries(), subject, ref, select)
        if entry is None or self.linked(ref) or not reg.rendered_fields_structured(entry, select):
            return RESOLVED_UNTRUSTED
        return "system_of_record"

    def __call__(self, record, index, source) -> auth.Verification:
        if not self.authority_on or not isinstance(record, dict) or not isinstance(source, dict):
            return auth.NOTHING_VERIFIED
        confirmed = self.attestations().confirms(record)
        if self.span_changed_for is not None and record.get("id") == self.span_changed_for:
            changed = self._changed_since_witnessed(record, source)
            if changed is not None:
                return auth.Verification(registry_match=True, claim_confirmed=confirmed)
        if self.registry_on and reg.unstructured_field(self.entries(), record.get("subject"), source.get("ref"),
                                                       source.get("select")):
            return auth.Verification(unregistered_field=True)
        found = self.registry_check(record.get("subject"), source)
        if found is not None:
            entry, selection, text = found
            quote, sha = source.get("quote"), source.get("sha256")
            live = selection.sha256
            if isinstance(quote, str) and quote and sha == live and quote_matches(source):
                usable, scope = reg.claim_scope(entry, source["select"], text)
                if usable:
                    return auth.Verification(registry_match=True, claim_confirmed=confirmed, claim_scope=scope)
        if is_session_ref(source.get("ref")) and self.attestations().attested(source):
            sha = source.get("sha256")
            if sha is None or sha == quote_digest(source.get("quote")):
                return auth.Verification(principal_quote=True, claim_confirmed=confirmed)
        subject = record.get("subject")
        registered = self.remote_registered(subject, source)
        # A registered remote value that a live read does not give back is
        # unverified, so untrusted. The relaxed verifier (choice 57) asks
        # what the class would be if it still read as captured; the record
        # is then served at the lower class, labelled source changed.
        if registered and self.span_changed_for != record.get("id") and self._remote_unverified(subject, source):
            registered = False
        return auth.Verification(claim_confirmed=confirmed, remote_registered=registered)


def context(store, memo=None) -> auth.Context:
    """The authority context for one read or write call."""
    on = bool(store.config["modules"].get("authority"))
    return auth.Context(on, Verifier(store, memo) if on else None)
