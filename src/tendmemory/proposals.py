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
import os
import re
import stat
from pathlib import Path

from .recordfile import read_text, write_text_lf

RUN_RE = re.compile(r"^\d{8}T\d{6}Z-[a-z]+-[a-z0-9]{6}$")
ITEM_RE = re.compile(r"^[a-z]+-\d{3}$")
REVIEW_REF_RE = re.compile(r"^review:(?P<run>[^/#]+)/(?P<seq>\d+)#(?P<item>[a-z]+-\d{3})$")
# The proposal actions (DESIGN section 5, Propose).
ACTIONS = ("confirm", "amend", "supersede", "retract", "repoint", "merge", "down_weight", "add", "flag")
# The curators whose runs live here: the passes (curate.CURATORS) and a
# person's or agent's direct request (`tendmem retract`). `migrate` keeps
# its own batches in proposals/ and reads them itself.
RUN_CURATORS = ("lint", "rot", "contradiction", "retract")
# How a person may resolve a flag (review.decide --resolve).
RESOLUTIONS = ("original", "retract:never_true", "retract:withdrawn", "confirm", "supersede")


class ProposalError(ValueError):
    """A run, item or decision record cannot be used. The message says why."""


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def digest(obj) -> str:
    return hashlib.sha256(canonical(obj)).hexdigest()


def file_digest(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def record_file(store, rid):
    """(directory, path) of the record file a curation or review read may
    open, or (None, None). The id passes the kernel's record-id check, and
    the file is read only when it is a regular file reached through no
    link: renewal's check (`Store._crosses_a_link` for every parent under
    the store, then the leaf itself), so a symlink or a junction, on the
    file or on a directory such as `records/`, is never followed."""
    from .store import unsafe_id, valid_id

    if not isinstance(rid, str) or not valid_id(rid) or unsafe_id(rid):
        return None, None
    d, path = store._record_path(rid)
    return (d, path) if path is not None and plain_file(store, path) else (None, None)


def plain_file(store, path) -> bool:
    """A regular file reached through no link from the store's root."""
    if store._crosses_a_link(path):
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode)


def record_digest(store, rid):
    """SHA-256 of a record file's bytes, wherever it lives, or None."""
    _, path = record_file(store, rid)
    return file_digest(path) if path is not None else None


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_lf(path, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def read_json(path: Path):
    return json.loads(read_text(path))


def run_dir(store, run: str) -> Path:
    if not isinstance(run, str) or not RUN_RE.match(run):
        raise ProposalError("not a run id")
    if run.split("-")[1] not in RUN_CURATORS:
        raise ProposalError("%s is not a curation run" % run)
    path = store.root / "proposals" / run
    if not (path / "proposals.json").is_file():
        raise ProposalError("no proposal run %s" % run)
    return path


class RunRefused(ProposalError):
    """A run with anything malformed in its stored files: its proposals,
    a decision record, or an apply receipt that names it. It is refused
    whole and nothing of it is read (choice 72)."""


def load_run(store, run: str) -> dict:
    """A run's proposals.json, with `decisions` ([(seq, path, record)] in
    order) and `reopened` (seq -> ids an apply returned stale or refused).
    Every stored document of the run is checked here, against the one
    shape table below, before any of it is used. Anything malformed, or any failure while
    checking, refuses the run whole (RunRefused)."""
    path = run_dir(store, run)
    where = "its proposals.json"
    try:
        data = read_json(path / "proposals.json")
        _proposals_shape(run, data)
        decisions = []
        for seq, p in decision_files(store, run):
            where = "decision record %d" % seq
            record = read_json(p)
            _decision_shape(run, seq, record)
            decisions.append((seq, p, record))
        where = "an apply receipt that names it"
        reopened = _reopened(store, run)
    except Exception:
        # Fail closed: a parse that recursed too deep, a key missing, a
        # type nobody expected. The reason is fixed text, never a stored value.
        raise RunRefused("run %s is refused: %s is malformed, so nothing of the run is read" % (run, where)) from None
    data["decisions"], data["reopened"] = decisions, reopened
    return data


def run_problem(store, run: str):
    """Why a run is refused, or None."""
    try:
        load_run(store, run)
    except RunRefused as exc:
        return str(exc)
    return None


def iter_runs(store):
    base = store.root / "proposals"
    for path in sorted(base.iterdir()) if base.is_dir() else []:
        if (path.is_dir() and RUN_RE.match(path.name) and path.name.split("-")[1] in RUN_CURATORS
                and (path / "proposals.json").is_file()):
            yield path.name


def decision_files(store, run: str) -> list:
    """[(seq, path)] in order."""
    ddir = store.root / "proposals" / run / "decisions"
    out = []
    for p in ddir.glob("*.json") if ddir.is_dir() else []:
        if p.stem.isdigit():
            out.append((int(p.stem), p))
    return sorted(out)


def load_decisions(store, run: str, data=None) -> list:
    """[(seq, path, record)] for every decision record of a run, checked
    with the run (load_run)."""
    return (data if data is not None else load_run(store, run))["decisions"]


def _reopened(store, run: str) -> dict:
    """seq -> ids an apply of that decision record returned stale or refused.
    Those items go back to review: nothing was written for them. A receipt
    that does not parse names no run and is skipped; one that names this
    run is checked for the fields read here, and a malformed one refuses
    the run (load_run)."""
    out = {}
    for p in store._receipt_paths():
        if not p.name.endswith("-apply.json"):
            continue
        try:
            data = json.loads(p.read_bytes().decode("utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict) or data.get("run") != run:
            continue
        _need(_int(data.get("review_seq")))
        ids = out.setdefault(data["review_seq"], set())
        for key in ("stale", "refused"):
            entries = data.get(key)
            _need(isinstance(entries, list))
            for e in entries:
                _need(isinstance(e, dict) and _item_id(e.get("id")))
                ids.add(e["id"])
    return out


def decided(store, run: str, data=None) -> dict:
    """item id -> how a review decided it (accepted, rejected, acknowledged).
    An accepted item that its apply returned stale or refused is open again.
    `data` is the run as load_run returned it, when the caller has it."""
    data = data if data is not None else load_run(store, run)
    out = {}
    for seq, _, record in data["decisions"]:
        for entry in record["accepted"]:
            if entry["id"] in data["reopened"].get(seq, ()):
                out.pop(entry["id"], None)
            else:
                out.setdefault(entry["id"], "accepted")
        for key in ("rejected", "acknowledged"):
            for iid in record[key]:
                out.setdefault(iid, key)
    return out


# ------------------------------------------------------------ stored shape
#
# The one shape authority for what a run stores (choice 72). Every field of
# every document is in a closed table: a key the table does not list, a
# required key that is missing, or a value of the wrong type or form makes
# the document malformed. Pure functions over parsed JSON; nothing here
# reads the store.


class _Bad(Exception):
    pass


def _need(ok) -> None:
    if not ok:
        raise _Bad()


_HEX64 = re.compile(r"^[0-9a-f]{64}$")
FLAG_REF_RE = re.compile(r"^\d{8}T\d{6}Z-[a-z]+-[a-z0-9]{6}#[a-z]+-\d{3}$")
# Changes the kernel applies; `add` passes no gate in this version, so no
# stored item carries it.
CHANGES = ("confirm", "amend", "supersede", "retract", "repoint", "merge", "down_weight")


def _text(v) -> bool:
    return isinstance(v, str)


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _hex(v) -> bool:
    return isinstance(v, str) and bool(_HEX64.match(v))


def _item_id(v) -> bool:
    return isinstance(v, str) and bool(ITEM_RE.match(v))


def _rid(v) -> bool:
    return isinstance(v, str) and record_id_ok(v)


def _one_of(*values):
    return lambda v: isinstance(v, str) and v in values


def _list(check, nonempty=False):
    return lambda v: isinstance(v, list) and (bool(v) or not nonempty) and all(check(x) for x in v)


def _object(required: dict, optional: dict = None):
    """A JSON object with exactly the required keys and any of the optional
    ones, each passing its check."""
    optional = optional or {}

    def check(v):
        if not isinstance(v, dict) or not set(required) <= set(v) or set(v) - set(required) - set(optional):
            return False
        return all((required.get(k) or optional[k])(x) for k, x in v.items())
    return check


# A selector and a pointer are any JSON object here: before the gate reads
# them at apply (selectors.validate, the pointer capture), they are only
# compared and copied.
_EVIDENCE = _object({"ref": lambda v: isinstance(v, str) and bool(v)},
                    {"select": lambda v: isinstance(v, dict), "quote": _text, "sha256": _text, "authority": _text,
                     "observed_at": _text, "unverified": _text})
_REVIEW_SOURCE = _object({"ref": _text, "observed_at": _text, "quote": _text, "authority": _text})

# Every field a stored item may carry, and its check.
FIELDS = {
    "id": _item_id, "action": _text, "target": _rid, "base_sha256": _hex, "reasoning": _text,
    "evidence": _list(_EVIDENCE), "confidence": _one_of("high", "medium", "low"),
    "review_tier": lambda v: _int(v) and 0 <= v <= 3, "origin": _one_of("kernel", "runtime", "request"),
    "gate": _list(_text), "held_for_person": lambda v: isinstance(v, bool),
    "valid_to": _text, "valid_from": _text,
    "successor": _object({"claim": _text, "mode": _one_of("value", "pointer")},
                         {"id": _rid, "pointer": lambda v: isinstance(v, dict), "body": _text}),
    "kind": _one_of("never_true", "withdrawn"), "reason": _text,
    "survivor": _rid, "survivor_sha256": _hex,
    "factor": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 1,
    "cites": _list(_object({"id": _rid, "sha256": _hex}), nonempty=True),
    "bound": _list(_object({"id": _rid, "material": _hex}), nonempty=True),
    "records": _list(_rid, nonempty=True), "recheck_of": lambda v: isinstance(v, str) and bool(FLAG_REF_RE.match(v)),
    "downgraded_from": _one_of(*CHANGES), "original": lambda v: isinstance(v, dict),
    "review_source": _REVIEW_SOURCE, "resolved_from": _item_id,
}
# Per action: (required, optional) beyond what every item of its kind has.
ACTION_KEYS = {
    "confirm": ((), ()),
    "amend": ((), ()),
    "supersede": (("successor",), ("valid_to", "valid_from")),
    "repoint": (("successor",), ("valid_to", "valid_from")),
    "retract": (("kind", "reason"), ()),
    "merge": (("survivor", "survivor_sha256"), ()),
    "down_weight": (("factor", "reason"), ()),
    "flag": (("reasoning",), ("cites", "bound", "downgraded_from", "original")),
}
# What every item of a kind has (required) and may have (optional).
ITEM_KEYS = {
    # an item in a run's proposals.json
    "run": (("id", "action", "target", "base_sha256", "evidence", "review_tier", "origin"),
            ("reasoning", "confidence", "gate", "held_for_person")),
    # a flag's original proposal, as the gate wrote it before turning it into a flag
    "original": (("action", "target", "base_sha256", "evidence", "review_tier"),
                 ("id", "reasoning", "confidence", "held_for_person")),
    # an accepted item in a decision record, as shown, with the person's statement
    "accepted": (("id", "action", "target", "base_sha256", "evidence", "review_tier", "origin"),
                 ("reasoning", "confidence", "gate", "held_for_person", "review_source")),
    # a person's resolution of a flag (review._resolution)
    "resolution": (("id", "action", "target", "base_sha256", "evidence", "resolved_from", "held_for_person",
                    "review_source"), ("reasoning", "confidence")),
}
GONE_KEYS = ("id", "action", "target", "recheck_of", "records", "origin", "held_for_person", "bound",
             "review_tier", "reasoning")


def _closed(item: dict, required, optional) -> None:
    _need(set(required) <= set(item) and not set(item) - set(required) - set(optional))
    for k, v in item.items():
        _need(FIELDS[k](v))


def _item_shape(item, kind: str) -> None:
    """The closed table for one stored item of a kind (ITEM_KEYS), and the
    rules between its fields."""
    _need(isinstance(item, dict))
    action = item.get("action")
    if action == GONE:
        _need(kind in ("run", "accepted"))
        _closed(item, GONE_KEYS + (("review_source",) if kind == "accepted" else ()), ())
        _need(item["held_for_person"] is True and item["target"] == item["records"][0])
        _need([b["id"] for b in item["bound"]] == item["records"])
        return
    _need(action in ACTION_KEYS and (action != "flag" or kind == "run"))
    required, optional = ITEM_KEYS[kind]
    more, maybe = ACTION_KEYS[action]
    _closed(item, required + more, optional + maybe)
    succ = item.get("successor")
    if succ is not None:
        _need(succ["mode"] == ("pointer" if action == "repoint" else "value") and ("pointer" in succ) == (
            action == "repoint"))
    if kind in ("accepted", "resolution"):
        # A person's statement goes with exactly the items held for one.
        _need(("review_source" in item) == (item.get("held_for_person") is True))
    if kind == "resolution":
        _need(item["resolved_from"] == item["id"] and item["held_for_person"] is True)
    if action == "flag":
        _need(("downgraded_from" in item) == ("original" in item))
        if "original" in item:
            _item_shape(item["original"], "original")
            _need(item["original"]["action"] == item["downgraded_from"] and item["original"].get(
                "id", item["id"]) == item["id"])
        if "bound" in item:
            _need([b["id"] for b in item["bound"]] == flag_record_ids(item))


_REJECTED = _object({"origin": _one_of("kernel", "runtime"), "index": _int,
                     "action": lambda v: v is None or _text(v), "target": lambda v: v is None or _text(v),
                     "reasons": _list(_text)})
_RECHECK = _object({"flag": FIELDS["recheck_of"], "outcome": _one_of("re-raised", "proposed", "gone-for-review",
                                                                     "pending"),
                    "items": _list(_item_id)})


def _proposals_shape(run: str, data) -> None:
    _need(isinstance(data, dict) and {"run", "curator", "items", "rejected"} <= set(data)
          and not set(data) - {"run", "curator", "items", "rejected", "rechecks"})
    _need(data["run"] == run and data["curator"] == run.split("-")[1])
    _need(isinstance(data["items"], list) and _list(_REJECTED)(data["rejected"]))
    _need("rechecks" not in data or _list(_RECHECK)(data["rechecks"]))
    for item in data["items"]:
        _item_shape(item, "run")
    ids = [i["id"] for i in data["items"]]
    _need(len(set(ids)) == len(ids))


_STATEMENT = _object({"by": _text, "at": _text, "text": _text}, {"confirms_successor": lambda v: v is True})


def _decision_shape(run: str, seq: int, data) -> None:
    _need(_object({"run": lambda v: v == run, "seq": lambda v: _int(v) and v == seq, "by": _text, "at": _text,
                   "accepted": lambda v: isinstance(v, list), "rejected": _list(_item_id),
                   "acknowledged": _list(_item_id), "statements": lambda v: isinstance(v, dict)})(data))
    _need(all(_item_id(k) and _STATEMENT(v) for k, v in data["statements"].items()))
    for entry in data["accepted"]:
        _need(_object({"id": _item_id, "digest": _hex, "item": lambda v: isinstance(v, dict)},
                      {"resolution": _text})(entry))
        _need(entry["item"].get("id") == entry["id"])
        if "resolution" in entry:
            head, at, target = entry["resolution"].partition("@")
            action, _, how = head.partition(":")
            _need(head in RESOLUTIONS and not (head == "original" and at) and (not at or record_id_ok(target)))
            if head == "original":
                # The flag's original proposal, as the person resolved it.
                _item_shape(entry["item"], "resolution")
            else:
                _need(entry["item"].get("action") == action)
                own = {"retract": ("kind", "reason"), "supersede": ("successor",), "confirm": ()}[action]
                _closed(entry["item"], ITEM_KEYS["resolution"][0] + own, ())
                _item_shape(entry["item"], "resolution")
                _need(action != "retract" or entry["item"]["kind"] == how)
                _need(not at or entry["item"]["target"] == target)
        else:
            _item_shape(entry["item"], "accepted")
    # Each statement is for an item this record accepts or resolves, and an
    # item carrying a person's statement as its source has it here, word
    # for word.
    accepted = {e["id"]: e["item"] for e in data["accepted"]}
    _need(set(data["statements"]) <= set(accepted))
    for iid, item in accepted.items():
        if "review_source" in item:
            _need(iid in data["statements"] and data["statements"][iid]["text"] == item["review_source"]["quote"])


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


_REJECTION = _object({"run": _text, "item": lambda v: v is None or _text(v), "action": _text, "target": _text, "evidence": _list(_text),
                      "at": _text})


def rejections(store) -> list:
    path = store.root / "rejections.jsonl"
    out = []
    try:
        text = read_text(path)
    except OSError:
        return out
    for line in text.splitlines():
        # A line that is not a rejection entry (closed shape) is not one:
        # skipped, never read further.
        try:
            entry = json.loads(line)
            if _REJECTION(entry):
                out.append(entry)
        except Exception:
            continue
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
        for r in data.get("rechecks", []):
            if r["outcome"] == "pending":
                out[r["flag"]] = out.get(r["flag"], 0) + 1
    return out


def _record(store, rid, snapshot=None):
    """(directory, record) wherever the record lives, or (None, None). A
    record in `snapshot` (id -> (directory, record, sha256), what a pass
    already read) is taken from it and not read again (choice 90)."""
    from .recordfile import RecordFileError, split_record_file

    if snapshot is not None and isinstance(rid, str) and rid in snapshot:
        return snapshot[rid][0], snapshot[rid][1]

    d, path = record_file(store, rid)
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


def record_id_ok(rid) -> bool:
    """The kernel's record-id check (store.valid_id and unsafe_id): an id
    that passes names a file inside the store and nowhere else."""
    from .store import unsafe_id, valid_id

    return valid_id(rid) and not unsafe_id(rid)


def flag_stale(store, flag, snapshot=None) -> str | None:
    """Why a flag (or gone report) no longer describes the store, or None:
    a record it bound (its target, and every record it cites) changed in
    substance (claim, status, validity window or supersession) since it was
    written. A flag written before material binding falls back to the file
    digests. Only for an item load_run accepted."""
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
        for r in data.get("rechecks", []):
            if r["outcome"] in CLOSING_RECHECKS:
                out.setdefault(r["flag"], run)
        gone = [i for i in data["items"] if i["action"] == GONE]
        if gone:
            done = decided(store, run, data)
            for i in gone:
                # Accepted by a person, and the records still as the pass
                # read them (its material digests).
                settled = done.get(i["id"]) == "accepted"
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
        gone = [i for i in data["items"] if i["action"] == GONE]
        if gone:
            done = decided(store, run, data)
            out |= {i["recheck_of"] for i in gone if i["id"] not in done and flag_stale(store, i, snapshot) is None}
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
        except ProposalError:
            continue
        done = decided(store, run, data)
        for item in data["items"]:
            if item["action"] == "flag" and item["id"] not in done:
                yield run, data["curator"], item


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
def refused_runs(store) -> list:
    """[(run, why)] for every run refused whole (doctor lists them)."""
    return [(run, why) for run, why in ((r, run_problem(store, r)) for r in iter_runs(store)) if why]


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
