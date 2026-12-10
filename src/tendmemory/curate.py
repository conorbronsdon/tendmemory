"""Curator passes: select, propose, gate (DESIGN section 5, Curate; section 12).

    select -> verify -> propose -> gate -> review -> apply -> measure
     kernel   curator   curator   kernel   person    kernel   kernel

A pass writes `proposals/<run>/` and a pass receipt, and nothing else: no
record changes (invariant 5). The kernel makes no model calls. A curator that
needs a model (`rot`, `contradiction`) is run by the runtime: `plan()` gives it
the prompt and the kernel's selection, and `curate(..., proposals=...)` takes
what it proposes through the same gate as the kernel's own proposals. The
`lint` curator, and `rot`'s digest comparisons, are the kernel's own.

Each pass receipt names the curator, the digest of the prompt the kernel
issues for it, the runtime, and the model the runtime reports, labelled
unverified (DESIGN test 35).
"""
from __future__ import annotations

import functools
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from . import config as cfg
from . import gate as gt
from . import selectors as sel
from .checks import CHANGED, ChecksFile, checkable_sources
from .proposals import (
    GONE, ITEM_RE, bind_flag, decided, digest, file_digest, flag_record_ids, iter_runs, load_decisions, load_run,
    material_of,
    needs_recheck, open_flags, plain_file, record_digest, write_json,
)
from .recordfile import RecordFileError, read_text, split_record_file
from .spans import span_digest
from .store import RESET_SUBJECT, refuses_unfinished_restore

CURATORS = ("lint", "rot", "contradiction")
PROMPT_DIR = Path(__file__).resolve().parent / "curators"
_CONS = {"high": 3, "medium": 2, "low": 1}
_VOL = {"fast": 3, "slow": 2, "static": 1}


def prompt_text(curator: str) -> str:
    return (PROMPT_DIR / ("%s.md" % curator)).read_bytes().decode("utf-8")


def prompt_digest(curator: str) -> str:
    """The digest of the prompt the kernel issues, computed by the kernel."""
    return hashlib.sha256((PROMPT_DIR / ("%s.md" % curator)).read_bytes()).hexdigest()


def _store_error(msg):
    from .store import StoreError

    return StoreError(msg)


def _check_curator(store, curator: str) -> None:
    if curator not in CURATORS:
        if curator in cfg.CURATORS:
            raise _store_error("the %s curator is not provided by this version" % curator)
        raise _store_error("unknown curator %r: one of %s" % (curator, ", ".join(CURATORS)))
    if curator in cfg.CURATORS and not cfg.curator_enabled(store.config, curator):
        raise _store_error("the %s curator is off: turn it on with `tendmem config set curators.%s on` "
                           "(it runs in the extra-curators module)" % (curator, curator))


# ------------------------------------------------------------ selection


def _active(store):
    """(id, record, body, sha256 of the text read) for every active, readable,
    non-sensitive record."""
    from .store import ACTIVE_DIRS, unsafe_id, valid_id

    for _, p in store.iter_record_files(ACTIVE_DIRS):
        if not valid_id(p.stem) or unsafe_id(p.stem) or not plain_file(store, p):
            continue
        try:
            text = read_text(p)
            record, body = split_record_file(text)
        except (OSError, UnicodeDecodeError, RecordFileError):
            continue
        if isinstance(record, dict) and record.get("status") == "active" and record.get("id") == p.stem \
                and not record.get("sensitive"):
            # The digest of the text just read: what the plan shows is what it binds.
            yield p.stem, record, body, hashlib.sha256(text.encode("utf-8")).hexdigest()


def _d(value):
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def priority(record: dict, queued: bool, today: date) -> tuple:
    """Where a pass spends its budget first (DESIGN section 5, Select): a
    changed span digest, then consequence, volatility, a review date that has
    arrived, an invalidation date that has arrived, and time since the record
    was last verified. The record type is not an input."""
    review = record.get("review") if isinstance(record.get("review"), dict) else {}
    nr = _d(review.get("next_review"))
    due = nr is not None and nr <= today
    reached = any(isinstance(c, dict) and c.get("kind") == "date_reached" and (_d(c.get("date")) or today) <= today
                  for c in record.get("invalidated_if") or [])
    last = review.get("last_verified") if isinstance(review.get("last_verified"), dict) else {}
    since = _d(str(last.get("at", ""))[:10]) or _d(str(record.get("recorded_at", ""))[:10]) or today
    return (0 if queued else 1, -_CONS.get(review.get("consequence"), 1), -_VOL.get(review.get("volatility"), 2),
            0 if due else 1, 0 if reached else 1, -(today - since).days, record.get("id", ""))


def _tokens(obj) -> int:
    return math.ceil(len(json.dumps(obj, ensure_ascii=False, default=str)) / 4)


def _read_sources(store, record):
    """What the kernel reads now for each checkable source."""
    root = store.source_root()
    out = []
    for i, s in checkable_sources(record):
        entry = {"source": i, "ref": s["ref"], "select": s["select"], "stored_sha256": s["sha256"]}
        read = root.read(s["ref"])
        if not read.ok:
            entry.update(outcome="failed", reason=read.reason)
        else:
            selection = sel.select(read.text, s["select"], s["ref"])
            if selection.status == sel.INVALID:
                entry.update(outcome="failed", reason="selector cannot run: %s" % selection.reason)
            elif not selection.ok:
                entry.update(outcome="no_match", reason=selection.reason)
            else:
                now = span_digest(selection.span)
                entry.update(outcome="verified" if now == s["sha256"] else "changed", span=selection.span,
                             sha256=now)
        out.append(entry)
    return out


@refuses_unfinished_restore
def select(store, curator: str, budget_tokens=None) -> dict:
    """The kernel's selection for one pass, inside the pass budget. Reads
    sources for `rot`; writes nothing."""
    budget = cfg.curation(store.config)
    tokens = budget["tokens"] if budget_tokens is None else max(0, int(budget_tokens))
    today = store.today()
    queue = ChecksFile(store.root).queue
    rechecks = []
    if curator == "contradiction":
        # Curators never select a sensitive record: its text would reach
        # the model-facing plan and its digest a committed inputs.json.
        pool = [(rid, found.record, found.body, found.sha256) for rid, found in store.iter_eligible()
                if "sensitive" not in found.labels and not found.record.get("sensitive")]
    else:
        pool = list(_active(store))
    # A flag that needs a recheck puts its records into this pass ahead of
    # the budget, but within at most half the record cap (at least one), so
    # rechecks never crowd out ordinary curation (choice 87). After
    # MAX_FORCED_ATTEMPTS it escalates to a person and is not forced again.
    limit = max(1, budget["records"] // 2)
    forced = []
    # Every record in the pool is active (in records/ or review/), so the
    # directory given for it only has to be one of ACTIVE_DIRS.
    snapshot = {r[0]: ("records", r[1], r[3]) for r in pool}
    hidden = set()
    for r in needs_recheck(store, curator, snapshot):
        # A sensitive record a flag binds is never forced or named (choice
        # 72), so a flag that binds one cannot be reported gone by a pass.
        hidden |= _sensitive_outside(store, r["records"], snapshot)
        forced += [rid for rid in r["records"] if rid not in forced and rid not in hidden][
            :max(0, limit - len(forced))]
        r["forced"] = [rid for rid in r["records"] if rid in forced]
        if r["forced"]:
            rechecks.append(r)
    reserved = {rid for r in rechecks for rid in r["records"]}
    # Forced records come from the same snapshot as the pool: eligible ones
    # for contradiction, active ones for rot, each read once (choice 90).
    active = {r[0]: r for r in pool}
    rest = [r for r in pool if r[0] not in reserved]
    rest.sort(key=lambda r: priority(r[1], r[0] in queue, today))
    pool = [active[rid] for rid in forced if rid in active] + rest
    selected, not_reached, renewable = [], [], []
    reads = used = 0
    stopped = False
    for rid, record, body, sha in pool:
        # One read per record: the digests come from the object the plan shows.
        if rid in forced:
            entry = {"id": rid, "base_sha256": sha, "material": material_of(record),
                     "record": record, "body": body, "recheck": True}
            if curator == "rot":
                entry["reads"] = _read_sources(store, record)
                reads += len(checkable_sources(record))
            used += _tokens(entry) if curator != "lint" else 0
            selected.append(entry)
            continue
        if stopped or (curator != "lint" and len(selected) >= budget["records"]):
            not_reached.append(rid)
            stopped = True
            continue
        cost = len(checkable_sources(record)) if curator == "rot" else 0
        if reads + cost > budget["source_reads"]:
            not_reached.append(rid)
            stopped = True
            continue
        entry = {"id": rid, "base_sha256": sha, "material": material_of(record),
                 "record": record, "body": body}
        if curator == "rot":
            entry["reads"] = _read_sources(store, record)
        size = _tokens(entry) if curator != "lint" else 0
        if used + size > tokens:
            not_reached.append(rid)
            stopped = True
            continue
        reads += cost
        used += size
        selected.append(entry)
        if curator == "rot":
            sources = record.get("sources") or []
            if entry["reads"] and len(entry["reads"]) == len(sources) and all(
                    r["outcome"] == "verified" for r in entry["reads"]):
                renewable.append(rid)
    return {"selected": selected, "not_reached": not_reached, "renewable": renewable, "reads": reads,
            "tokens": used, "budget": dict(budget, tokens=tokens), "rechecks": rechecks,
            "rechecks_shown": [dict(r, records=[rid for rid in r["records"] if rid not in hidden])
                               for r in rechecks]}


def check_budget(store, budget_tokens, confirm_as_person=False) -> None:
    """A pass budget above the configured cap loosens it, which needs a
    person, as any loosening does."""
    from .person import require_person

    if budget_tokens is None:
        return
    if isinstance(budget_tokens, bool) or not isinstance(budget_tokens, int) or budget_tokens < 0:
        raise _store_error("--budget is a whole number of tokens")
    cap = cfg.curation(store.config)["tokens"]
    if budget_tokens > cap:
        require_person(confirm_as_person, "budget",
                       "A pass budget of %d tokens, above curation.tokens (%d)" % (budget_tokens, cap))


def _plan_id(curator: str, chosen: dict) -> str:
    """What a plan showed: each selected record's material digest. A gone
    report carries it, so the kernel can tell whether the records changed
    between the plan the curator read and the pass it submits."""
    return digest({"curator": curator, "selected": [[e["id"], e["material"]] for e in chosen["selected"]]})


def _offline(fn):
    """A curator pass reads offline, as lint does (choice 101): every read
    it makes, the verifier's included, goes through one root with no remote
    reader, so a remote source reads as not requested."""
    @functools.wraps(fn)
    def wrapper(store, *args, **kwargs):
        previous = store._shared_root
        store._shared_root = store.source_root(remote_sources=False)
        try:
            return fn(store, *args, **kwargs)
        finally:
            store._shared_root = previous
    return wrapper


@_offline
@refuses_unfinished_restore
def plan(store, curator: str, budget_tokens=None, confirm_as_person=False) -> dict:
    """What a runtime's model needs for a pass: the prompt, its digest, and
    the kernel's selection with what the kernel read. Read-only. Refuses a
    store mid-restore, and a plan a restore ran during."""
    _check_curator(store, curator)
    check_budget(store, budget_tokens, confirm_as_person)
    chosen = select(store, curator, budget_tokens)
    return {"curator": curator, "prompt": prompt_text(curator), "prompt_sha256": prompt_digest(curator),
            "selection": chosen["selected"], "not_reached": chosen["not_reached"],
            "renewable": chosen["renewable"], "reads": chosen["reads"], "budget": chosen["budget"],
            "flag_only": measure(store)["flag_only"], "rechecks": chosen["rechecks_shown"],
            "plan_id": _plan_id(curator, chosen)}


def _sensitive_outside(store, ids, pool) -> set:
    """The sensitive records among `ids`. A record in the pool is not
    sensitive and is not read again; one outside it is."""
    from .proposals import _record

    return {rid for rid in ids if rid not in pool and (_record(store, rid)[1] or {}).get("sensitive")}


# ------------------------------------------------------------ kernel proposals


def _rot_proposals(store, chosen) -> list:
    out = []
    for entry in chosen["selected"]:
        rid, base = entry["id"], entry["base_sha256"]
        for r in entry.get("reads") or []:
            n = r["source"] + 1
            if r["outcome"] == "changed":
                ev = {"ref": r["ref"], "select": r["select"], "sha256": r["sha256"]}
                if len(r["span"]) <= 500:
                    ev["quote"] = r["span"]
                out.append({"action": "flag", "target": rid, "base_sha256": base, "evidence": [ev],
                            "reasoning": "The selected span of source %d differs from its stored digest." % n})
            elif r["outcome"] == "no_match":
                out.append({"action": "flag", "target": rid, "base_sha256": base,
                            "cites": [{"id": rid, "sha256": base}],
                            "reasoning": "Source %d: the selector no longer matches exactly once (%s)."
                                         % (n, r["reason"])})
    return out


_FILE_MSG = re.compile(r"^(records|review)/(?P<id>[a-z0-9][a-z0-9-]*)\.md: (?P<msg>.+)$")
_DUP_MSG = re.compile(r"^\d+ active records share one subject in scope [^:]+: (?P<ids>.+)$")


def _lint_proposals(store) -> list:
    """Store.lint() findings about active records, as flags about the store."""
    report = store.lint()
    out = []
    for msg in report.errors + report.warnings:
        dup = _DUP_MSG.match(msg)
        if dup:
            ids = [i.strip() for i in dup.group("ids").split(",")]
            digests = [record_digest(store, i) for i in ids]
            if all(digests):
                out.append({"action": "flag", "target": ids[0], "base_sha256": digests[0],
                            "cites": [{"id": i, "sha256": d} for i, d in zip(ids, digests)],
                            "reasoning": msg})
            continue
        m = _FILE_MSG.match(msg)
        if m:
            rid = m.group("id")
            d = record_digest(store, rid)
            if d:
                out.append({"action": "flag", "target": rid, "base_sha256": d,
                            "cites": [{"id": rid, "sha256": d}], "reasoning": msg})
    return out


def _flag_key(item: dict) -> str:
    return digest({"target": item.get("target"), "reasoning": item.get("reasoning"),
                   "cites": item.get("cites"),
                   "evidence": sorted(e.get("sha256") or e.get("ref") for e in item.get("evidence") or [])})


# ------------------------------------------------------------ the pass


@dataclass
class CurateResult:
    run: str
    items: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    receipt: Path | None = None
    renewable: list = field(default_factory=list)
    not_reached: list = field(default_factory=list)
    flag_only: bool = False
    rechecks: list = field(default_factory=list)


def _new_run(store, curator: str) -> str:
    from .store import _rand

    while True:
        run = "%s-%s-%s" % (store.clock().strftime("%Y%m%dT%H%M%SZ"), curator, _rand(6))
        if not (store.root / "proposals" / run).exists():
            return run


@_offline
def curate(store, curator: str, proposals=None, model=None, budget_tokens=None,
           confirm_as_person=False, gone=None, plan_id=None) -> CurateResult:
    """One pass. Writes proposals/<run>/ and a pass receipt, and commits."""
    _check_curator(store, curator)
    check_budget(store, budget_tokens, confirm_as_person)
    if proposals is not None and (not isinstance(proposals, list) or curator == "lint"):
        raise _store_error("proposals are a JSON list" if curator != "lint"
                           else "the lint curator is the kernel's own and takes no proposals")
    if model is not None and (not isinstance(model, str) or not model.strip() or len(model) > 200):
        raise _store_error("--model is the model name the runtime reports")
    # The capture-off marker stops curator writes as it stops capture.
    from .session import require_capture_on

    require_capture_on(store)
    with store._lock():
        store._require_receipted_config()
        # Every read of this pass is guarded like Store.load: refused mid-restore,
        # and refused at the end if a restore ran while it read.
        epoch = store._read_begin()
        chosen = select(store, curator, budget_tokens)
        planned = {e["id"]: e["material"] for e in chosen["selected"]}
        gone = list(gone or [])
        if gone:
            if not isinstance(plan_id, str) or not plan_id:
                raise _store_error("a gone report carries the plan id of the `curate --plan` the curator read "
                                   "(--plan-id)")
            if plan_id != _plan_id(curator, chosen):
                raise _store_error("the selected records changed since the plan, or the plan id is not this "
                                   "pass's: run `curate --plan` again and read them before reporting a conflict gone")
        due = {r["flag"]: r["records"] for r in chosen["rechecks"]}
        for ref in gone:
            if ref not in due:
                raise _store_error("%s is not a flag this pass must recheck (see `curate --plan`)" % (ref,))
            # Every record it binds must be one this pass selected (and so
            # read), not only one it forced.
            missing = [rid for rid in due[ref] if rid not in planned]
            if missing:
                raise _store_error("%s: a conflict can be reported gone only by a pass that selected every record "
                                   "it binds; this pass did not" % (ref,))
        state = measure(store)
        if curator == "rot":
            kernel = _rot_proposals(store, chosen)
        elif curator == "lint":
            kernel = _lint_proposals(store)
        else:
            kernel = []
        selection = None if curator == "lint" else {e["id"] for e in chosen["selected"]}
        ctx = gt.GateContext.for_curate(store, curator, selection=None, flag_only=state["flag_only"])
        rctx = gt.GateContext.for_curate(store, curator, selection=selection, flag_only=state["flag_only"])
        rctx.memory = ctx.memory
        cap = cfg.curation(store.config)["proposals"]
        already = {_flag_key(item) for flags in open_flags(store).values() for _, item in flags}
        items, rejected, skipped = [], [], 0
        for origin, batch, c in (("kernel", kernel, ctx), ("runtime", proposals or [], rctx)):
            for n, p in enumerate(batch, 1):
                summary = {"origin": origin, "index": n,
                           "action": p.get("action") if isinstance(p, dict) and isinstance(p.get("action"), str) else None,
                           "target": p.get("target") if isinstance(p, dict) and isinstance(p.get("target"), str) else None}
                result = gt.check(store, p, c)
                if result.outcome == gt.REJECT:
                    rejected.append(dict(summary, reasons=result.reasons))
                    continue
                item = result.item
                if item["action"] == "flag" and _flag_key(item) in already:
                    skipped += 1
                    continue
                if len(items) >= cap:
                    rejected.append(dict(summary, reasons=["over the pass cap of %d proposals" % cap]))
                    continue
                item.pop("id", None)
                item = {"id": "%s-%03d" % (curator, len(items) + 1), **item}
                if result.outcome == gt.FLAG:
                    item["gate"] = result.reasons
                    if isinstance(item.get("original"), dict):
                        item["original"]["id"] = item["id"]
                item["origin"] = origin
                if item["action"] == "flag":
                    item["bound"] = bind_flag(store, item)
                already.add(_flag_key(item)) if item["action"] == "flag" else None
                items.append(item)
        rechecks = []
        for ref, ids in due.items():
            # The pass must re-raise the flag, propose a change to one of
            # its records, or record that the conflict is gone.
            raised = [i["id"] for i in items if i["action"] == "flag" and set(flag_record_ids(i)) >= set(ids)]
            proposed = [i["id"] for i in items if i["action"] not in ("flag", GONE) and i["target"] in ids]
            if raised:
                rechecks.append({"flag": ref, "outcome": "re-raised", "items": raised})
            elif proposed:
                rechecks.append({"flag": ref, "outcome": "proposed", "items": proposed})
            elif ref in gone:
                # The curator's word is a review item, never a settlement:
                # the label stays until a person accepts it (choice 87).
                flag_target = ids[0]
                item = {"id": "%s-%03d" % (curator, len(items) + 1), "action": GONE, "target": flag_target,
                        "recheck_of": ref, "records": list(ids), "origin": "runtime", "held_for_person": True,
                        "bound": [{"id": rid, "material": planned[rid]} for rid in ids],
                        "review_tier": 2,
                        "reasoning": "The curator reports that this conflict no longer holds."}
                items.append(item)
                rechecks.append({"flag": ref, "outcome": "gone-for-review", "items": [item["id"]]})
            else:
                rechecks.append({"flag": ref, "outcome": "pending", "items": []})
        store._read_end(epoch)
        run = _new_run(store, curator)
        rdir = store.root / "proposals" / run
        inputs = {"run": run, "curator": curator, "prompt_sha256": prompt_digest(curator),
                  "selected": [{"id": e["id"], "base_sha256": e["base_sha256"]} for e in chosen["selected"]],
                  "not_reached": chosen["not_reached"], "renewable": chosen["renewable"],
                  "reads": chosen["reads"], "tokens": chosen["tokens"], "budget": chosen["budget"],
                  "flag_only": state["flag_only"]}
        write_json(rdir / "inputs.json", inputs)
        write_json(rdir / "proposals.json", {"run": run, "curator": curator, "items": items, "rejected": rejected,
                                             "rechecks": rechecks})
        files = [rdir / "inputs.json", rdir / "proposals.json"]
        counts = {"selected": len(chosen["selected"]), "not_reached": len(chosen["not_reached"]),
                  "reads": chosen["reads"], "proposed": len(kernel) + len(proposals or []),
                  "kept": len(items), "flags": sum(1 for i in items if i["action"] == "flag"),
                  "rejected": len(rejected), "already_open": skipped,
                  "rechecks_pending": sum(1 for r in rechecks if r["outcome"] == "pending")}
        receipt = _receipt(store, {
            "kind": "pass", "run": run, "curator": curator, "prompt": "curators/%s.md" % curator,
            "prompt_sha256": prompt_digest(curator), "runtime": store.runtime,
            "model": ({"name": model, "reported_by": "runtime", "verified": False} if model else None),
            "counts": counts, "flag_only": state["flag_only"],
            "files": {p.relative_to(store.root).as_posix(): file_digest(p) for p in files},
        }, files, rdir)
        _commit(store, files + [receipt], "tendmem curate: %s run %s\n\nproposals: %d\nflags: %d\nrejected: %d"
                % (curator, run, len(items), counts["flags"], len(rejected)), rdir)
        return CurateResult(run, items, rejected, receipt, chosen["renewable"], chosen["not_reached"],
                            state["flag_only"], rechecks)


def _receipt(store, payload, files, made_dir=None):
    """Write a receipt; if that fails, take back the files the pass wrote."""
    import os
    import shutil

    try:
        return store._write_receipt(payload)
    except BaseException:
        for p in files:
            try:
                os.remove(p)
            except OSError:
                pass
        if made_dir is not None:
            shutil.rmtree(made_dir, ignore_errors=True)
        raise


def _commit(store, paths, message, made_dir=None) -> None:
    import os
    import shutil

    from .store import StoreError

    try:
        store._commit(paths, message)
    except StoreError:
        store._unstage(paths)
        for p in paths:
            try:
                os.remove(p)
            except OSError:
                pass
        if made_dir is not None:
            shutil.rmtree(made_dir, ignore_errors=True)
        raise


def write_request_run(store, curator: str, proposal: dict) -> CurateResult:
    """A run holding one proposal a person or agent asked for directly
    (`tendmem retract`). Not a curator pass: it has no prompt, and its
    receipt is a `proposal` receipt."""
    from .session import require_capture_on

    require_capture_on(store)
    with store._lock():
        store._require_receipted_config()
        epoch = store._read_begin()
        if callable(proposal):
            proposal = proposal()
        result = gt.check(store, proposal, gt.GateContext.for_curate(store, curator))
        if result.outcome == gt.REJECT:
            raise _store_error("refused by the gate: %s" % "; ".join(result.reasons))
        item = {"id": "%s-001" % curator, **{k: v for k, v in result.item.items() if k != "id"},
                "origin": "request"}
        if result.outcome == gt.FLAG:
            item["gate"] = result.reasons
            if isinstance(item.get("original"), dict):
                item["original"]["id"] = item["id"]
        store._read_end(epoch)
        run = _new_run(store, curator)
        rdir = store.root / "proposals" / run
        write_json(rdir / "proposals.json", {"run": run, "curator": curator, "items": [item], "rejected": []})
        files = [rdir / "proposals.json"]
        receipt = _receipt(store, {
            "kind": "proposal", "run": run, "curator": curator, "runtime": store.runtime,
            "files": {p.relative_to(store.root).as_posix(): file_digest(p) for p in files},
        }, files, rdir)
        _commit(store, files + [receipt], "tendmem %s: run %s\n\ntarget: %s" % (curator, run, item["target"]), rdir)
        return CurateResult(run, [item], [], receipt)


# ------------------------------------------------------------ measure


def _receipts(store):
    """Receipts the kernel audit counts (choice 66): one a hand commit or an
    edit produced, a reset included, counts for nothing here either."""
    out = []
    for _, data in store.counted_receipts()[0]:
        if isinstance(data, dict) and isinstance(data.get("seq"), int):
            out.append(data)
    return sorted(out, key=lambda d: d["seq"])


def _since_reset(store) -> list:
    receipts = _receipts(store)
    resets = [r["seq"] for r in receipts if r.get("kind") == "flag-only-reset"]
    after = resets[-1] if resets else 0
    return [r for r in receipts if r["seq"] > after]


@refuses_unfinished_restore
def pass_stats(store) -> list:
    """Per curator pass since the last flag-only reset: the proposals it kept
    that change something (flags are left out: acknowledging or resolving a
    flag earns the curator nothing), and how many a review accepted.
    Passes with no such proposal decided yet are left out."""
    out = []
    for r in _since_reset(store):
        if r.get("kind") != "pass" or not isinstance(r.get("run"), str):
            continue
        try:
            data = load_run(store, r["run"])
        except ValueError:
            continue
        done = decided(store, r["run"], data)
        items = [i for i in data["items"] if isinstance(i, dict) and i.get("action") not in ("flag", GONE)]
        if not items or not any(i.get("id") in done for i in items):
            continue
        accepted = sum(1 for i in items if done.get(i.get("id")) == "accepted")
        confirms = sum(1 for i in items if done.get(i.get("id")) == "accepted" and i.get("action") == "confirm")
        out.append({"run": r["run"], "curator": r.get("curator"), "items": len(items), "accepted": accepted,
                    "confirms": confirms})
    return out


@refuses_unfinished_restore
def measure(store) -> dict:
    """The accepted-proposal rate over the last three reviewed passes. Below
    the floor, the curator drops to flag-only mode. The mode is sticky: once
    a pass ran in it or a review recorded it, only a person's reset clears
    it, whatever is decided afterwards."""
    floor = cfg.curation(store.config)["accept_floor"]
    stats = pass_stats(store)
    last = stats[-3:]
    total = sum(s["items"] for s in last)
    rate = (sum(s["accepted"] for s in last) / total) if total else None
    accepted = sum(s["accepted"] for s in stats)
    below = len(last) == 3 and rate is not None and rate < floor
    sticky = any(r.get("kind") == "flag-only-on" or (r.get("kind") == "pass" and r.get("flag_only") is True)
                 for r in _since_reset(store))
    return {"passes": last, "rate": rate, "floor": floor, "below_floor": below, "sticky": sticky,
            "flag_only": below or sticky,
            "confirm_ratio": (sum(s["confirms"] for s in stats) / accepted) if accepted else None}


def reset_flag_only(store, confirm_as_person: bool) -> None:
    from .person import require_person

    with store._lock():
        store._require_receipted_config()
        require_person(confirm_as_person, "reset", "Resetting the curator's flag-only mode")
        receipt = store._write_receipt({"kind": "flag-only-reset", "by": store.config["principal"],
                                        "rate": measure(store)["rate"]})
        _commit(store, [receipt], RESET_SUBJECT)


# ------------------------------------------------------------ retract


def retract(store, rid: str, kind: str, reason=None, evidence=None) -> CurateResult:
    """`tendmem retract`: "forget this" as a proposal in its own run. A person
    reviews it and a separate apply writes it (DESIGN section 6). With no
    evidence it is held for the person whose request or knowledge is its
    evidence, which the review step adds as their statement."""
    if kind not in ("withdrawn", "never_true"):
        raise _store_error("a retract is --withdrawn or --never-true")
    default = ("Withdrawn at the principal's request." if kind == "withdrawn"
               else "Never true, as the evidence shows.")

    def proposal():
        # Read under the store lock and inside the restore guard.
        base = record_digest(store, rid)
        if base is None:
            raise _store_error("no record %s" % rid)
        return {"action": "retract", "target": rid, "base_sha256": base, "kind": kind,
                "reason": reason or default, "evidence": list(evidence or [])}

    return write_request_run(store, "retract", proposal)
