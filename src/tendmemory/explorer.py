"""Read-only, local projections for the memory explorer.

Each request reloads the effective configuration. The browser gets an
allowlist of fields, never sidecar content, raw files or a source root.
"""
from __future__ import annotations

from collections import Counter
import os

from . import authority, checks, config, history, inbox, proposals, reader, selectors
from .eligibility import deadline
from .credentials import credential_findings, find_credentials
from .recall import pointer_instruction
from .recordfile import RecordFileError, split_record_file
from .schema import record_errors
from .store import RECORD_DIRS, Store, StoreError, _ts, refuses_unfinished_restore, unsafe_id, valid_id
from .textsafe import visible


class RecordUnavailable(StoreError):
    """Identical response for unknown, invalid and withheld ids."""


class _ExplorerStore(Store):
    """Constrain the kernel's reads, including recursive parent lookups."""

    def __init__(self, store):
        super().__init__(store.root, clock=store.clock, runtime=store.runtime)
        if not self.config["modules"]["ui"]:
            raise StoreError("the ui module is off")
        self.local = super().source_root(remote_sources=False)

    def source_root(self, remote_sources=True):
        # The authority verifier also uses this root.
        return self.local

    def _queue_below_profile(self, rid):
        # Preserve the label but skip the derived queue write.
        pass

    def _read_record_parts(self, path, memo=None):
        # The base text reader checks for an ordinary file under the store.
        # Reuse the same parse for withholding and eligibility.
        text = super()._read_record_text(path, memo)
        record, body = split_record_file(text)
        # Refuse before eligibility would try to unlock the sidecar.
        if record.get("sensitive") or record.get("status") == "erased":
            raise RecordFileError("withheld")
        return text, record, body

    def _read_record_text(self, path, memo=None):
        return self._read_record_parts(path, memo)[0]

    def iter_record_files(self, dirs=RECORD_DIRS):
        # History reads include retired records, outside default eligibility.
        for directory, path in super().iter_record_files(dirs):
            if not valid_id(path.stem) or unsafe_id(path.stem):
                continue
            try:
                _, record, _ = self._read_record_parts(path)
            except (RecordFileError, OSError, UnicodeDecodeError):
                continue
            if not record_errors(record, "minimal", authority=False) and not credential_findings(record):
                yield directory, path


def _preview(root, source, read):
    ref, selector = source["ref"], source["select"]
    if not reader.is_local_ref(ref) or selector["kind"] == "whole" or root.link_problem(ref):
        return None
    # Use the exact bytes compared below, never a second fetch.
    result = selectors.select(read.text, selector, ref)
    if not result.ok or find_credentials(result.span):
        return None
    return visible(result.span)


def _sources(record, root, context):
    """Check every comparable source without writing a checks file."""
    classes = authority.source_classes(record, context)
    sources, outcomes = [], []
    checkable = {i for i, _ in checks.checkable_sources(record)}
    for i, source in enumerate(record["sources"]):
        ref = source["ref"]
        item = {"ref": visible(ref), "quote": visible(source["quote"]) if source.get("quote") else None,
                "authority": authority.weakest([classes[i], source.get("authority", classes[i])]),
                "selector": (source.get("select") or {}).get("kind"),
                "state": None, "reason": None, "current": None, "truncated": False}
        if i in checkable:
            read = root.read(ref, record.get("subject"))
            outcome = checks.compare(source, read)
            outcomes.append(outcome)
            item.update(state=outcome.outcome, reason=visible(outcome.reason) if outcome.reason else None)
            if outcome.outcome == checks.CHANGED:
                current = _preview(root, source, read)
                if current and len(current) > 2000:
                    current, item["truncated"] = current[:1999] + "…", True
                item["current"] = current
        sources.append(item)
    if not outcomes:
        return sources, checks.UNVERIFIABLE, "no source the kernel can read and compare"
    reason = "; ".join(visible(o.reason) for o in outcomes if o.reason)
    return sources, checks.combine(outcomes), reason or None


def _summary(found, root, context, today):
    record = found.record
    sources, state, reason = _sources(record, root, context)
    return {
        "id": record["id"], "subject": visible(record["subject"]), "claim": visible(record["claim"]),
        "state": state, "reason": reason, "sources": sources, "authority": found.authority,
        "due": (record.get("review") or {}).get("next_review"), "deadline": deadline(record, today),
        "hot": bool((record.get("retrieval") or {}).get("hot")),
        "mode": record["mode"], "type": record.get("type", "semantic"),
        "pointer": visible(pointer_instruction(record["pointer"])) if record["mode"] == "pointer" else None,
        "entities": [visible(e) for e in record.get("entities", [])],
        "recorded_at": record.get("recorded_at"), "valid_from": record.get("valid_from"),
        "labels": found.labels, "stance": record.get("stance"),
    }


class _Public:
    """The records the explorer shows, judged one at a time as they are asked
    for: the same answer as snapshot's, without reading the whole store."""

    def __init__(self, view):
        self.view, self.judged = view, {}

    def __contains__(self, rid):
        if rid not in self.judged:
            self.judged[rid] = self._judge(rid)
        return self.judged[rid]

    def _judge(self, rid):
        if not isinstance(rid, str) or not valid_id(rid) or unsafe_id(rid):
            return False
        paths = [p for p in (self.view.root / d / (rid + ".md") for d in RECORD_DIRS) if os.path.lexists(p)]
        if len(paths) != 1:
            return False
        found = self.view.eligible(rid, paths[0])
        return found.eligible and not credential_findings(found.record)


def _run_reviews(view, run, public):
    """(record id, row) for each undecided item of a run whose record, cited
    records and survivor are all in `public`. Identifiers and actions only,
    never stored proposal text.

    The evidence panel independently checks current local sources. Proposal
    text and decisions go through the terminal, the static review document,
    or the signed-in page of `ui --approve` (ui.py), never the snapshot.
    """
    if not proposals.RUN_RE.fullmatch(run) or not view._is_plain_file(view.root / "proposals" / run / "proposals.json"):
        return
    try:
        if any(not view._is_plain_file(p) for _, p in proposals.decision_files(view, run)):
            return
        data = proposals.load_run(view, run)
    except (OSError, ValueError):
        return
    decided = proposals.decided(view, run, data)
    for item in data["items"]:
        rid = item["target"]
        if item["id"] in decided or not proposals.ITEM_RE.fullmatch(item["id"]) or rid not in public:
            continue
        if any(c["id"] not in public for c in item.get("cites", [])):
            continue
        if item.get("survivor", rid) not in public:
            continue
        if item["action"] == "flag" and proposals.flag_state(view, run, item, attempts={})[0] == "closed":
            continue
        yield rid, {"run": run, "id": item["id"], "action": item["action"],
                    **({"report": True} if "report_for" in item else {})}


def _pending_reviews(view, records):
    queue = {r["id"]: [] for r in records}
    for run in proposals.iter_runs(view):
        for rid, row in _run_reviews(view, run, queue):
            queue[rid].append(row)
    for record in records:
        record["reviews"] = queue[record["id"]]


@refuses_unfinished_restore
def listed(store: Store, run: str, item: str) -> bool:
    """Whether snapshot lists this pending item. Reads its run and the
    records it names, and no other."""
    view = _ExplorerStore(store)
    return any(row["id"] == item for _, row in _run_reviews(view, run, _Public(view)))


@refuses_unfinished_restore
def snapshot(store: Store) -> dict:
    """Eligible records and live local checks, with no persistent changes."""
    view = _ExplorerStore(store)
    cfg = view.config
    judged = view.judge_record_files(include_sensitive=False)
    counts = Counter(rid for rid, _ in judged)
    context = view._authority()
    today = view.today()
    # Intersect explicit links with the final projection. An assumption
    # may name a private, expired or missing record. Never reveal that ID
    # or count it as a connection in the browser.
    public = {rid: found for rid, found in judged
              if counts[rid] == 1 and found.eligible and not credential_findings(found.record)}
    records = []
    for rid, found in public.items():
        summary = _summary(found, view.local, context, today)
        summary["parents"] = [pid for pid in found.record.get("derived_from", [])
                              if pid != rid and pid in public]
        summary["assumptions"] = []
        if cfg["modules"].get("dependencies"):
            summary["assumptions"] = [edge["record"] for edge in found.record.get("depends_on", [])
                                      if edge.get("record") != rid and edge.get("record") in public]
        records.append(summary)
    _pending_reviews(view, records)
    # pending() yields validated filenames, even for sealed drafts. Never
    # open a draft or run inbox.show (which locks the store) in this view.
    try:
        drafts = inbox.pending(view)
    except (StoreError, OSError, ValueError):
        drafts = None  # distinguish an unavailable inbox from an empty one
    return {
        "scope": visible("{level}/{name}".format(**cfg["scope"])), "profile": cfg["profile"],
        "inbox": drafts,
        "checked_at": _ts(view.clock()), "records": records, "omitted": len(judged) - len(records),
        "config": {"writers": cfg["writers"], "import_mode": cfg["import"]["mode"],
                   "subject_rules_approved": bool(cfg.get(config.SUBJECT_KEY)),
                   "source_root_configured": bool(cfg.get("source_root")),
                   "modules": cfg["modules"], "provided": list(config.PROVIDED),
                   "protections_off": config.protections_off(cfg), "risks_on": config.risks_on(cfg),
                   "pending": len(cfg.get("pending", [])), "spec_version": cfg.get("spec_version")},
    }


@refuses_unfinished_restore
def timeline(store: Store, rid: str) -> dict:
    """The requested current record and its non-sensitive history, oldest first."""
    view = _ExplorerStore(store)
    if not valid_id(rid) or unsafe_id(rid):
        raise RecordUnavailable("record unavailable")
    paths = [view.root / d / (rid + ".md") for d in RECORD_DIRS]
    matches = [p for p in paths if p.is_file()]
    if len(matches) != 1:
        raise RecordUnavailable("record unavailable")
    found = view.eligible(rid, matches[0])
    if not found.eligible or credential_findings(found.record):
        raise RecordUnavailable("record unavailable")
    result = history.history(view, rid)
    records = [{k: visible(v) if isinstance(v, str) else v for k, v in row.items()}
               for row in result["records"] if row.get("claim") is not None]
    return {"notice": result["notice"], "records": records}
