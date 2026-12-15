"""Python interface to the file-backed kernel. See docs/PYTHON.md.

Local callers have the same access as the user running the CLI, including
any unlocked sidecars. Never expose this object as an agent's tool set.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

from . import (checking, checks, config, curate, dependencies, history, hotset, imports, inbox,
               proposals, recall, review, session)
from .person import PersonRequired
from .recall import RecallResult, render_result
from .recordfile import file_errors, split_record_file
from .remote import Remote
from .schema import record_errors, sidecar_errors
from .store import (CaptureInput, CaptureRejected, CaptureResult, CredentialRejected, Report,
                    SourceInput, Store, StoreError, SubjectHeld, _ts, refuses_unfinished_restore)

__all__ = [
    "Memory", "CaptureInput", "SourceInput", "CaptureResult", "Lookup", "RecallResult",
    "render_result", "record_errors", "sidecar_errors", "file_errors", "split_record_file",
    "StoreError", "CaptureRejected", "CredentialRejected", "SubjectHeld", "PersonRequired",
]


@dataclass
class Lookup:
    """One eligible frame, or only the reasons content was withheld."""

    requested: str
    entry: dict | None = field(repr=False)
    reasons: list[str]
    sha256: str | None = None

    def render(self) -> str:
        """A kernel-framed result for a model. Withheld content yields no frame."""
        return recall.render(self.entry) if self.entry is not None else ""


@refuses_unfinished_restore
def lookup(store: Store, rid: str, *, resolve: bool = False, fresh: bool = False,
           read_budget: int = checks.DEFAULT_READ_BUDGET) -> Lookup:
    """Resolve a supersession chain first, then check the eligible successor."""
    with store.shared_reads():
        found = store.get(rid)
        if found.record is None:
            return Lookup(rid, None, found.reasons)
        budget = checks.Budget(max(0, read_budget))
        cache = checks.ChecksFile(store.root)
        at = _ts(store.clock())
        state = checks.read_state(found.record, store.source_root(), budget, cache, at)
        # A withheld change still belongs in the rot curator's queue.
        cache.save()
        if fresh:
            if state.state != checks.VERIFIED:
                return Lookup(rid, None, [state.state + ": check the current source before acting"])
            if found.record.get("mode") != "pointer":
                matched = {s.index for s in state.sources if s.outcome == checks.VERIFIED}
                if matched != set(range(len(found.record["sources"]))):
                    return Lookup(rid, None, ["incomplete evidence: not every source could be checked"])
        entry = recall.build_entry(store, found.id, found, state, resolve or fresh,
                                   recall.DEFAULT_TOKEN_BUDGET, at, budget)
        if fresh:
            if dependencies.LABEL in entry["labels"]:
                return Lookup(rid, None, [dependencies.LABEL])
            if entry["mode"] == "pointer" and (entry.get("resolved") or {}).get("status") != "read":
                return Lookup(rid, None, ["pointer unreadable: verify directly or ask before acting"])
        # A flag is visible only if the caller can still read all its citations.
        # Following a supersession link does not make its predecessor eligible.
        flags = proposals.open_flags(store).get(found.id, [])
        if flags:
            classes = {found.id: found.authority}
            cited = {key for _, item in flags for key in proposals.flag_record_ids(item)}
            for key in sorted(cited - {found.id}):
                other = store.get(key)
                if other.id == key:
                    classes[key] = other.authority
            labels = proposals.open_flag_labels(store, store.config["modules"]["authority"], classes)
            entry["labels"].extend(labels.get(found.id, []))
        return Lookup(rid, entry, [], sha256=found.sha256)


class Memory:
    """One local store. Reopen it per operation to honor configuration changes.

    Relative store paths are resolved once. Remote reads require a reader
    supplied by the caller and a store configured for the relevant module.
    """

    def __init__(self, path: str | Path, *, runtime: str = "python", remote: Remote | None = None,
                 clock=None):
        self.root = Path(path).resolve()
        self.runtime = runtime
        self.remote = remote
        self._clock = clock
        self.init_warnings: tuple[str, ...] = ()
        self._open()  # Fail at construction if there is no store here.

    def _open(self) -> Store:
        store = Store(self.root, runtime=self.runtime, clock=self._clock)
        store.remote = self.remote
        return store

    @classmethod
    def create(cls, path: str | Path, *, source_root: str | Path | None = None,
               profile: str = "standard", scope_level: str = "private", scope_name: str | None = None,
               principal: str = "owner", writers: str = "one", import_mode: str = "propose",
               runtime: str = "python", remote: Remote | None = None, clock=None) -> Memory:
        """Initialize a new store. A relative source_root is relative to the store."""
        store, _ = Store.init(path, source_root=str(source_root) if source_root is not None else None,
                              profile=profile, scope_level=scope_level, scope_name=scope_name,
                              principal=principal, writers=writers, import_mode=import_mode,
                              runtime=runtime, clock=clock)
        client = cls(store.root, runtime=runtime, remote=remote, clock=clock)
        client.init_warnings = tuple(store.init_warnings)
        return client

    def preview_import(self, path: str | Path) -> dict:
        """Review local notes under the source root. Ready items include untrusted text."""
        return imports.preview(self._open(), path.as_posix() if isinstance(path, Path) else path)

    def stage_import(self, path: str | Path, *, confirm: str, items: list[int] | None = None) -> dict:
        """Queue selected preview items. Check stopped_at for interrupted batches."""
        ref = path.as_posix() if isinstance(path, Path) else path
        return imports.stage(self._open(), ref, confirm, items)

    def capture(self, request: CaptureInput, *, proposal_only: bool = False) -> CaptureResult:
        """Capture a record or queue an inbox item when review is required."""
        store = self._open()
        if request.transcript is None:
            # Honor the same runtime transcript and capture switch as the CLI.
            # Never open a transcript when the session disallows capture.
            from .cli import _transcript

            session.require_capture_on(store)
            request = replace(request, transcript=_transcript(None))
        return store.capture(request, proposal_only=proposal_only)

    def status(self, *, days: int = 7, include_deadlines: bool = False) -> dict:
        """Return local maintenance counts without reading sources or writing files."""
        from .status import overview
        return overview(self._open(), days, include_deadlines=include_deadlines)

    def pending_drafts(self) -> list[str]:
        return inbox.pending(self._open())

    def draft_status(self, draft: str) -> dict:
        """Return decision metadata or a pending draft's decline digest."""
        return inbox.status(self._open(), draft)

    def draft_history(self) -> list[dict]:
        return inbox.history(self._open())

    def decline_draft(self, draft: str, *, confirm: str, confirm_as_person: bool = False) -> Path:
        return inbox.decline(self._open(), draft, confirm, confirm_as_person)

    def review_draft(self, draft: str) -> dict:
        return inbox.show(self._open(), draft)

    def apply_draft(self, draft: str, *, confirm: str, confirm_as_person: bool = False) -> Path:
        return inbox.apply(self._open(), draft, confirm, confirm_as_person)

    def capture_off(self) -> dict:
        return session.turn_off(self._open())

    def get(self, rid: str, *, resolve: bool = False, fresh: bool = False,
            read_budget: int = checks.DEFAULT_READ_BUDGET) -> Lookup:
        """With fresh=True require current evidence and resolve pointers."""
        return lookup(self._open(), rid, resolve=resolve, fresh=fresh, read_budget=read_budget)

    def recall_many(self, queries: list[str], *, subject: str | None = None, match: str = "any",
                    resolve: bool = False, token_budget: int = recall.DEFAULT_TOKEN_BUDGET,
                    read_budget: int = checks.DEFAULT_READ_BUDGET) -> list[RecallResult]:
        """Search multiple queries in order with shared read and token budgets."""
        return recall.recall_many(self._open(), queries, resolve_pointers=resolve, subject=subject,
                                  match=match, token_budget=token_budget, read_budget=read_budget)

    def recall(self, query: str = "", *, subject: str | None = None, match: str = "any",
               resolve: bool = False, token_budget: int = recall.DEFAULT_TOKEN_BUDGET,
               read_budget: int = checks.DEFAULT_READ_BUDGET) -> RecallResult:
        """Search any or all words, optionally within a subject subtree."""
        return recall.recall(self._open(), query, resolve_pointers=resolve, subject=subject,
                             match=match, token_budget=token_budget, read_budget=read_budget)

    def hot(self) -> hotset.HotLoad:
        return hotset.load(self._open())

    def why(self, rid: str, *, read_budget: int = checks.DEFAULT_READ_BUDGET) -> dict:
        return history.why(self._open(), rid, read_budget=read_budget)

    def whatif(self, rid: str) -> dict:
        """Forecast stale and flagged record IDs without changing the store."""
        from .dependencies import whatif

        return whatif(self._open(), rid)

    def history(self, rid: str | None = None, *, valid_at: str | None = None,
                believed_at: str | None = None) -> dict:
        return history.history(self._open(), rid, valid_at, believed_at)

    def check(self, *, since: str | None = None) -> checking.CheckAll | checking.DiffReport:
        store = self._open()
        if since is not None:
            return checking.check_since(store, since)
        return checking.check_all(store, remote_sources=self.remote is not None)

    def impact(self, base: str, head: str = "HEAD") -> checking.DiffReport:
        return checking.diff_spans(self._open(), base, head)

    def renew(self, *ids: str) -> dict:
        """Re-read selected ids, or all active records when called with no ids."""
        return self._open().renew(ids or None)

    def plan(self, curator: str, *, budget_tokens: int | None = None,
             confirm_as_person: bool = False) -> dict:
        return curate.plan(self._open(), curator, budget_tokens, confirm_as_person)

    def curate(self, curator: str, *, proposals: list[dict] | None = None, model: str | None = None,
               budget_tokens: int | None = None, confirm_as_person: bool = False) -> curate.CurateResult:
        """Run a curator and gate proposed changes. No record is changed."""
        return curate.curate(self._open(), curator, proposals=proposals, model=model,
                             budget_tokens=budget_tokens, confirm_as_person=confirm_as_person)

    def propose(self, proposal: dict) -> curate.CurateResult:
        """Gate a single proposal against the base digest returned by get."""
        if not isinstance(proposal, dict):
            raise ValueError("expected a proposal object")
        return curate.write_request_run(self._open(), "propose", proposal)

    def retract(self, rid: str, *, kind: str, reason: str | None = None,
                evidence: list[dict] | None = None) -> curate.CurateResult:
        """Propose withdrawal or retraction. Review and apply remain separate."""
        return curate.retract(self._open(), rid, kind, reason=reason, evidence=evidence)

    def review(self, run: str, *, fmt: str = "diff") -> str | dict:
        if fmt == "html":
            from .review_html import render

            return render(self._open(), run)
        if fmt not in ("json", "text", "diff"):
            raise ValueError("review format must be json, text, diff or html")
        return review.show(self._open(), run, fmt=fmt)

    def decide(self, run: str, *, accept=(), reject=(), acknowledge=(), resolve=None,
               statements=None, successors=None, confirm_successors=(), confirm_as_person=False) -> dict:
        return review.decide(self._open(), run, accept=accept, reject=reject, acknowledge=acknowledge,
                             resolve=resolve, statements=statements, successors=successors,
                             confirm_successors=confirm_successors, confirm_as_person=confirm_as_person)

    def apply(self, run: str, *, confirm: str) -> review.ApplyResult:
        """Apply an earlier decision by its exact review digest, re-running the gate."""
        return review.apply(self._open(), run, confirm)

    def get_config(self) -> dict:
        """Effective configuration only. Pending requests are never effective."""
        return config.effective(self._open().config)

    def pending_config(self) -> list[dict]:
        return list(self._open().config.get("pending", []))

    def request_config(self, key: str, value) -> dict:
        return self._open().config_change(key, value)

    def confirm_config(self, request_id: str, *, confirm_as_person: bool = False) -> dict:
        return self._open().config_confirm(request_id, confirm_as_person)

    def request_registry_approval(self) -> dict:
        return self._open().registry_approve()

    def attest(self, rid: str, *, confirm_as_person: bool = False) -> dict:
        return self._open().attest(rid, confirm_as_person)

    def doctor(self) -> Report:
        return self._open().doctor()

    def lint(self) -> Report:
        return self._open().lint()

    def export(self, out: str | Path | None = None) -> bytes:
        return self._open().export(out)

    def preview_restore(self, bundle: bytes | str | Path | dict) -> dict:
        return self._open().preview_restore(bundle)

    def restore(self, bundle: bytes | str | Path | dict, *, confirm_as_person: bool = False,
                expect: str | None = None):
        return self._open().restore(bundle, confirm_as_person=confirm_as_person, expect=expect)

    def erase(self, rid: str, *, confirm_as_person: bool = False, block_recapture: bool = False,
              key_unverified: bool = False):
        return self._open().erase(rid, confirm_as_person=confirm_as_person, block_recapture=block_recapture,
                                  key_unverified=key_unverified)

    def scrub(self, ids: list[str], *, confirm_as_person: bool = False, rewrite_history: bool = False):
        return self._open().scrub(ids, confirm_as_person=confirm_as_person, rewrite_history=rewrite_history)
