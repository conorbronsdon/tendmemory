"""Review and a separate apply (DESIGN section 5, Review and Apply; section 4,
review dates; section 6, supersede and retract).

Review: a person decides the items of a run. Every decision needs the person
check that confirming a config change uses (`require_person`): in every
preset a person reviews every change to what the store believes, and with
`model-reviewers` not built, nothing else can. The review writes a decision
record holding, per accepted item, the item exactly as shown and its digest.
Where the item needs a person's statement (a retract with no other evidence,
a confirm, a flag's resolution) the person must give a statement in their
own words; none is ever generated. The review step adds it to the item as a
source, with who and when, stamped with the class the kernel recomputes for
it, and keeps the statement in the decision record keyed by item id.

Apply: a separate command, bound to the digest of one decision record. It
refuses an item whose payload differs from what was reviewed, takes the
store lock, and runs the gate again in full: every evidence span re-read,
authority recomputed, every target re-hashed. A span that changed since
review returns the item as stale with the new read. Only then does it write,
commit with ids and counts, and emit a receipt, even when nothing applied.
"""
from __future__ import annotations

import copy
import difflib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import authority as auth
from . import gate as gt
from .credentials import credential_findings
from .proposals import (
    GONE, Malformed, append_rejection, decided, decision_files, digest, file_digest, flag_record_ids, flag_stale,
    flag_state, load_decisions, load_run, malformed, record_digest, run_dir, write_json,
)
from .recordfile import RecordFileError, read_text, render_record_file, replace_file, split_record_file, write_text_lf
from .store import refuses_unfinished_restore
from .textsafe import visible

RESOLUTIONS = ("original", "retract:never_true", "retract:withdrawn", "confirm", "supersede")
RESOLUTION_HELP = ("original, retract:never_true, retract:withdrawn, confirm or supersede, each but original "
                   "optionally @ID of the flag's target or a record it cites")
_HEX = re.compile(r"^[0-9a-f]{64}$")
# Fields the kernel adds to an item that are not part of a proposal's own
# shape; stripped before an item goes back through the gate.
_KERNEL_ONLY = ("gate", "origin", "held_for_person", "review_tier")


def _err(msg):
    from .store import StoreError

    return StoreError(msg)


def _ts(store) -> str:
    from .store import _ts as ts

    return ts(store.clock())


# ------------------------------------------------------------ review


def flag_records(flag: dict) -> list:
    """The records a flag is about: its target, then the records it cites.
    Only for a flag `malformed` passed."""
    return flag_record_ids(flag)


def parse_resolution(how) -> tuple:
    """(action, retract kind or None, target id or None) for a resolution."""
    if not isinstance(how, str):
        raise _err("a resolution is one of " + RESOLUTION_HELP)
    head, at, target = how.partition("@")
    if head not in RESOLUTIONS or (head == "original" and at) or (at and not target):
        raise _err("a resolution is one of " + RESOLUTION_HELP)
    action, _, kind = head.partition(":")
    return action, kind or None, target or None


def _resolution(store, flag: dict, how: str, text, successor=None) -> dict:
    """The proposal a person's resolution of a flag becomes. A person is not
    limited to what the curator proposed: they may retract, supersede or
    confirm the flag's target or any record it cites, and the result passes
    the full gate at apply as a change resting on their statement. It never
    inherits a flag's citations of records: those are memory content and
    are never evidence for a change (invariant 6)."""
    action, kind, target = parse_resolution(how)
    if action == "original":
        original = flag.get("original")
        if not isinstance(original, dict):
            raise _err("flag %s has no original proposal to resolve to; resolve it with retract, supersede "
                       "or confirm, or acknowledge it" % flag["id"])
        item = {k: v for k, v in copy.deepcopy(original).items() if k not in _KERNEL_ONLY}
        item["id"] = flag["id"]
    else:
        target = target or flag["target"]
        if target not in flag_records(flag):
            raise _err("a resolution names the flag's target or a record it cites, not %s" % target)
        base = record_digest(store, target)
        if base is None:
            raise _err("no record %s" % target)
        item = {"id": flag["id"], "action": action, "target": target, "base_sha256": base, "evidence": []}
        if action == "retract":
            item.update(kind=kind, reason=(text or "A person resolved flag %s." % flag["id"])[:300])
        elif action == "supersede":
            if not isinstance(successor, str) or not successor.strip() or len(successor) > 1000:
                raise _err("a supersede resolution needs the successor's claim (--successor %s=CLAIM)" % flag["id"])
            item["successor"] = {"claim": successor, "mode": "value"}
    if successor is not None and item.get("action") != "supersede":
        raise _err("a successor claim goes with a supersede resolution")
    item["resolved_from"] = flag["id"]
    item["held_for_person"] = True
    return item


def decide(store, run, accept=(), reject=(), acknowledge=(), resolve=None, statements=None,
           confirm_as_person=False, successors=None, confirm_successors=()) -> dict:
    """Record a person's decisions on items of a run. Returns {"seq",
    "review_sha256", "path"}: the digest `apply --confirm` takes."""
    from .person import require_person

    accept, reject, acknowledge = list(accept or []), list(reject or []), list(acknowledge or [])
    resolve, statements, successors = dict(resolve or {}), dict(statements or {}), dict(successors or {})
    with store._lock():
        store._require_receipted_config()
        epoch = store._read_begin()
        data = load_run(store, run)
        items = {i["id"]: i for i in data["items"] if isinstance(i, dict) and isinstance(i.get("id"), str)}
        named = accept + reject + acknowledge + list(resolve)
        if not named:
            raise _err("name at least one item to accept, reject, acknowledge or resolve")
        if len(set(named)) != len(named):
            raise _err("an item can be decided only one way")
        done = decided(store, run)
        for iid in named:
            if iid not in items:
                raise _err("run %s has no item %s" % (run, iid))
            if iid in done:
                raise _err("%s was already decided (%s)" % (iid, done[iid]))
        for iid in accept:
            if items[iid]["action"] == "flag":
                raise _err("%s is a flag, which writes nothing: resolve it (%s) or acknowledge it"
                           % (iid, ", ".join(RESOLUTIONS)))
            if items[iid]["action"] == GONE:
                why = flag_stale(store, items[iid])
                if why:
                    raise _err("%s is stale: %s. The curator's report no longer describes the records; "
                               "the recheck goes back to the curator" % (iid, why))
        for iid in acknowledge + list(resolve):
            if items[iid]["action"] != "flag":
                raise _err("%s is not a flag; accept or reject it" % iid)
        for iid, how in resolve.items():
            parse_resolution(how)
        for iid in successors:
            if iid not in resolve:
                raise _err("a successor claim goes with a supersede resolution (%s)" % iid)
        confirm_successors = list(confirm_successors or [])
        for iid, how in resolve.items():
            state, why = flag_state(store, run, items[iid])
            if state == "needs_recheck":
                raise _err("flag %s needs a recheck: %s. The curator's next pass selects its records and re-raises "
                           "it, proposes a change, or reports the conflict gone for a person to accept" % (iid, why))
            if state == "closed":
                raise _err("flag %s is stale: %s. It is closed; a new pass can raise it again" % (iid, why))
        for iid, text in statements.items():
            if iid not in accept and iid not in resolve:
                raise _err("a statement goes with an item you accept or resolve (%s)" % iid)
            if not isinstance(text, str) or not text.strip() or len(text) > 500:
                raise _err("a statement is text of 1 to 500 characters")
        if credential_findings([statements, successors], ""):
            raise _err("a statement holds credential-shaped content; nothing was recorded")
        resolved = {iid: _resolution(store, items[iid], how, statements.get(iid), successors.get(iid))
                    for iid, how in resolve.items()}
        for iid in confirm_successors:
            succ = (resolved.get(iid) or items.get(iid) or {}).get("successor")
            if iid not in accept + list(resolve) or not isinstance(succ, dict):
                raise _err("--confirm-successor names an item you accept or resolve that has a successor (%s)" % iid)
        for iid in accept + list(resolve):
            item = resolved.get(iid) or items[iid]
            if not item.get("held_for_person"):
                continue
            if iid not in statements:
                # A change resting on a person's word rests on their own
                # words. None is ever generated for them.
                raise _err("%s needs your statement in your own words (--statement %s=TEXT)" % (iid, iid))
            succ = item.get("successor")
            if (isinstance(succ, dict) and iid not in confirm_successors
                    and not auth._claim_in_quote(succ.get("claim", ""), statements[iid])):
                raise _err("the successor's claim for %s is not verbatim in your statement: quote it, or confirm "
                           "its wording (--confirm-successor %s)" % (iid, iid))

        require_person(confirm_as_person, run, "Recording review decisions on run %s" % run)

        by, now = store.config["principal"], _ts(store)
        seq = len(decision_files(store, run)) + 1
        accepted, said = [], {}
        for iid in accept + list(resolve):
            item = resolved[iid] if iid in resolved else copy.deepcopy(items[iid])
            needs = bool(item.get("held_for_person"))
            if iid in statements:
                said[iid] = {"by": by, "at": now, "text": statements[iid]}
                if iid in confirm_successors:
                    said[iid]["confirms_successor"] = True
            if needs:
                claim, confirmed = gt.supported_claim(item, _target_record(store, item))
                item["review_source"] = {
                    "ref": "review:%s/%d#%s" % (run, seq, iid), "observed_at": now, "quote": said[iid]["text"],
                    "authority": gt.stored_statement_class(store, claim, said[iid]["text"],
                                                           confirmed or iid in confirm_successors)}
            entry = {"id": iid, "digest": digest(item), "item": item}
            if iid in resolve:
                entry["resolution"] = resolve[iid]
            accepted.append(entry)
        record = {"run": run, "seq": seq, "by": by, "at": now, "accepted": accepted, "rejected": reject,
                  "acknowledged": acknowledge, "statements": said}
        path = run_dir(store, run) / "decisions" / ("%d.json" % seq)
        if path.exists():
            raise _err("decision record %s exists already" % path.name)
        store._read_end(epoch)
        write_json(path, record)
        paths = [path]
        for iid in reject:
            paths.append(append_rejection(store, run, items[iid]))
        sha = file_digest(path)
        created = []
        try:
            # Flag-only mode is recorded the moment a review brings the rate
            # under the floor, so nothing decided later can undo it; only a
            # person's reset clears it.
            from .curate import measure

            state = measure(store)
            if state["below_floor"] and not state["sticky"]:
                paths.append(store._write_receipt({"kind": "flag-only-on", "run": run, "rate": state["rate"],
                                                   "floor": state["floor"]}, created=created))
            store._commit(sorted(set(paths), key=str),
                          "tendmem review: run %s decision %d\n\naccepted: %d\nrejected: %d\nacknowledged: %d\n"
                          "review-sha256: %s" % (run, seq, len(accepted), len(reject), len(acknowledge), sha))
        except BaseException:
            store._unstage(paths)
            os.remove(path)
            for p in created:
                if p.exists():
                    os.remove(p)
            from .store import _git
            _git(store.root, "checkout", "--", "rejections.jsonl", check=False)
            raise
        return {"seq": seq, "review_sha256": sha, "path": path}


# ------------------------------------------------------------ planning writes


class Refused(Exception):
    pass


def _interval(store, record) -> int:
    review = record.get("review") if isinstance(record.get("review"), dict) else {}
    return store.config["review_days"][review.get("volatility", "slow")][review.get("consequence", "low")]


def _target_record(store, item: dict) -> dict:
    _, path = store._record_path(item.get("target"))
    if path is None:
        return {}
    record, _ = split_record_file(read_text(path))
    return record if isinstance(record, dict) else {}


def _last_verified(item: dict, statement, at: str):
    """A qualifying source: the reviewer's statement or evidence, stamped
    system_of_record or principal_statement by what the kernel recomputes
    for it. Never a fixed class: a stored statement reads as agent_report at
    most in this version (choice 19), so it never qualifies. None when
    nothing qualifies: last_verified is then not written."""
    if statement is not None and statement.get("authority") in auth.TOP_CLASSES:
        return {"at": at, "source_ref": statement["ref"], "authority": statement["authority"], "basis": "live"}
    for e in item.get("evidence") or []:
        if e.get("authority") in auth.TOP_CLASSES:
            return {"at": at, "source_ref": e["ref"], "authority": e["authority"], "basis": "live"}
    return None


def _as_source(e: dict) -> dict:
    """An evidence item as a record source. Only evidence the gate re-read at
    apply with the digest a person reviewed reaches here; anything without a
    digest is refused, never written. The class is restamped by the kernel
    when the record is written."""
    if "unverified" in e or not isinstance(e.get("sha256"), str) or not _HEX.match(e["sha256"]):
        raise Refused("evidence %s has no reviewed digest; it is never written as a source" % e.get("ref"))
    src = {k: e[k] for k in ("ref", "select", "quote", "sha256", "observed_at") if k in e}
    if e.get("authority") == "untrusted":
        src["authority"] = "untrusted"
    return src


def _statement_source(statement: dict) -> dict:
    """A person's review statement as a source: its quote is its span."""
    from .spans import span_digest

    return {"ref": statement["ref"], "authority": statement["authority"], "observed_at": statement["observed_at"],
            "quote": statement["quote"], "sha256": span_digest(statement["quote"])}


def _check_record(store, record: dict, body: str, active=True) -> dict:
    from .store import CaptureRejected, impossible_dates, policy_findings

    if credential_findings(record, body):
        raise Refused("the result would hold credential-shaped content")
    if active:
        try:
            record = store.stamp_authority(record)
        except CaptureRejected as exc:
            raise Refused(str(exc)) from None
    errors = store._validate_for_profile(record) + impossible_dates(record)
    if active:
        errors += policy_findings(record, store.config["profile"])[0]
    if errors:
        raise Refused("the result fails the %s profile: %s" % (store.config["profile"], "; ".join(errors)))
    return record


def _retire(store, record, body, changes) -> tuple:
    retired = dict(record, **changes)
    for k, v in list(changes.items()):
        if v is None:
            retired.pop(k, None)
    _check_record(store, retired, body, active=False)
    return retired


def _new_read(store, rids) -> list:
    """What a stale item's records read as now, for the result and the
    receipt. A sensitive record, or one that cannot be parsed, is left
    out: no digest of it, and none of its text, reaches a committed file
    (choice 93)."""
    from .spans import file_digest
    from .store import unsafe_id, valid_id

    out = []
    for r in rids:
        if not isinstance(r, str):
            continue
        path = store._record_path(r)[1] if valid_id(r) and not unsafe_id(r) else None
        try:
            data = path.read_bytes() if path is not None else None
        except OSError:
            data = None
        if data is None:
            out.append({"id": r, "sha256": None})
            continue
        try:
            record, _ = split_record_file(data.decode("utf-8"))
        except (UnicodeDecodeError, RecordFileError, ValueError):
            record = None
        if isinstance(record, dict) and record.get("sensitive", False) is False:
            out.append({"id": r, "sha256": file_digest(data)})
    return out


@refuses_unfinished_restore
def plan_writes(store, item: dict, shown: dict, run: str) -> list:
    """[(path, new text or None)] that applying one gated item would write.
    Raises Refused when the result could not be written."""
    from .store import RECORD_DIRS

    rid = item["target"]
    d, path = store._record_path(rid)
    record, body = split_record_file(read_text(path))
    now = store.clock()
    today, at = now.date(), _ts(store)
    statement = shown.get("review_source")
    action = item["action"]
    history = store.root / "history" / (rid + ".md")
    out = []
    if action == "confirm":
        lv = _last_verified(item, statement, at)
        if lv is None and statement is None:
            raise Refused("a confirm needs a qualifying source or a person's statement")
        review = dict(record["review"], next_review=(today + timedelta(days=_interval(store, record))).isoformat())
        if lv is not None:
            review["last_verified"] = lv
        # else: a person checked it and moves the date; with no source that
        # qualifies, last_verified is not written (DESIGN section 4).
        out.append((path, render_record_file(_check_record(store, dict(record, review=review), body), body)))
    elif action == "down_weight":
        retrieval = dict(record.get("retrieval") or {})
        retrieval["down_weight"] = {"factor": item["factor"], "reason": item["reason"], "at": at}
        out.append((path, render_record_file(_check_record(store, dict(record, retrieval=retrieval), body), body)))
    elif action == "amend":
        sources = [dict(s) for s in record.get("sources") or []]
        for e in item.get("evidence") or []:
            src = _as_source(e)
            same = [i for i, s in enumerate(sources) if s.get("ref") == src["ref"]]
            if any(sources[i].get("select") == src.get("select") for i in same):
                continue
            if same:
                sources[same[0]] = src     # a repaired selector on the same locator
            else:
                sources.append(src)
        out.append((path, render_record_file(_check_record(store, dict(record, sources=sources), body), body)))
    elif action in ("supersede", "repoint"):
        problem = gt.successor_dates_problem(record, item, today)
        if problem:
            raise Refused(problem)
        end, _ = gt.successor_dates(record, item, today)
        succ_id, succ_text = _successor(store, item, record, statement, run, today, at)
        retired = _retire(store, record, body, {"status": "superseded", "superseded_by": succ_id, "valid_to": end})
        out += [(path, None), (history, render_record_file(retired, body)),
                (store.root / "records" / (succ_id + ".md"), succ_text)]
    elif action == "merge":
        start = record.get("valid_from")
        end = today.isoformat() if not start or start <= today.isoformat() else start
        retired = _retire(store, record, body,
                          {"status": "superseded", "superseded_by": item["survivor"], "valid_to": end})
        out += [(path, None), (history, render_record_file(retired, body))]
    elif action == "retract":
        evidence = [_as_source(e) for e in item.get("evidence") or []]
        if statement is not None:
            evidence.append({"ref": statement["ref"], "authority": statement["authority"],
                             "observed_at": statement["observed_at"], "quote": statement["quote"]})
        if not evidence:
            raise Refused("a retraction needs evidence or a person's statement")
        retired = _retire(store, record, body, {
            "status": "retracted", "valid_to": None, "superseded_by": None,
            "retraction": {"at": at, "kind": item["kind"], "reason": item["reason"], "evidence": evidence}})
        out += [(path, None), (history, render_record_file(retired, body))]
    else:
        raise Refused("%s writes nothing" % action)
    for p, text in out:
        if text is not None and p != path and p.exists():
            raise Refused("%s exists already; ids are never reused" % p.relative_to(store.root).as_posix())
    return out


def _successor(store, item, record, statement, run, today, at) -> tuple:
    from .store import CaptureRejected

    succ = item["successor"]
    holder = store.active_holder(record["subject"], store.scope_key(record))
    if holder not in (None, record["id"]):
        raise Refused("another active record (%s) holds the subject" % holder)
    claim = succ["claim"]
    if store.retracted_claim(claim):
        raise Refused("a retracted record held this claim; it is not captured again")
    rid = succ.get("id") or store._generate_id(record["subject"])
    if rid in store._taken_ids():
        raise Refused("id %s is already used in this store" % rid)
    sources = [_as_source(e) for e in item.get("evidence") or []]
    if not sources and statement is not None:
        # A person's own supersede (a flag's resolution) rests on their statement.
        sources = [_statement_source(statement)]
    if not sources:
        raise Refused("a successor needs at least one source")
    review = {k: record["review"][k] for k in ("volatility", "consequence") if k in (record.get("review") or {})}
    review["next_review"] = (today + timedelta(days=_interval(store, record))).isoformat()
    lv = _last_verified(item, statement, at)
    if lv is not None:
        review["last_verified"] = lv
    new = {
        "schema_version": 1, "id": rid, "type": record.get("type", "semantic"), "mode": succ["mode"],
        "subject": record["subject"], "claim": claim, "stance": "asserted", "scope": record.get("scope"),
        "status": "active", "valid_from": gt.successor_dates(record, item, today)[1],
        "recorded_at": at, "supersedes": [record["id"]], "sources": sources, "review": review,
        "created_by": {"runtime": store.runtime, "run_id": run, "principal": store.config["principal"]},
    }
    for k in ("event_stage", "invalidated_if", "entities", "access"):
        if k in record:
            new[k] = copy.deepcopy(record[k])
    if new["scope"] is None:
        new.pop("scope")
    if any(s.get("authority") == "untrusted" or auth.is_external_ref(s["ref"]) for s in sources):
        new["stance"] = "reported"
    if succ["mode"] == "pointer":
        try:
            new["pointer"], _ = store._capture_pointer(succ["pointer"], store.source_root(), claim)
        except CaptureRejected as exc:
            raise Refused("the successor's pointer: %s" % exc) from None
    body = succ.get("body") or ""
    return rid, render_record_file(_check_record(store, new, body), body)


# ------------------------------------------------------------ apply


@dataclass
class ApplyResult:
    run: str
    applied: list = field(default_factory=list)
    stale: list = field(default_factory=list)
    refused: list = field(default_factory=list)
    receipt: object = None
    written: list = field(default_factory=list)


def _strip(item: dict) -> dict:
    return {k: v for k, v in item.items() if k not in _KERNEL_ONLY}


def _derivation_problem(data: dict, item: dict, iid: str):
    """Why an accepted item is not what the run proposed, or None."""
    run_items = {i.get("id"): i for i in data["items"] if isinstance(i, dict)}
    base = run_items.get(iid)
    if base is None or item.get("id") != iid:
        return "the run has no item %s" % iid
    if "resolved_from" not in item:
        mine = {k: v for k, v in item.items() if k != "review_source"}
        return None if mine == base else "the payload differs from the proposal in the run"
    if item["resolved_from"] != iid or base.get("action") != "flag":
        return "the resolution does not name its flag"
    if malformed(base):
        return "the flag it resolves is malformed"
    drop = ("review_source", "resolved_from", "held_for_person", "id", "review_tier")
    mine = {k: v for k, v in item.items() if k not in drop}
    if isinstance(base.get("original"), dict):
        theirs = {k: v for k, v in base["original"].items() if k not in drop}
        if mine == theirs:
            return None
    # A person's own change: retract, supersede or confirm on a record the
    # flag is about, resting on their statement and nothing else.
    keys = {"id", "action", "target", "base_sha256", "evidence", "resolved_from", "held_for_person",
            "review_source"}
    action = item.get("action")
    extra = {"retract": {"kind", "reason"}, "supersede": {"successor"}, "confirm": set()}.get(action)
    succ = item.get("successor")
    if (extra is None or item.get("evidence") != [] or item.get("target") not in flag_records(base)
            or not set(item) <= keys | extra
            or (action == "retract" and item.get("kind") not in ("never_true", "withdrawn"))
            or (action == "supersede" and (not isinstance(succ, dict) or set(succ) - {"claim", "mode"}
                                           or succ.get("mode") != "value"))):
        return "the payload differs from the flag it resolves"
    return None


def _applied_already(store, run, sha) -> bool:
    for p in store._receipt_paths():
        if not p.name.endswith("-apply.json"):
            continue
        try:
            data = json.loads(read_text(p))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("run") == run and data.get("review_sha256") == sha:
            return True
    return False


def apply(store, run: str, confirm: str) -> ApplyResult:
    if not isinstance(confirm, str) or not _HEX.match(confirm):
        raise _err("--confirm takes the review digest that `tendmem review` printed")
    with store._lock():
        store._require_receipted_config()
        epoch = store._read_begin()
        data = load_run(store, run)
        match = [(seq, path, d) for seq, path, d in load_decisions(store, run) if file_digest(path) == confirm]
        if not match:
            raise _err("no review of run %s has that digest; nothing was applied" % run)
        seq, dpath, decision = match[0]
        if _applied_already(store, run, confirm):
            raise _err("review %d of run %s was already applied" % (seq, run))
        ctx = gt.GateContext.for_apply(store, data.get("curator", ""), {
            "run": run, "seq": seq, "by": decision.get("by"), "statements": decision.get("statements") or {}})
        result = ApplyResult(run)
        before, created = {}, []
        try:
            for entry in decision.get("accepted") or []:
                iid = entry.get("id") if isinstance(entry, dict) else None
                item = entry.get("item") if isinstance(entry, dict) else None
                if not isinstance(item, dict) or digest(item) != entry.get("digest"):
                    result.refused.append({"id": iid, "reasons": ["the payload differs from the reviewed one "
                                                                  "(item digest)"]})
                    continue
                problem = _derivation_problem(data, item, iid)
                if problem:
                    result.refused.append({"id": iid, "reasons": [problem]})
                    continue
                if item.get("action") == GONE:
                    # It writes nothing. A record it bound changed since the
                    # pass read it: the report is stale and the label stays.
                    why = flag_stale(store, item)
                    if why:
                        # A malformed report's fields are not read.
                        result.stale.append({"id": iid, "reasons": ["%s is stale: %s" % (iid, why)],
                                             "new_read": [] if isinstance(why, Malformed)
                                             else _new_read(store, item["records"])})
                    else:
                        result.applied.append(iid)
                    continue
                flag = next((i for i in data["items"] if isinstance(i, dict) and i.get("id") == iid), {})
                stale = None
                if "resolved_from" in item:
                    # An escalated flag is a person's to resolve against the
                    # records as they are now; the item's own digests bind it.
                    state, why = flag_state(store, run, flag)
                    stale = why if state in ("closed", "needs_recheck") else None
                if stale:
                    # A record the flag bound changed, moved or went since
                    # review: the flag goes back for a new pass.
                    result.stale.append({"id": iid, "reasons": ["flag %s is stale: %s" % (iid, stale)],
                                         "new_read": [] if isinstance(stale, Malformed)
                                         else _new_read(store, flag_records(flag))})
                    continue
                gated = gt.check(store, _strip(item), ctx)
                if gated.outcome == gt.STALE:
                    result.stale.append({"id": iid, "reasons": gated.reasons, "new_read": gated.new_read})
                    continue
                if gated.outcome != gt.PASS:
                    result.refused.append({"id": iid, "reasons": gated.reasons})
                    continue
                try:
                    writes = plan_writes(store, gated.item, item, run)
                except (Refused, RecordFileError, OSError) as exc:
                    result.refused.append({"id": iid, "reasons": [str(exc)]})
                    continue
                except (KeyError, TypeError, ValueError, AttributeError) as exc:
                    # A malformed item is refused on its own; it never
                    # aborts the rest of the review.
                    result.refused.append({"id": iid, "reasons": ["the item is malformed: %s" % type(exc).__name__]})
                    continue
                store._read_end(epoch)
                for p, text in writes:
                    if p not in before:
                        before[p] = p.read_bytes() if p.exists() else None
                    if text is None:
                        os.remove(p)
                    else:
                        p.parent.mkdir(parents=True, exist_ok=True)
                        replace_file(p, text.encode("utf-8"))
                result.applied.append(iid)
            paths = list(before)
            receipt = store._write_receipt({
                "kind": "apply", "run": run, "review_seq": seq, "review_sha256": confirm, "by": store.runtime,
                "approver": decision.get("by"), "applied": result.applied,
                "stale": [{"id": s["id"], "new_read": s["new_read"]} for s in result.stale],
                "refused": [{"id": r["id"], "count": len(r["reasons"])} for r in result.refused],
                "files": {p.relative_to(store.root).as_posix(): (file_digest(p) if p.exists() else None)
                          for p in paths},
            }, created=created)
            result.receipt = receipt
            # A new record resting on a registered span the kernel read live
            # gets the witness capture writes, in the same commit, so a later
            # change to that span serves it labelled (choice 57, DESIGN test 23).
            for p in paths:
                if before[p] is None and p.parent == store.root / "records" and p.exists():
                    witness = store._witness_payload(split_record_file(read_text(p))[0])
                    if witness:
                        store._write_receipt(witness, created=created)
            store._commit(paths + created, "tendmem apply: run %s review %d\n\napplied: %s\nstale: %d\n"
                          "refused: %d\nreview-sha256: %s"
                          % (run, seq, ", ".join(result.applied) or "none", len(result.stale),
                             len(result.refused), confirm))
        except BaseException:
            store._unstage(list(before) + created)
            for p, old in before.items():
                if old is None:
                    if p.exists():
                        os.remove(p)
                else:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    replace_file(p, old)
            for p in created:
                if p.exists():
                    os.remove(p)
            raise
        result.written = list(before)
        return result


# ------------------------------------------------------------ show


@refuses_unfinished_restore
def show(store, run: str, fmt: str = "text"):
    data = load_run(store, run)
    done = decided(store, run)
    if fmt == "json":
        return {"run": run, "curator": data.get("curator"), "items": data["items"],
                "rejected": data.get("rejected") or [], "decided": done}
    out = ["[run %s | curator %s | %d items | %d rejected by the gate]"
           % (run, data.get("curator"), len(data["items"]), len(data.get("rejected") or []))]
    for item in data["items"]:
        out += _render_item(store, item, done.get(item.get("id")) if isinstance(item, dict) else None,
                            fmt == "diff", run)
    for r in data.get("rejected") or []:
        out.append("[gate rejected | %s %s | %s | target %s]" % (r.get("origin"), r.get("index"), r.get("action"),
                                                               r.get("target")))
        out += ["  " + reason for reason in r.get("reasons") or []]
    return visible("\n".join(out) + "\n")


def _render_item(store, item, decision, as_diff, run) -> list:
    # Every item that carries a flag's fields is shape-checked first.
    flagish = not isinstance(item, dict) or item.get("action") in ("flag", GONE) or any(
        k in item for k in ("cites", "records", "bound"))
    bad = malformed(item) if flagish else None
    if bad:
        # Shown as malformed; none of its fields is read.
        iid = item.get("id") if isinstance(item, dict) else None
        return ["", "[item %s | malformed: %s | %s]" % (str(iid).replace("|", "/"), bad,
                                                        "decided: %s" % decision if decision else "open")]
    head = ["item %s" % item.get("id"), item.get("action"), "target %s" % item.get("target"),
            "tier %s" % item.get("review_tier")]
    if item.get("downgraded_from"):
        head.append("was a %s" % item["downgraded_from"])
    if item.get("held_for_person"):
        head.append("needs a person's statement")
    if item.get("confidence"):
        head.append("confidence %s (the curator's own estimate)" % item["confidence"])
    head.append("decided: %s" % decision if decision else "open")
    lines = ["", "[" + " | ".join(str(h).replace("|", "/") for h in head) + "]"]
    if item.get("reasoning"):
        lines.append("  The curator wrote (not evidence): " + " ".join(item["reasoning"].split()))
    for reason in item.get("gate") or []:
        lines.append("  Gate: " + reason)
    for n, e in enumerate(item.get("evidence") or [], 1):
        what = e.get("unverified") and "not read: %s" % e["unverified"] or "%s, read %s" % (
            e.get("authority"), e.get("observed_at"))
        lines.append("  evidence %d: %s | %s" % (n, e.get("ref"), what))
        span = e.get("quote")
        if span:
            lines += ["    > " + line for line in span.split("\n")]
    for c in item.get("cites") or []:
        lines.append("  cites record %s (sha256 %s)" % (c.get("id"), c.get("sha256", "")[:12]))
    succ = item.get("successor") or (item.get("original") or {}).get("successor")
    if succ and not as_diff:
        lines.append("  successor claim: " + " ".join(succ.get("claim", "").split()))
    if as_diff and item.get("action") not in ("flag",):
        lines += _diff(store, item, run)
    elif as_diff and isinstance(item.get("original"), dict):
        lines.append("  if resolved as original:")
        lines += _diff(store, dict(item["original"], target=item["target"]), run)
    return lines


def _diff(store, item, run) -> list:
    try:
        writes = plan_writes(store, item, item, run)
    except (Refused, RecordFileError, OSError, KeyError, TypeError) as exc:
        return ["  (no diff: %s)" % exc]
    lines = []
    for p, text in writes:
        rel = p.relative_to(store.root).as_posix()
        old = read_text(p) if p.exists() else ""
        new = text or ""
        lines += ["  " + line.rstrip("\n") for line in difflib.unified_diff(
            old.splitlines(True), new.splitlines(True), "a/" + rel if old else "/dev/null",
            "b/" + rel if text is not None else "/dev/null")]
    return lines
