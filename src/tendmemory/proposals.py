"""Proposal runs, review decisions and the rejection log (DESIGN sections 3 and 5).

    proposals/<run>/inputs.json          what the kernel selected and read for the pass
    proposals/<run>/proposals.json       every proposal that passed the gate, and every
                                         one it rejected, with the reasons
    proposals/<run>/decisions/<n>.json   a review: per decided item, the item exactly as
                                         shown, its digest, and any statement the
                                         reviewer supplied, keyed by item id
    rejections.jsonl                     declined proposals, so they are not raised again

A run id is `<UTC timestamp>-<curator>-<six random characters>`. One digest
form is used everywhere: SHA-256 over sorted-key, compact, UTF-8 JSON. A
decision record is bound by the digest of its file's bytes, which the kernel
writes in that same form, so `apply --confirm` names exactly one file.

Nothing here writes to records/ or history/, and nothing here commits: the
callers in curate.py and review.py hold the store lock and commit.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .recordfile import read_text, write_text_lf

RUN_RE = re.compile(r"^\d{8}T\d{6}Z-[a-z]+-[a-z0-9]{6}$")
ITEM_RE = re.compile(r"^[a-z]+-\d{3}$")
REVIEW_REF_RE = re.compile(r"^review:(?P<run>[^/#]+)/(?P<seq>\d+)#(?P<item>[a-z]+-\d{3})$")
# The proposal actions (DESIGN section 5, Propose).
ACTIONS = ("confirm", "amend", "supersede", "retract", "repoint", "merge", "down_weight", "add", "flag")


class ProposalError(ValueError):
    """A run, item or decision record cannot be used. The message says why."""


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def digest(obj) -> str:
    return hashlib.sha256(canonical(obj)).hexdigest()


def file_digest(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def record_digest(store, rid):
    """SHA-256 of a record file's bytes, wherever it lives, or None."""
    from .store import unsafe_id, valid_id

    if not valid_id(rid) or unsafe_id(rid):
        return None
    _, path = store._record_path(rid)
    return file_digest(path) if path is not None else None


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_lf(path, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def read_json(path: Path):
    return json.loads(read_text(path))


def run_dir(store, run: str) -> Path:
    if not isinstance(run, str) or not RUN_RE.match(run):
        raise ProposalError("not a run id")
    path = store.root / "proposals" / run
    if not (path / "proposals.json").is_file():
        raise ProposalError("no proposal run %s" % run)
    return path


def load_run(store, run: str) -> dict:
    """A run's proposals.json, every item checked once here (`item_problem`).
    An item that fails is moved out of `items` into `malformed` as an opaque
    entry (its id when that is an item id, its position, the reason), so no
    reader ever reads a field of it."""
    path = run_dir(store, run)
    try:
        data = read_json(path / "proposals.json")
    except (OSError, ValueError):
        raise ProposalError("run %s has an unreadable proposals.json" % run) from None
    if not (isinstance(data, dict) and data.get("run") == run and isinstance(data.get("items"), list)):
        raise ProposalError("run %s has a malformed proposals.json" % run)
    items, bad = [], []
    for n, item in enumerate(data["items"]):
        why = item_problem(item)
        if why:
            bad.append({"id": _usable_id(item), "position": n, "reason": why})
        else:
            items.append(item)
    data["items"], data["malformed"] = items, bad
    # The gate's rejections are shown as text: an entry that is not one is dropped.
    rejected = data.get("rejected")
    data["rejected"] = [r for r in rejected if isinstance(r, dict) and isinstance(r.get("reasons", []), list)
                        and all(isinstance(x, str) for x in r.get("reasons", []))] if isinstance(rejected, list) else []
    return data


def _usable_id(item):
    iid = item.get("id") if isinstance(item, dict) else None
    return iid if isinstance(iid, str) and ITEM_RE.match(iid) else None


def malformed_label(entry: dict) -> str:
    """How an opaque malformed entry is named: its id, else its position."""
    return entry["id"] if entry.get("id") else "%s %d" % (entry.get("where", "item at position"), entry["position"])


def iter_runs(store):
    base = store.root / "proposals"
    for path in sorted(base.iterdir()) if base.is_dir() else []:
        if path.is_dir() and RUN_RE.match(path.name) and (path / "proposals.json").is_file():
            yield path.name


def decision_files(store, run: str) -> list:
    """[(seq, path)] in order."""
    ddir = run_dir(store, run) / "decisions"
    out = []
    for p in ddir.glob("*.json") if ddir.is_dir() else []:
        if p.stem.isdigit():
            out.append((int(p.stem), p))
    return sorted(out)


def load_decisions(store, run: str) -> list:
    """[(seq, path, data)] for every readable decision record of a run, each
    accepted entry checked once here: an entry that is not {id, digest,
    item, resolution?} with an item that passes `item_problem` and has the
    entry's id is moved into `malformed` (opaque, as in load_run). The id
    lists keep only item ids, and a statement that is not text by and at
    someone is dropped."""
    out = []
    for seq, path in decision_files(store, run):
        try:
            data = read_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("run") == run and data.get("seq") == seq:
            out.append((seq, path, _checked_decision(data)))
    return out


def _checked_decision(data: dict) -> dict:
    accepted, bad = [], []
    raw = data.get("accepted")
    for n, e in enumerate(raw if isinstance(raw, list) else []):
        why = None
        if not isinstance(e, dict) or _usable_id(e) is None:
            why = "the entry has no item id"
        elif not isinstance(e.get("digest"), str) or not isinstance(e.get("resolution", ""), str):
            why = "the entry's digest or resolution is not text"
        else:
            why = item_problem(e.get("item"))
            if why is None and e["item"]["id"] != e["id"]:
                why = "the entry's item has another id"
        if why:
            bad.append({"id": _usable_id(e), "position": n, "where": "accepted entry", "reason": why})
        else:
            accepted.append(e)
    data["accepted"], data["malformed"] = accepted, bad
    for key in ("rejected", "acknowledged"):
        ids = data.get(key)
        data[key] = [i for i in ids if isinstance(i, str) and ITEM_RE.match(i)] if isinstance(ids, list) else []
    said = data.get("statements")
    data["statements"] = {k: v for k, v in said.items() if isinstance(k, str) and isinstance(v, dict) and all(
        isinstance(v.get(f), str) for f in ("by", "at", "text"))} if isinstance(said, dict) else {}
    return data


def _reopened(store, run: str) -> dict:
    """seq -> ids an apply of that decision record returned stale or refused.
    Those items go back to review: nothing was written for them."""
    out = {}
    for p in store._receipt_paths():
        if not p.name.endswith("-apply.json"):
            continue
        try:
            data = json.loads(p.read_bytes().decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("run") != run or not isinstance(data.get("review_seq"), int):
            continue
        ids = out.setdefault(data["review_seq"], set())
        for key in ("stale", "refused"):
            for e in data.get(key) or []:
                if isinstance(e, dict) and isinstance(e.get("id"), str):
                    ids.add(e["id"])
    return out


def decided(store, run: str) -> dict:
    """item id -> how a review decided it (accepted, rejected, acknowledged).
    An accepted item that its apply returned stale or refused is open again."""
    out = {}
    reopened = _reopened(store, run)
    for seq, _, data in load_decisions(store, run):
        for entry in data["accepted"]:
            if entry["id"] in reopened.get(seq, ()):
                out.pop(entry["id"], None)
            else:
                out.setdefault(entry["id"], "accepted")
        for key in ("rejected", "acknowledged"):
            for iid in data[key]:
                out.setdefault(iid, key)
    return out


# ------------------------------------------------------------ rejections


def _digests(item: dict) -> list:
    out = []
    for e in item.get("evidence") or []:
        if isinstance(e, dict) and isinstance(e.get("sha256"), str):
            out.append(e["sha256"])
    for c in item.get("cites") or []:
        if isinstance(c, dict) and isinstance(c.get("sha256"), str):
            out.append(c["sha256"])
    return sorted(set(out))


def rejection_key(item: dict) -> tuple:
    action = item.get("downgraded_from") or item.get("action")
    return action, item.get("target")


def append_rejection(store, run: str, item: dict) -> Path:
    """One line per declined proposal: ids, the action and evidence digests,
    never any text, so the log can sit in git."""
    path = store.root / "rejections.jsonl"
    action, target = rejection_key(item)
    entry = {"run": run, "item": item.get("id"), "action": action, "target": target,
             "evidence": _digests(item), "at": _now(store)}
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n")
    return path


def rejections(store) -> list:
    path = store.root / "rejections.jsonl"
    out = []
    try:
        text = read_text(path)
    except OSError:
        return out
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out


def repeats_rejection(store, item: dict):
    """The rejection entry this item repeats with no new evidence, or None."""
    action, target = rejection_key(item)
    mine = set(_digests(item))
    for entry in rejections(store):
        if entry.get("action") == action and entry.get("target") == target:
            theirs = set(entry.get("evidence") or [])
            if mine <= theirs:
                return entry
    return None


def _now(store) -> str:
    from .store import _ts

    return _ts(store.clock())


# ------------------------------------------------------------ open flags


# What a flag is about, for staleness: a record's claim, status, validity
# window and supersession. Metadata such as review dates is not material.
MATERIAL_KEYS = ("claim", "status", "valid_from", "valid_to", "superseded_by", "supersedes")
CLOSING_RECHECKS = ("re-raised", "proposed")
# A curator's report that a conflict is gone. It settles nothing on its
# own: it is a review item, and only a person accepting it closes the flag.
GONE = "conflict_gone"
# Passes that may be forced to recheck one flag. After that many pending
# attempts it escalates to a person and stops using curation budget.
MAX_FORCED_ATTEMPTS = 2


def recheck_attempts(store) -> dict:
    """flag ref -> passes that were forced to recheck it and left it pending."""
    out = {}
    for run in iter_runs(store):
        try:
            data = load_run(store, run)
        except ProposalError:
            continue
        for r in data.get("rechecks") or []:
            if isinstance(r, dict) and r.get("outcome") == "pending" and isinstance(r.get("flag"), str):
                out[r["flag"]] = out.get(r["flag"], 0) + 1
    return out


def _record(store, rid, snapshot=None):
    """(directory, record) wherever the record lives, or (None, None). A
    record in `snapshot` (id -> (directory, record, sha256), what a pass
    already read) is taken from it and not read again (choice 90)."""
    from .recordfile import RecordFileError, split_record_file
    from .store import unsafe_id, valid_id

    if snapshot is not None and isinstance(rid, str) and rid in snapshot:
        return snapshot[rid][0], snapshot[rid][1]

    if not isinstance(rid, str) or not valid_id(rid) or unsafe_id(rid):
        return None, None
    d, path = store._record_path(rid)
    if path is None:
        return None, None
    try:
        record, _ = split_record_file(read_text(path))
    except (OSError, UnicodeDecodeError, RecordFileError):
        return d, None
    return d, record if isinstance(record, dict) else None


def material_of(record: dict) -> str:
    """The material digest of a record object already read."""
    return digest({k: record.get(k) for k in MATERIAL_KEYS})


def material_digest(store, rid, snapshot=None):
    _, record = _record(store, rid, snapshot)
    if record is None:
        return None
    return material_of(record)


def flag_record_ids(flag: dict) -> list:
    """The records a flag is about: its target, then the records it cites."""
    out = [flag.get("target")]
    for c in flag.get("cites") or []:
        if isinstance(c, dict) and c.get("id") not in out:
            out.append(c.get("id"))
    return [i for i in out if isinstance(i, str)]


def bind_flag(store, flag: dict) -> list:
    """What a flag binds when it is written: each record's material digest."""
    return [{"id": rid, "material": material_digest(store, rid)} for rid in flag_record_ids(flag)]


# The type of every field a stored item may carry (a proposal's fields, as
# the gate checks them, and the kernel's own). A field is checked wherever
# it is present; bool is never taken for a number.
STORED_TYPES = {"id": str, "action": str, "target": str, "base_sha256": str, "reasoning": str, "evidence": list,
                "confidence": str, "review_tier": int, "valid_to": str, "valid_from": str, "successor": dict,
                "survivor": str, "survivor_sha256": str, "kind": str, "reason": str, "factor": (int, float),
                "cites": list, "review_source": dict, "resolved_from": str, "downgraded_from": str,
                "original": dict, "held_for_person": bool, "origin": str, "gate": list, "bound": list,
                "records": list, "recheck_of": str}
_NESTED_TYPES = {
    "evidence": {"ref": str, "select": dict, "quote": str, "sha256": str, "authority": str, "observed_at": str,
                 "unverified": str},
    "successor": {"id": str, "claim": str, "mode": str, "pointer": dict, "body": str},
    "review_source": {"ref": str, "observed_at": str, "quote": str, "authority": str},
}


def record_id_ok(rid) -> bool:
    """The kernel's record-id check (store.valid_id and unsafe_id): an id
    that passes names a file inside the store and nowhere else."""
    from .store import unsafe_id, valid_id

    return valid_id(rid) and not unsafe_id(rid)


def item_problem(item, top: bool = True) -> str | None:
    """Why a stored item (a run's, or a decision entry's) cannot be read, or
    None. Checked once, where proposal and decision files are loaded: an id
    that is an item id and an action the kernel knows, every field of its
    type, every record it names (target, survivor, successor, cites,
    records, bound) a usable record id, and, for a flag or gone report,
    the shape rules of `malformed`. `original` is checked the same way."""
    if not isinstance(item, dict):
        return "the item is not an object"
    if top and _usable_id(item) is None:
        return "its id is not an item id"
    if item.get("action") not in ACTIONS + (GONE,):
        return "its action is not one the kernel knows"
    for key, kind in STORED_TYPES.items():
        if key in item and (not isinstance(item[key], kind) or isinstance(item[key], bool) and kind is not bool):
            return "its %s is not of its type" % key
    for key, fields in _NESTED_TYPES.items():
        values = item.get(key, [])
        for v in values if isinstance(values, list) else [values]:
            if not isinstance(v, dict) or any(f in v and not isinstance(v[f], t) for f, t in fields.items()):
                return "its %s is not of its type" % key
    if not all(isinstance(g, str) for g in item.get("gate", [])):
        return "its gate reasons are not text"
    named = [item["target"]] + [item[k] for k in ("survivor",) if k in item]
    named += [item["successor"]["id"]] if "id" in item.get("successor", {}) else []
    named += [c.get("id") for c in item.get("cites", []) if isinstance(c, dict)]
    named += list(item.get("records", [])) + [b.get("id") for b in item.get("bound", []) if isinstance(b, dict)]
    if not all(record_id_ok(rid) for rid in named):
        return "it names something that is not a record id"
    if not all(isinstance(c, dict) and isinstance(c.get("sha256"), str) for c in item.get("cites", [])):
        return "its cites are not records with digests"
    if "original" in item:
        why = item_problem(item["original"], top=False)
        if why:
            return "its original proposal: " + why
    if item["action"] in ("flag", GONE):
        return malformed(item)
    return None


class Malformed(str):
    """A reason that says the item itself is malformed, not that a record
    changed. Callers test the type, never the text."""


def malformed(item) -> str | None:
    """Why a stored flag or gone report has the wrong shape, or None: the
    one check every reader of its `target`, `cites`, `records` and `bound`
    runs first, reading no field of an item it rejects. `target` is a
    record id; `cites`, when present, a list of records with ids;
    `records`, required on a gone report and checked wherever present, a
    list of record ids; `bound` a non-empty list of record ids with
    material digests, exactly the records the item is about (a flag's
    target then cites, a gone report's records). A gone report always
    carries `bound`; a flag without one (written before material binding)
    carries the file digests of its target and cites instead."""
    if not isinstance(item, dict) or not isinstance(item.get("target"), str):
        return "the flag is malformed"
    cites = item.get("cites", [])
    if not isinstance(cites, list) or not all(isinstance(c, dict) and isinstance(c.get("id"), str) for c in cites):
        return "the flag is malformed"
    gone = item.get("action") == GONE
    if gone or "records" in item:
        records = item.get("records")
        if not isinstance(records, list) or not records or not all(isinstance(r, str) for r in records):
            return "the flag is malformed"
    if "bound" in item:
        bound = item["bound"]
        if not isinstance(bound, list) or not bound or not all(
                isinstance(b, dict) and isinstance(b.get("id"), str) and isinstance(b.get("material"), str)
                for b in bound):
            return "the flag binds a malformed record"
        about = item["records"] if gone else flag_record_ids(item)
        if [b["id"] for b in bound] != about:
            return "the flag binds a malformed record"
    elif gone or not isinstance(item.get("base_sha256"), str) or not all(
            isinstance(c.get("sha256"), str) for c in cites):
        return "the flag binds a malformed record"
    return None


def flag_stale(store, flag, snapshot=None) -> str | None:
    """Why a flag (or gone report) no longer describes the store, or None:
    it is malformed (a `Malformed` reason), or a record it bound (its
    target, and every record it cites) changed in substance (claim, status,
    validity window or supersession) since it was written. A flag written
    before material binding falls back to the file digests."""
    bad = malformed(flag)
    if bad:
        return Malformed(bad)
    if "bound" in flag:
        for b in flag["bound"]:
            if material_digest(store, b["id"], snapshot) != b["material"]:
                return "record %s changed in substance since the flag was written" % b["id"]
        return None
    bound = [(flag["target"], flag["base_sha256"])] + [(c["id"], c["sha256"]) for c in flag.get("cites", [])]
    for rid, sha in bound:
        now = snapshot[rid][2] if snapshot is not None and rid in snapshot else record_digest(store, rid)
        if now != sha:
            return "record %s changed since the flag was written" % rid
    return None


def flag_ref(run: str, flag: dict) -> str:
    return "%s#%s" % (run, flag.get("id"))


def closed_rechecks(store, snapshot=None) -> dict:
    """flag ref -> the later run that settled its recheck: one that re-raised
    the flag or proposed a change, or a curator's `conflict_gone` item that
    a person accepted in review."""
    out = {}
    for run in iter_runs(store):
        try:
            data = load_run(store, run)
        except ProposalError:
            continue
        for r in data.get("rechecks") or []:
            if isinstance(r, dict) and r.get("outcome") in CLOSING_RECHECKS and isinstance(r.get("flag"), str):
                out.setdefault(r["flag"], run)
        gone = [i for i in data["items"] if isinstance(i, dict) and i.get("action") == GONE]
        if gone:
            done = decided(store, run)
            for i in gone:
                # Accepted by a person, and the records still as the pass
                # read them (its material digests).
                settled = done.get(i.get("id")) == "accepted" and isinstance(i.get("recheck_of"), str)
                if settled and flag_stale(store, i, snapshot) is None:
                    out.setdefault(i["recheck_of"], run)
    return out


def gone_in_review(store, snapshot=None) -> set:
    """Flag refs a curator reported gone that no review has decided yet."""
    out = set()
    for run in iter_runs(store):
        try:
            data = load_run(store, run)
        except ProposalError:
            continue
        gone = [i for i in data["items"] if isinstance(i, dict) and i.get("action") == GONE]
        if gone:
            done = decided(store, run)
            out |= {i["recheck_of"] for i in gone if i.get("id") not in done and isinstance(i.get("recheck_of"), str)
                    and flag_stale(store, i, snapshot) is None}
    return out


def flag_state(store, run: str, flag, closed=None, attempts=None, snapshot=None) -> tuple:
    """(state, reason). `open`: it still describes the store. `needs_recheck`:
    a record it binds changed in substance, every one is still active, and
    nothing has settled it (a pass re-raising it or proposing a change, or a
    person accepting a curator's `conflict_gone`); the label stays and the
    curator's next pass is forced to select its records.
    `recheck_escalated`: the same, after MAX_FORCED_ATTEMPTS forced passes
    left it pending; the label stays, a person decides it, and no pass is
    forced to select it any more. `closed`: otherwise."""
    from .store import ACTIVE_DIRS

    why = flag_stale(store, flag, snapshot)
    if why is None:
        return "open", None
    closed = closed_rechecks(store, snapshot) if closed is None else closed
    if isinstance(why, Malformed):
        return "closed", why
    if flag_ref(run, flag) in closed:
        return "closed", "settled by run %s" % closed[flag_ref(run, flag)]
    ids = flag_record_ids(flag)
    states = [_record(store, rid, snapshot) for rid in ids]
    if ids and all(
            d in ACTIVE_DIRS and r is not None and r.get("status") == "active" for d, r in states):
        attempts = recheck_attempts(store) if attempts is None else attempts
        if attempts.get(flag_ref(run, flag), 0) >= MAX_FORCED_ATTEMPTS:
            return "recheck_escalated", why
        return "needs_recheck", why
    return "closed", why


def _undecided_flags(store):
    for run in iter_runs(store):
        try:
            data = load_run(store, run)
            done = decided(store, run)
        except ProposalError:
            continue
        for item in data["items"]:
            # A malformed flag is yielded too: flag_state closes it.
            if (isinstance(item, dict) and item.get("action") == "flag"
                    and isinstance(item.get("id"), str) and item["id"] not in done):
                yield run, data.get("curator"), item


def _guarded(fn):
    from .store import refuses_unfinished_restore

    return refuses_unfinished_restore(fn)


@_guarded
def open_flags(store) -> dict:
    """target id -> [(run, item)] for every flag that passed the gate, no
    review has decided yet, and is open or needs a recheck (flag_state).
    Read from proposals/ and the decision records, which are canonical and
    tracked, so rebuilding derived data cannot change it."""
    out = {}
    closed, attempts = closed_rechecks(store), recheck_attempts(store)
    for run, _, item in _undecided_flags(store):
        if flag_state(store, run, item, closed, attempts)[0] in ("open", "needs_recheck", "recheck_escalated"):
            out.setdefault(item["target"], []).append((run, item))
    return out


@_guarded
def escalated_rechecks(store) -> list:
    """Flag refs whose recheck escalated to a person (doctor lists them)."""
    closed, attempts = closed_rechecks(store), recheck_attempts(store)
    return [flag_ref(run, item) for run, _, item in _undecided_flags(store)
            if flag_state(store, run, item, closed, attempts)[0] == "recheck_escalated"]


@_guarded
def needs_recheck(store, curator: str, snapshot=None) -> list:
    """[{"flag": ref, "records": ids}] the curator's next pass must select:
    every flag that needs a recheck, except one a person is reviewing a
    `conflict_gone` report on. A pass passes its snapshot, so the records it
    already read are not read again (choice 90)."""
    closed, held = closed_rechecks(store, snapshot), gone_in_review(store, snapshot)
    attempts = recheck_attempts(store)
    return [{"flag": flag_ref(run, item), "records": flag_record_ids(item),
             "attempt": attempts.get(flag_ref(run, item), 0) + 1}
            for run, who, item in _undecided_flags(store)
            if who == curator and flag_ref(run, item) not in held
            and flag_state(store, run, item, closed, attempts, snapshot)[0] == "needs_recheck"]


def _flag_class(item: dict, visible: dict) -> str | None:
    """The class of what a flag rests on, recomputed now (never the class
    the flag was written with). Evidence read from a local file is at most
    agent_report, as at recall (choice 19); anything else is untrusted. A
    flag about the store itself rests on the other records it cites. None
    when it rests on nothing the kernel can rank."""
    from . import authority as auth
    from .reader import is_local_ref

    classes = []
    for e in item.get("evidence") or []:
        if not isinstance(e, dict):
            continue
        local = is_local_ref(e.get("ref")) and "unverified" not in e
        classes.append("agent_report" if local and e.get("authority") != "untrusted" else "untrusted")
    for c in item.get("cites") or []:
        cid = c.get("id") if isinstance(c, dict) else None
        if cid != item.get("target") and cid in visible:
            classes.append(visible[cid])
    return auth.weakest(classes) if classes else None


@_guarded
def open_flag_labels(store, authority_on: bool, target_class: dict) -> dict:
    """target id -> labels for its recall frame (DESIGN section 5, Recall).
    `target_class` maps each record the caller may read now to its effective
    class. A flag shows only when every record it cites is in that map: a
    caller who cannot read all of them sees nothing of it. The label is the
    kernel's; the flag's own text never reaches a recall frame."""
    from . import authority as auth

    out = {}
    for target, flags in open_flags(store).items():
        if target not in target_class:
            continue
        labels = []
        for _, item in flags:
            cited = [c.get("id") for c in item.get("cites") or [] if isinstance(c, dict)]
            if any(cid not in target_class for cid in cited):
                continue
            if not authority_on:
                label = "claim pending review"
            else:
                cls = _flag_class(item, target_class)
                lower = cls is not None and auth.RANK[cls] < auth.RANK.get(target_class[target], 0)
                label = "lower-authority claim pending review" if lower else "open flag"
            if label not in labels:
                labels.append(label)
        if labels:
            out[target] = labels
    return out
