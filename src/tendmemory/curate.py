"""Curator passes: select, propose, gate (DESIGN section 5, Curate; section 12).

    select -> verify -> propose -> gate -> review -> apply
     kernel   curator   curator   kernel   person    kernel

A pass writes `proposals/<run>/` and a pass receipt, and nothing else: no
record changes (invariant 5). The kernel makes no model calls. A curator that
needs a model (`rot`, `contradiction`, `pattern`, `lineage`) is run by the runtime: `plan()` gives it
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
from . import dependencies
from . import gate as gt
from . import relocate
from . import selectors as sel
from .checks import CHANGED, ChecksFile, checkable_sources
from .proposals import (
    ITEM_RE, bind_flag, digest, file_digest, flag_record_ids, iter_runs, load_decisions,
    material_of, needs_recheck, open_flags, plain_file, record_digest, replacement, write_json,
)
from .recordfile import RecordFileError, read_text, split_record_file
from .store import refuses_unfinished_restore

CURATORS = ("lint", "rot", *cfg.CURATORS_BUILT)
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
    if curator == "pattern":
        from .pattern import adds_need_readers

        if adds_need_readers(store):
            raise _store_error("the pattern curator cannot run on a %s store: its profile requires a reader "
                               "list on every record and an add never sets one; capture the record yourself"
                               % store.config["profile"])


# ------------------------------------------------------------ selection


def _active(store):
    """(id, record, body, sha256 of the text read) for every active, readable,
    non-sensitive record."""
    from .store import ACTIVE_DIRS, unsafe_id, valid_id

    access_memo = {}
    lookup = store._lookup(store._new_read_memo())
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
            if store.config["modules"].get("access-inheritance"):
                from .access import read_problem
                if read_problem(store, record, lookup=lookup, memo=access_memo):
                    continue
            # The digest of the text just read: what the plan shows is what it binds.
            yield p.stem, record, body, hashlib.sha256(text.encode("utf-8")).hexdigest()


def _d(value):
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def priority(record: dict, queued: bool, today: date) -> tuple:
    """Where a pass spends its budget first (DESIGN section 5, Select): a
    changed span or assumption, then consequence, volatility, a review date that has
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
            elif selection.legacy_digest(s["sha256"]):
                entry.update(outcome="failed", reason=sel.LEGACY_TYPE)
            else:
                now = selection.sha256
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
    if curator == "lineage":
        from .lineage import select_families
        return select_families(store, dict(budget, tokens=tokens))
    if curator == "pattern":
        from .pattern import select_known
        return select_known(store, dict(budget, tokens=tokens))
    today = store.today()
    queue = set(ChecksFile(store.root).queue)
    rechecks = []
    if curator == "contradiction":
        # Curators never select a sensitive record: its text would reach
        # the model-facing plan and its digest a committed inputs.json.
        pool = [(rid, found.record, found.body, found.sha256) for rid, found in store.iter_eligible()
                if "sensitive" not in found.labels and not found.record.get("sensitive")]
    else:
        pool = list(_active(store))
    # A review hint has no weight as evidence. Recompute it for this pass
    # instead of persisting it in the source comparison queue.
    changed = set()
    if store.config["modules"].get("dependencies") and any(row[1].get("depends_on") for row in pool):
        changed = dependencies.changed_ids(store)
        queue.update(changed)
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
        # 72).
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
            if rid in changed:
                entry["dependency_changed"] = True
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
        if rid in changed:
            entry["dependency_changed"] = True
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


def _offline(fn):
    """A curator pass reads offline, as lint does (choice 101): every read
    it makes, the verifier's included, goes through one root with no remote
    reader, so a remote source reads as not requested. Inside a pass that
    root is the pass's own, which counts what is read."""
    @functools.wraps(fn)
    def wrapper(store, *args, **kwargs):
        previous = store._shared_root
        if not isinstance(previous, gt.PassReads):
            store._shared_root = store.source_root(remote_sources=False)
        try:
            return fn(store, *args, **kwargs)
        finally:
            store._shared_root = previous
    return wrapper


def flag_only(store, curator):
    """Pool changes across three fully reviewed passes. A reset starts a new window."""
    from .review_queue import audit_history, verified

    floor = cfg.accept_floor(store.config)
    # Only rot is counted. contradiction and lineage only flag; pattern
    # adds are outside the floor (each needs a person, and the toggle stops
    # them), since a flag-only add would have no record to flag.
    if not floor or curator != "rot":
        return False
    audit = audit_history(store)
    if audit.bad:
        raise _store_error("cannot verify the curation budget. Run tendmem doctor")
    receipts = audit.counted
    reset = max((r["seq"] for _, r in receipts if isinstance(r, dict) and r.get("kind") == "flag-only-reset"
                 and set(r) == {"kind", "seq", "by", "at"} and type(r["seq"]) is int
                 and r["by"] == store.config["principal"] and isinstance(r["at"], str)), default=0)
    window = []
    for _, receipt in receipts:
        if not isinstance(receipt, dict) or receipt.get("kind") != "pass" or receipt.get("curator") != curator:
            continue
        # A counted person reset starts a new window. Receipt integrity
        # above still applies to the whole ledger.
        if receipt["seq"] <= reset:
            continue
        run = receipt["run"]
        data = verified(store, run, audit)
        if data is None:
            raise _store_error("cannot verify pass history. Run tendmem doctor")
        if receipt.get("flag_only") is True:
            return True
        changes = [item["id"] for item in data["items"] if item["action"] != "flag"]
        if not changes or not data["decisions"] or not all(seq in data.reviewed for seq, _, _ in data["decisions"]):
            continue
        if not all(i in data.decisions for i in changes):
            continue
        window.append((sum(data.decisions[i] == "accepted" for i in changes), len(changes)))
        window = window[-3:]
        if len(window) == 3 and sum(a for a, _ in window) < floor * sum(n for _, n in window):
            return True
    return False


def reset_flag_only(store, confirm_as_person):
    from .person import ask_outside_lock
    from .review_queue import audit_history

    def attempt(check):
        with store._lock():
            store._require_receipted_config()
            # What the window is counted from: a pass, a decision or another
            # reset made during the question is not what the person answered.
            audit = audit_history(store)
            window = [[r["kind"], r.get("seq")] for _, r in audit.counted
                      if isinstance(r, dict) and r.get("kind") in ("pass", "review", "apply", "flag-only-reset")]
            check("reset", "Resetting flag-only mode and its acceptance window",
                  bind=digest([cfg.accept_floor(store.config), window, audit.tracked]))
            receipt = store._write_receipt({"kind": "flag-only-reset", "by": store.config["principal"]})
            _commit(store, [receipt], "tendmem budget: reset flag-only mode")

    ask_outside_lock(confirm_as_person, attempt)


def _plan_id(curator, chosen):
    return digest({"curator": curator, "budget": chosen["budget"], "rechecks": chosen["rechecks_shown"],
                   "selected": [(e["id"], e["base_sha256"]) for e in chosen["selected"]]})


def _report(store, chosen, ref, plan_id):
    from .review_queue import verified

    if not isinstance(ref, str) or plan_id != _plan_id("contradiction", chosen):
        raise _store_error("conflict report requires a matching current --plan-id")
    selected = {e["id"]: e["base_sha256"] for e in chosen["selected"]}
    due = next((r for r in chosen["rechecks"] if r["flag"] == ref), None)
    if not due or len(due["records"]) != 2 or not set(due["records"]) <= selected.keys():
        raise _store_error("report a due contradiction with both records selected")
    run, iid = ref.split("#")
    data = verified(store, run)
    flag = next((i for i in data["items"] if i["id"] == iid), None) if data else None
    if not flag or iid in data.decisions or data["curator"] != "contradiction":
        raise _store_error("cannot verify the original conflict")
    cites = [{"id": rid, "sha256": selected[rid]} for rid in due["records"]]
    return {"id": "contradiction-001", "action": "flag", "origin": "kernel", "review_tier": 3,
            "target": cites[0]["id"], "base_sha256": cites[0]["sha256"], "cites": cites,
            "reasoning": "The curator reports the conflict is gone. Accept to close " + ref + " or reject to keep it.",
            "report_for": ref, "report_digest": digest(flag), "evidence": [], "bound": bind_flag(store, flag)}


@_offline
@refuses_unfinished_restore
def plan(store, curator: str, budget_tokens=None, confirm_as_person=False) -> dict:
    """What a runtime's model needs for a pass: the prompt, its digest, and
    the kernel's selection with what the kernel read. Read-only. Refuses a
    store mid-restore, and a plan a restore ran during."""
    _check_curator(store, curator)
    check_budget(store, budget_tokens, confirm_as_person)
    chosen = select(store, curator, budget_tokens)
    return {"plan_id": _plan_id(curator, chosen), "flag_only": flag_only(store, curator),
            "curator": curator, "prompt": prompt_text(curator), "prompt_sha256": prompt_digest(curator),
            "selection": chosen["selected"], "not_reached": chosen["not_reached"],
            "renewable": chosen["renewable"], "reads": chosen["reads"], "budget": chosen["budget"],
            "rechecks": chosen["rechecks_shown"]}


def _sensitive_outside(store, ids, pool) -> set:
    """The sensitive records among `ids`. A record in the pool is not
    sensitive and is not read again; one outside it is."""
    from .proposals import _record

    return {rid for rid in ids if rid not in pool and (_record(store, rid)[1] or {}).get("sensitive")}


# ------------------------------------------------------------ kernel proposals


def _moved_to(root, entry, r):
    """Where a source's exact text is now: (places, whether its file is gone).
    places is None when the pass had no source reads left to look. A pointer
    keeps the place it reads, so it is never looked for."""
    from .review import _gone

    path, _ = root.path_for(r["ref"])
    gone = r["outcome"] == "failed" and path is not None and _gone(path)
    if entry["record"].get("mode") == "pointer" or not (gone or r["outcome"] in ("changed", "no_match")):
        return [], gone
    found = relocate.places(root, {"ref": r["ref"], "select": r["select"], "sha256": r["stored_sha256"]})
    if found is None:
        return None, gone
    return [(ref, select) for ref, select in found if gt.locate(root.store, ref)[0] == "ok"], gone


def _repairs(store, record, found) -> tuple:
    """(moves to propose, moves a person has to place). Each is a (read,
    locator, selector). The amend is worked out as apply will do it, and a
    move is proposed only if it replaces the very source it was found for:
    sources that hold the same text cannot always be told apart."""
    from .review import amend_sources

    good, unclear = list(found), []
    while good:
        sources = amend_sources(store, record, [
            {"ref": ref, "select": select, "sha256": r["stored_sha256"]} for r, ref, select in good])[0]["sources"]
        wrong = [m for m in good if (sources[m[0]["source"]].get("ref"), sources[m[0]["source"]].get("select"))
                 != (m[1], m[2])]
        if not wrong:
            break
        unclear += wrong
        good = [m for m in good if m not in wrong]
    return good, unclear


def _open_amends(store) -> set:
    """(target, its digest, evidence) of each amend no one has decided yet."""
    from .proposals import RunRefused, load_run

    out = set()
    for run in iter_runs(store):
        try:
            data = load_run(store, run)
        except RunRefused:
            continue
        done = {i for _, _, d in data["decisions"] for i in [*(e["id"] for e in d["accepted"]), *d["rejected"]]}
        out |= {_amend_key(i) for i in data["items"] if i["action"] == "amend" and i["id"] not in done}
    return out


def _amend_key(item) -> tuple:
    return (item["target"], item["base_sha256"],
            digest([{k: e.get(k) for k in ("ref", "select")} for e in item["evidence"]]))


def _rot_proposals(store, chosen, root) -> list:
    """`root` is the pass's own reader, so a file opened to look for moved
    text counts against the pass's source reads."""
    out, amends = [], []
    for entry in chosen["selected"]:
        rid, base = entry["id"], entry["base_sha256"]
        found = []
        for r in entry.get("reads") or []:
            n = r["source"] + 1
            places, gone = _moved_to(root, entry, r)
            if gone and places is None:
                out.append({"action": "flag", "target": rid, "base_sha256": base,
                            "cites": [{"id": rid, "sha256": base}],
                            "reasoning": "Source %d: the file is missing. This pass had no source reads left to look "
                                         "for its text." % n})
                continue
            if places and len(places) == 1 and sel.select(root.read(places[0][0]).text, places[0][1], places[0][0]).ok:
                [(ref, select)] = places
                found.append((r, ref, select))
                continue
            if places:
                named = "; ".join(relocate.describe(*p) for p in places[:relocate.MAX_PLACES])
                out.append({"action": "flag", "target": rid, "base_sha256": base,
                            "cites": [{"id": rid, "sha256": base}],
                            "reasoning": ("Source %d: its text is no longer at the cited place and is now in %d places: %s"
                                          % (n, len(places), named))[:gt.MAX_REASONING]})
                continue
            if gone:
                out.append({"action": "flag", "target": rid, "base_sha256": base,
                            "cites": [{"id": rid, "sha256": base}],
                            "reasoning": "Source %d: the file is missing and its text was not found elsewhere." % n})
                continue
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
        moves, unclear = _repairs(store, entry["record"], found)
        for r, ref, select in unclear:
            out.append({"action": "flag", "target": rid, "base_sha256": base,
                        "cites": [{"id": rid, "sha256": base}],
                        "reasoning": ("Source %d: its text is no longer at the cited place and is now %s. Another "
                                      "source holds the same text, so a person has to say which one moved."
                                      % (r["source"] + 1, relocate.describe(ref, select)))[:gt.MAX_REASONING]})
        if moves:
            amends.append({"action": "amend", "target": rid, "base_sha256": base,
                           "evidence": [{"ref": ref, "select": select} for _, ref, select in moves],
                           "reasoning": " ".join(
                               "Source %d: the same text was %s and is now %s. Check that it still means the same there."
                               % (r["source"] + 1, relocate.describe(r["ref"], r["select"]),
                                  relocate.describe(ref, select)) for r, ref, select in moves)[:gt.MAX_REASONING]})
    waiting = _open_amends(store) if amends else set()
    return out + [a for a in amends if _amend_key(a) not in waiting]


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


def _evidence_refs(p) -> set:
    """The locators the gate may read for a proposal, its evidence and its
    successor's pointer, before any shape check. An evidence list the gate
    refuses for its length needs no read, nor does an item with no selector."""
    if not isinstance(p, dict):
        return set()
    raw, successor = p.get("evidence"), p.get("successor")
    named = [e for e in raw if isinstance(e, dict) and isinstance(e.get("select"), dict)] if (
        isinstance(raw, list) and len(raw) <= gt.MAX_EVIDENCE) else []
    if isinstance(successor, dict):
        named = [*named, successor.get("pointer")]
    return {e["ref"] for e in named if isinstance(e, dict) and isinstance(e.get("ref"), str)}


def _rejection_summary(origin, n, p) -> dict:
    """What a refused proposal's summary keeps: never a runtime value that
    has not passed a shape check. The action only from the closed set, the
    target only when it is a usable record id holding no personal-data or
    credential shape (a phone number can pass the id grammar)."""
    from .credentials import find_credentials
    from .proposals import ACTIONS
    from .sidecar import personal_data_shapes
    from .store import unsafe_id, valid_id

    action = p.get("action") if isinstance(p, dict) else None
    target = p.get("target") if isinstance(p, dict) else None
    usable = (isinstance(target, str) and valid_id(target) and not unsafe_id(target)
              and not personal_data_shapes(target) and not find_credentials(target))
    return {"origin": origin, "index": n,
            "action": action if isinstance(action, str) and action in ACTIONS else None,
            "target": target if usable else None}


def _safe_reasons(reasons) -> list:
    """Gate reasons can quote a runtime value (a field name, a cited id).
    One holding a personal-data or credential shape is withheld whole."""
    from .credentials import find_credentials
    from .sidecar import personal_data_shapes

    return [r if not (personal_data_shapes(r) or find_credentials(r))
            else "refused; the reason is withheld because it quotes personal or credential-shaped content"
            for r in reasons]


def _written_by(store, rid, run):
    """None unless the record file at rid exists and names this run as its
    creator: only then did this run's add write it. Otherwise whether that
    record is still active (in an active directory with status active, as
    Store.active_holder reads it)."""
    from .proposals import record_file
    from .store import ACTIVE_DIRS

    d, path = record_file(store, rid)
    if path is None:
        return None
    try:
        record, _ = split_record_file(read_text(path))
    except (OSError, UnicodeDecodeError, RecordFileError):
        return None
    made = record.get("created_by") if isinstance(record, dict) else None
    if not (isinstance(made, dict) and made.get("run_id") == run):
        return None
    return d in ACTIVE_DIRS and record.get("status") == "active"


def _pattern_runs(store):
    """(run, data, accepted ids, written) for every pattern run that loads;
    a run refused whole is skipped (choice 72). written maps each accepted
    add with a usable target to _written_by: None unless its record is on
    disk stamped with this run's id, else whether that record is active.
    Each add's evidence is given under its files' current names, for
    comparison with a new add's (gate.respell)."""
    from .proposals import ProposalError, load_run

    for run in iter_runs(store):
        if run.split("-")[1] != "pattern":
            continue
        try:
            data = load_run(store, run)
        except ProposalError:
            continue
        targets = {item["id"]: item.get("target") for item in data["items"]}
        accepted = {entry["id"] for _, _, decision in data["decisions"] for entry in decision["accepted"]}
        written = {iid: _written_by(store, targets[iid], run) for iid in accepted
                   if isinstance(targets.get(iid), str)}
        data = dict(data, items=[gt.respell(store, item) for item in data["items"]])
        yield run, data, accepted, written


def applied_adds(store) -> list:
    """(run, item id, (spans, files)) for every add that applied and whose record
    is still active: the record at its target is stamped with that run's
    id (created_by.run_id) and is active. Apply refuses a new add repeating
    one (check 7's span rule), whatever its subject, so one correction is
    never written twice.

    Cost: one apply reads every pattern run and, for each accepted add in
    one, its record file, once per apply (the gate context keeps the list).
    Both are reads apply already makes of its own run and records; no
    receipt is walked."""
    from .proposals import evidence_key

    out = []
    for run, data, _, written in _pattern_runs(store):
        for item in data["items"]:
            if item["action"] == "add" and written.get(item["id"]) is True:
                out.append((run, item["id"], evidence_key(item)))
    return out


def _pending_adds(store) -> tuple:
    """folded subject -> run, for every add still open: undecided, or
    accepted with no apply outcome recorded by a counted apply receipt (as
    the review queue derives it). An accepted add whose run cannot be
    verified stays open. A rejected add is closed, and so is an accepted
    one that applied or failed at apply: once applied, the record (and
    holder_problem) governs the subject, so a retracted record frees it;
    after a failure the curator may propose it again from fresh spans. A
    run refused whole is not read (choice 72). Returns that map, the
    kernel-assigned ids the open adds hold, which a new add may not take,
    and a list of (run, (spans, files), applied) for check 7's span rule
    (proposals.repeats): each open add's span and file digests, applied
    False, and each add this run applied whose record is still active,
    applied True. A new add repeating either is refused whatever its
    subject, and so is one that an applied add repeats: apply compares
    those two both ways and would refuse it after review. An applied add whose record was retracted, superseded or
    erased holds nothing: the record no longer stands, and a retracted
    claim is refused on its own.

    Cost: a pass reads every pattern run, but verifies receipts only for a
    run with an accepted add whose record is not on disk stamped with this
    run's id (created_by.run_id). A record written by that run means its
    add applied, so it is closed without a receipt walk; a record at the
    same id from anywhere else proves nothing, and the receipts decide.
    The applied adds come from that same read of each accepted add's
    record (one record-file read per accepted add, made already), so the
    span rule adds no run or record read. A run refused whole holds
    nothing here either."""
    from .pattern import subject_key
    from .proposals import evidence_key
    from .review_queue import audit_history, verified

    out, held, spans, audit = {}, set(), [], None
    for run, data, accepted, written in _pattern_runs(store):
        closed = {iid for _, _, decision in data["decisions"]
                  for key in ("rejected", "acknowledged") for iid in decision[key]}
        unwritten = {iid for iid in accepted if written.get(iid) is None}
        closed |= accepted - unwritten
        if unwritten:
            audit = audit or audit_history(store)
            checked = verified(store, run, audit)
            if checked is not None:
                # Accepted with an apply outcome, applied or not, is decided.
                closed |= unwritten - set(checked.awaiting)
        for item in data["items"]:
            if item["action"] != "add":
                continue
            if item["id"] not in closed:
                out.setdefault(subject_key(item["record"]["subject"]), run)
                held.add(item["target"])
                spans.append((run, evidence_key(item), False))
            elif written.get(item["id"]) is True:
                spans.append((run, evidence_key(item), True))
    return out, held, spans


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
    rechecks: list = field(default_factory=list)


def _new_run(store, curator: str) -> str:
    from .store import _rand

    while True:
        run = "%s-%s-%s" % (store.clock().strftime("%Y%m%dT%H%M%SZ"), curator, _rand(6))
        if not (store.root / "proposals" / run).exists():
            return run


@_offline
def curate(store, curator: str, proposals=None, model=None, budget_tokens=None,
           confirm_as_person=False, conflict_gone=None, plan_id=None) -> CurateResult:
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
        # The selection's reads and the gate's come out of one budget. rot and
        # lineage are the curators whose selection reads sources. For the
        # others, a registered source read to judge eligibility isn't counted.
        reads, offline = gt.PassReads(store), store._shared_root
        if curator in ("rot", "lineage"):
            store._shared_root = reads
        try:
            chosen = select(store, curator, budget_tokens)
        finally:
            store._shared_root = offline
        limited = flag_only(store, curator)
        if conflict_gone is not None or plan_id is not None:
            if curator != "contradiction" or proposals is not None or not conflict_gone:
                raise _store_error("use --conflict-gone with --plan-id on a separate contradiction pass")
            report = _report(store, chosen, conflict_gone, plan_id)
        else:
            report = None
        due = {r["flag"]: r["records"] for r in chosen["rechecks"]}
        if curator == "rot":
            kernel = _rot_proposals(store, chosen, reads.limited(chosen["budget"]["source_reads"]))
        elif curator == "lint":
            kernel = _lint_proposals(store)
        else:
            kernel = []
        selection = None if curator == "lint" else {e["id"] for e in chosen["selected"]}
        ctx = gt.GateContext.for_curate(store, curator, selection=None)
        rctx = gt.GateContext.for_curate(store, curator, selection=selection)
        rctx.memory = ctx.memory
        ctx.sources = rctx.sources = reads.limited(chosen["budget"]["source_reads"])
        store._shared_root = gt.PassSnapshot(reads)  # _offline puts back the caller's
        cap = cfg.curation(store.config)["proposals"]
        already = {_flag_key(item) for flags in open_flags(store).values() for _, item in flags}
        adding, rctx.reserved, holding = _pending_adds(store) if curator == "pattern" else ({}, set(), [])
        items, rejected, skipped = [], [], 0
        for origin, batch, c in (("kernel", kernel, ctx), ("runtime", proposals or [], rctx)):
            for n, p in enumerate(batch, 1):
                summary = _rejection_summary(origin, n, p)
                if curator == "pattern" and origin == "runtime" and n > cap:
                    # The gate reads every evidence span of an add, kept or
                    # refused, so a pass gate-checks at most `cap` runtime
                    # proposals. A respelled ref is checked again under its
                    # canonical name, so at most 2 x cap x MAX_EVIDENCE
                    # evidence checks.
                    rejected.append(dict(summary, reasons=["over the pass cap of %d proposals" % cap]))
                    continue
                if not reads.fits(_evidence_refs(p)):
                    rejected.append(dict(summary, reasons=[
                        "its evidence was not read: this pass may read %d sources (curation.source_reads), and "
                        "this proposal needs more than are left. Propose it in another pass" % reads.limit]))
                    continue
                result = gt.check(store, p, c)
                if result.outcome == gt.REJECT:
                    rejected.append(dict(summary, reasons=_safe_reasons(result.reasons)))
                    continue
                item = result.item
                if limited and item["action"] != "flag":
                    item = {"action": "flag", "target": item["target"], "base_sha256": item["base_sha256"],
                            "review_tier": 3, "reasoning": "Flag-only mode held a " + item["action"] + " proposal.",
                            "evidence": item["evidence"], "downgraded_from": item["action"]}
                if item["action"] == "flag" and _flag_key(item) in already:
                    skipped += 1
                    continue
                if item["action"] == "add":
                    # One change per recurring correction: a second add for
                    # a subject already proposed and undecided is not kept.
                    from .pattern import subject_key
                    key = subject_key(item["record"]["subject"])
                    if key in adding:
                        rejected.append(dict(summary, reasons=["an add for this subject awaits review in %s"
                                                               % adding[key]]))
                        continue
                    # ...nor under another subject: check 7's span rule
                    # against open adds, adds kept earlier in this pass and
                    # applied adds whose record is still active. An applied
                    # add is compared both ways, as apply compares it; an
                    # open one is not, so a person can choose the wider add.
                    from .proposals import evidence_key, repeats
                    mine = evidence_key(item)
                    twin = next(((run, applied) for run, (spans, files), applied in holding
                                 if repeats(mine, spans | files)
                                 or (applied and repeats((spans, files), mine[0] | mine[1]))), None)
                    if twin is not None:
                        why = ("an add with the same evidence applied in %s and its record is active" if twin[1]
                               else "an add with the same evidence awaits review in %s")
                        rejected.append(dict(summary, reasons=[why % twin[0]]))
                        continue
                if len(items) >= cap:
                    rejected.append(dict(summary, reasons=["over the pass cap of %d proposals" % cap]))
                    continue
                if item["action"] == "add":
                    # Only a kept add holds its subject for the rest of the pass.
                    adding[key] = "this pass"
                    rctx.reserved.add(item["target"])
                    holding.append(("this pass", mine, False))
                item.pop("id", None)
                item = {"id": "%s-%03d" % (curator, len(items) + 1), **item}
                if result.outcome == gt.FLAG:
                    item["gate"] = result.reasons
                item["origin"] = origin
                if item["action"] == "flag":
                    item["bound"] = bind_flag(store, item)
                already.add(_flag_key(item)) if item["action"] == "flag" else None
                items.append(item)
        if report:
            items.append(report)
        rechecks = []
        for ref, ids in due.items():
            outcome, matches = replacement(items, ids, ref)
            rechecks.append({"flag": ref, "outcome": outcome, "items": matches})
        store._read_end(epoch)
        run = _new_run(store, curator)
        rdir = store.root / "proposals" / run
        inputs = {"run": run, "curator": curator, "prompt_sha256": prompt_digest(curator),
                  "selected": [{"id": e["id"], "base_sha256": e["base_sha256"]} for e in chosen["selected"]],
                  "not_reached": chosen["not_reached"], "renewable": chosen["renewable"],
                  "reads": chosen["reads"], "tokens": chosen["tokens"], "budget": chosen["budget"]}
        write_json(rdir / "inputs.json", inputs)
        write_json(rdir / "proposals.json", {"run": run, "curator": curator, "items": items, "rejected": rejected,
                                             "rechecks": rechecks})
        files = [rdir / "inputs.json", rdir / "proposals.json"]
        counts = {"selected": len(chosen["selected"]), "not_reached": len(chosen["not_reached"]),
                  "reads": reads.spent, "proposed": len(kernel) + len(proposals or []) + int(bool(report)),
                  "kept": len(items), "flags": sum(1 for i in items if i["action"] == "flag"),
                  "rejected": len(rejected), "already_open": skipped,
                  "rechecks_pending": sum(1 for r in rechecks if r["outcome"] == "pending")}
        usage = {}
        if store.config["modules"].get("cost-ledger"):
            by_mode = {"value": 0, "pointer": 0, "other": 0}
            for entry in chosen["selected"]:
                mode = entry["record"].get("mode")
                by_mode[mode if mode in ("value", "pointer") else "other"] += (
                    _tokens(entry) if curator != "lint" else 0)
            usage = {"estimated_input_tokens": by_mode}
        receipt = _receipt(store, {
            **usage, **({"flag_only": True} if limited else {}),
            "kind": "pass", "run": run, "curator": curator, "prompt": "curators/%s.md" % curator,
            "prompt_sha256": prompt_digest(curator), "runtime": store.runtime,
            "model": ({"name": model, "reported_by": "runtime", "verified": False} if model else None),
            "counts": counts,
            "files": {p.relative_to(store.root).as_posix(): file_digest(p) for p in files},
        }, files, rdir)
        _commit(store, files + [receipt], "tendmem curate: %s run %s\n\nproposals: %d\nflags: %d\nrejected: %d"
                % (curator, run, len(items), counts["flags"], len(rejected)), rdir)
        return CurateResult(run, items, rejected, receipt, chosen["renewable"], chosen["not_reached"],
                            rechecks)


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
