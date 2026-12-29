"""The optional `pattern` curator: recurring friction with no record yet.

The kernel makes no model call. `select_known` gives the runtime the
subjects and claims the store already holds, so its model can tell new
friction from friction a record covers. The runtime proposes `add` items,
each resting on at least two spans the kernel reads and digests itself, in
at least two different files (one correction seen once is not a pattern).
The gate checks them like any other proposal; a person reviews and a
separate apply writes the record (DESIGN section 5).

An add never carries authority, access, hot delivery, lineage or a
procedural type from the runtime: the kernel builds the record from the
subject, the claim and the verified spans, and stamps it. A turn or a model
inference alone cannot make a trusted rule.
"""
from __future__ import annotations

import copy
from datetime import timedelta

from . import proposals, textsafe
from .proposals import digest

# Only semantic: an episodic record needs an event stage, and a recurring
# correction is a standing fact, not an event; procedural is a rule.
ADD_TYPES = ("semantic",)
RECORD_KEYS = {"subject", "claim", "type"}
MIN_EVIDENCE = 2
MAX_SUBJECT = 200
MAX_CLAIM = 1000


def add_digest(payload: dict) -> str:
    """What an add's base_sha256 binds: the proposed record payload."""
    return digest(payload)


def add_shape_ok(item: dict) -> bool:
    """Stored-shape rules between an add's fields (proposals._item_shape)."""
    payload = item.get("record")
    evidence = item.get("evidence") or []
    # Only string refs count: a list or dict ref fails the shape check
    # instead of raising, so one malformed run is refused, not fatal.
    refs = {e["ref"] for e in evidence if isinstance(e, dict) and isinstance(e.get("ref"), str)}
    return (isinstance(payload, dict) and item.get("base_sha256") == add_digest(payload)
            and item.get("origin") == "runtime" and "cites" not in item
            and len(evidence) >= MIN_EVIDENCE and len(refs) >= MIN_EVIDENCE
            and all(isinstance(e, dict) and "select" in e and "unverified" not in e for e in evidence)
            and payload.get("type", "semantic") in ADD_TYPES)


def subject_key(subject) -> str:
    return textsafe.fold(subject) if isinstance(subject, str) else ""


# ------------------------------------------------------------ selection


def _shown(store, record, lookup, memo) -> bool:
    """True when a runtime may read this record: it is not sensitive and has
    no reader list, its own or inherited through access-inheritance."""
    from .access import read_problem

    return (not record.get("sensitive")
            and not (isinstance(record.get("access"), dict) and "readers" in record["access"])
            and not read_problem(store, record, lookup=lookup, memo=memo))


def select_known(store, budget) -> dict:
    """The records a runtime compares new friction against: id, subject,
    type and claim of each eligible, non-sensitive record with no reader
    list, inside the pass budget. A record restricted to readers (or to
    none), directly or inherited through access-inheritance, is left out:
    the runtime is not among its readers. No body,
    source, quote or reader list. Reads no source."""
    from .curate import _tokens, priority

    today = store.today()
    lookup, memo = store._lookup(store._new_read_memo()), {}
    # The kernel's default-read check, as the other curators use, so a
    # record that inherits a reader list is left out too.
    pool = [(rid, found) for rid, found in store.iter_eligible()
            if "sensitive" not in found.labels and _shown(store, found.record, lookup, memo)]
    pool.sort(key=lambda row: priority(row[1].record, False, today))
    selected, not_reached, used = [], [], 0
    for rid, found in pool:
        rec = found.record
        entry = {"id": rid, "base_sha256": found.sha256, "material": "",
                 "record": {k: rec[k] for k in ("id", "subject", "type", "claim") if k in rec}, "body": ""}
        size = _tokens(entry)
        if not_reached or len(selected) >= budget["records"] or used + size > budget["tokens"]:
            not_reached.append(rid)
            continue
        used += size
        selected.append(entry)
    return {"selected": selected, "not_reached": not_reached, "renewable": [], "reads": 0, "tokens": used,
            "budget": budget, "rechecks": [], "rechecks_shown": []}


# ------------------------------------------------------------ the record


def adds_need_readers(store) -> bool:
    """True when the store's profile requires a reader list on every
    non-sensitive record (strict). An add never sets one, so no add can
    pass there."""
    return any("missing" in e and "access" in e for e in store._validate_for_profile({}))


def payload_problem(payload) -> str | None:
    """Why a proposed record payload is unusable, or None."""
    if not isinstance(payload, dict) or set(payload) - RECORD_KEYS or not {"subject", "claim"} <= set(payload):
        return "an add's record is an object with subject, claim and optionally type, and nothing else"
    for key, limit in (("subject", MAX_SUBJECT), ("claim", MAX_CLAIM)):
        value = payload[key]
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            return "record.%s must be text of 1 to %d characters" % (key, limit)
    if payload.get("type", "semantic") not in ADD_TYPES:
        return "record.type is semantic: a correction is a standing fact, and a turn or model inference cannot add a rule"
    return None


COVERED = ("the store cannot take this add: something it holds, or once held, already covers the subject or the claim. "
           "A person can look it up")


def holder_problem(store, payload, *, for_runtime=False) -> str | None:
    """Why the store already covers this payload, or None. The reason a
    runtime is given names only a record it may read. For anything else, an
    erased claim included, it is COVERED, whichever it was."""
    from . import sidecar_capture
    from .erase import recaptured

    subject = payload["subject"]
    scope = store.scope_key({"subject": subject})
    why = "an active record already holds this subject; curate that record instead"
    again = "a retracted record held this claim; it is not added again"
    if for_runtime:
        # A reason it may read comes first, so the answer is the same whether
        # or not something hidden covers the add as well.
        covered = False
        for found, reason in ((store.active_holders(subject, scope), why),
                              (store.retracted_claims(payload["claim"]), again)):
            for rid in found:
                if _may_read(store, rid):
                    return reason
                covered = True
        return COVERED if (covered or sidecar_capture.sensitive_holder(store, subject, scope)
                           or recaptured(store, payload["claim"])[0] is not None) else None
    if store.active_holder(subject, scope) is not None or sidecar_capture.sensitive_holder(store, subject, scope):
        return why
    if store.retracted_claim(payload["claim"]) is not None:
        return again
    if recaptured(store, payload["claim"])[0] is not None:
        return "this claim was erased and that erase blocked recapture"
    return None


def _may_read(store, rid) -> bool:
    from .proposals import record_file
    from .recordfile import RecordFileError, read_text, split_record_file

    try:
        record, _ = split_record_file(read_text(record_file(store, rid)[1]))
    except (OSError, UnicodeDecodeError, RecordFileError, AttributeError, TypeError):
        return False
    return isinstance(record, dict) and _shown(store, record, store._lookup(store._new_read_memo()), {})


def _proposer(store, run) -> str:
    """The runtime that proposed this run, from its counted pass receipt.
    With none that can be used, the one writing now."""
    if not proposals.RUN_RE.fullmatch(run):  # the gate's trial build, before there is a run
        return store.runtime
    names = {data.get("runtime") for _, data in store.counted_receipts()[0]
             if isinstance(data, dict) and data.get("kind") == "pass" and data.get("run") == run}
    name = names.pop() if len(names) == 1 else None
    return name if isinstance(name, str) and name else store.runtime


def build_record(store, item: dict, run: str) -> tuple:
    """(id, record, body) for an accepted add: the subject and claim it
    proposed, the evidence the gate verified as sources, and nothing else
    from the runtime. The caller validates and stamps it."""
    from . import authority as auth
    from .review import _as_source, _interval

    payload = item["record"]
    now = store.clock()
    today = now.date()
    from .store import _ts

    at = _ts(now)
    sources = [_as_source(e) for e in item.get("evidence") or []]
    record = {
        "schema_version": 1, "id": item["target"], "type": payload.get("type", "semantic"), "mode": "value",
        "subject": payload["subject"], "claim": payload["claim"], "stance": "asserted",
        "scope": dict(store.config["scope"]), "status": "active",
        "valid_from": today.isoformat(), "recorded_at": at, "sources": copy.deepcopy(sources),
        # It stops holding when a place it was seen no longer says so.
        "invalidated_if": [{"kind": "source_changed", "ref": ref,
                            "detail": "This place no longer records the correction."}
                           for ref in dict.fromkeys(s["ref"] for s in sources)],
        "review": {"volatility": "slow", "consequence": "low"},
        "created_by": {"runtime": _proposer(store, run), "run_id": run, "principal": store.config["principal"]},
    }
    record["review"]["next_review"] = (today + timedelta(days=_interval(store, record))).isoformat()
    if any(s.get("authority") == "untrusted" or auth.is_external_ref(s["ref"]) for s in sources):
        record["stance"] = "reported"
    return item["target"], record, ""
