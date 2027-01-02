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

from . import audit_json
from .recordfile import read_text, write_text_lf

RUN_RE = re.compile(r"^\d{8}T\d{6}Z-[a-z]+-[a-z0-9]{6}$")
# An item id's number is written with at least three digits ("%03d"), and
# with as many more as the pass cap needs: no cap is too large for it.
ITEM_NUMBER = r"(?:\d{3}|[1-9]\d{3,})"
ITEM_RE = re.compile(r"^[a-z]+-%s$" % ITEM_NUMBER)
REVIEW_REF_RE = re.compile(r"^review:(?P<run>[^/#]+)/(?P<seq>\d+)#(?P<item>[a-z]+-%s)$" % ITEM_NUMBER)
# The proposal actions (DESIGN section 5, Propose).
ACTIONS = ("confirm", "amend", "supersede", "retract", "repoint", "merge", "down_weight", "add", "flag")
# The curators whose runs live here: the passes (curate.CURATORS) and a
# person's or agent's direct request (`tendmem retract` or a client proposal). `migrate` keeps
# its own batches in proposals/ and reads them itself.
RUN_CURATORS = ("lint", "rot", "contradiction", "pattern", "lineage", "retract", "propose")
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
    write_text_lf(path, json_text(data))


def json_text(data) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def read_json(path: Path):
    return audit_json.loads(read_text(path))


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
    """A run with anything malformed in its stored files: its proposals or
    a decision record. It is refused whole and nothing of it is read
    (choice 72)."""


def load_run(store, run: str, *, expected_digests=None, observed=None) -> dict:
    """A run's proposals.json, with `decisions` ([(seq, path, record)] in
    order). Every stored document of the run is checked here, against the one
    shape table below, before any of it is used. Anything malformed, or any failure while
    checking, refuses the run whole (RunRefused). A caller with counted
    receipts may also pin run-relative files to the bytes those receipts
    named. Verify and parse the very same bytes."""
    path = run_dir(store, run)
    pins = dict(expected_digests or {})

    def document(p):
        if not store._is_plain_file(p):
            raise ProposalError("not a plain run file")
        name = p.relative_to(path).as_posix()
        if name not in pins and observed is None:
            return read_json(p)
        raw = p.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        if observed is not None:
            observed[p] = sha
        if name in pins and sha != pins.pop(name):
            raise ProposalError("run file differs from its receipt")
        return audit_json.loads(raw.decode("utf-8"))

    where = "its proposals.json"
    try:
        data = document(path / "proposals.json")
        _proposals_shape(run, data)
        decisions = []
        directory = path / "decisions"
        if os.path.lexists(directory) and store._crosses_a_link(directory / "file"):
            raise ProposalError("not a plain decisions directory")
        for seq, p in decision_files(store, run):
            where = "decision record %d" % seq
            record = document(p)
            _decision_shape(run, seq, record)
            for entry in record["accepted"]:
                if entry.get("resolution") == "original":
                    flag = next(i for i in data["items"] if i["id"] == entry["id"])
                    _need(matches_saved_change(flag, entry["item"]))
            decisions.append((seq, p, record))
        if pins:
            where = "a receipted file"
            raise ProposalError("missing run file")
    except Exception:
        # Fail closed: a parse that recursed too deep, a key missing, a
        # type nobody expected. The reason is fixed text, never a stored value.
        raise RunRefused("run %s is refused: %s is malformed, so nothing of the run is read" % (run, where)) from None
    data["decisions"] = decisions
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


def decided(store, run: str, data=None, *, audit=None) -> dict:
    """Latest human decisions, excluding failures verified against their receipts."""
    from .review_queue import verified

    data = data if data is not None else load_run(store, run)
    if any(d["accepted"] for _, _, d in data["decisions"]):
        checked = verified(store, run, audit)
        if checked is not None and checked == data:
            return checked.decisions
    out = {}
    for _, _, record in data["decisions"]:
        for entry in record["accepted"]:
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
FLAG_REF_RE = re.compile(r"^\d{8}T\d{6}Z-[a-z]+-[a-z0-9]{6}#[a-z]+-%s$" % ITEM_NUMBER)
# Changes a flag may have been downgraded from. An `add` never is: the gate
# refuses an add it cannot pass, since a flag needs an existing record.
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

def valid_dependencies(edges) -> bool:
    """Validate both a proposed replacement and its persisted review copy."""
    from jsonschema import Draft202012Validator
    from .credentials import find_credentials
    from .schema import RECORD_SCHEMA
    from .sidecar import personal_data_shapes
    from .store import _has_traversal, unsafe_id

    if not isinstance(edges, list) or len(edges) > 32:
        return False
    for edge in edges:
        if not isinstance(edge, dict) or len(edge) != 1:
            return False
        key, value = next(iter(edge.items()))
        if (not isinstance(value, str) or not 1 <= len(value) <= 500 or value.strip() != value
                or not value.isprintable() or _has_traversal(value)
                or find_credentials(value) or personal_data_shapes(value)
                or (key == "record" and unsafe_id(value))):
            return False
    schema = {"$defs": RECORD_SCHEMA["$defs"], **RECORD_SCHEMA["properties"]["depends_on"]}
    return Draft202012Validator(schema).is_valid(edges)


BIND_TYPES = ("string", "number", "boolean", "null", "array", "object")
valid_binding = _object({"source": lambda i: _int(i) and i >= 0, "type": _one_of(*BIND_TYPES),
                         "preview_sha256": lambda s: isinstance(s, str) and bool(_HEX64.fullmatch(s))})

# A person's request about one record's startup line, never a curator's.
HOT_CHANGES = ("demote_hot", "promote_hot")


def hot_change(item):
    """Which startup line request an item is, or None."""
    return next((key for key in HOT_CHANGES if key in item), None)


# Every field a stored item may carry, and its check.
FIELDS = {
    "demote_hot": lambda value: value is True,
    "promote_hot": lambda value: value is True,
    "bind_json": valid_binding,
    "depends_on": valid_dependencies,
    # [old file, new file] for each source an amend replaces (review.amend_sources).
    "moves": _list(lambda v: isinstance(v, list) and len(v) == 2 and all(isinstance(x, str) and x for x in v),
                   nonempty=True),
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
    "downgraded_from": _one_of(*CHANGES),
    "report_for": lambda v: isinstance(v, str) and bool(FLAG_REF_RE.fullmatch(v)),
    "report_digest": _hex,
    "original": lambda v: isinstance(v, dict),
    "review_source": _REVIEW_SOURCE, "resolved_from": _item_id,
    # A pattern curator's new record: only what the runtime may propose. The
    # kernel builds every other field at apply (pattern.build_record).
    "record": _object({"subject": _text, "claim": _text}, {"type": _one_of("semantic")}),
}
# Per action: (required, optional) beyond what every item of its kind has.
ACTION_KEYS = {
    "confirm": ((), ()),
    "amend": ((), ("depends_on", "bind_json", "demote_hot", "promote_hot", "moves")),
    "supersede": (("successor",), ("valid_to", "valid_from")),
    "repoint": (("successor",), ("valid_to", "valid_from")),
    "retract": (("kind", "reason"), ()),
    "merge": (("survivor", "survivor_sha256"), ()),
    "down_weight": (("factor", "reason"), ()),
    "flag": (("reasoning",), ("cites", "bound", "downgraded_from", "original", "report_for", "report_digest")),
    # The target of an add is the id the kernel assigned to the new record,
    # and base_sha256 binds the proposed record payload (pattern.add_digest).
    "add": (("record", "reasoning"), ()),
}
# What every item of a kind has (required) and may have (optional).
ITEM_KEYS = {
    "original": (("action", "target", "base_sha256", "evidence"), ("reasoning", "confidence")),
    # an item in a run's proposals.json
    "run": (("id", "action", "target", "base_sha256", "evidence", "review_tier", "origin"),
            ("reasoning", "confidence", "gate", "held_for_person")),
    # an accepted item in a decision record, as shown, with the person's statement
    "accepted": (("id", "action", "target", "base_sha256", "evidence", "review_tier", "origin"),
                 ("reasoning", "confidence", "gate", "held_for_person", "review_source")),
    # a person's resolution of a flag (review._resolution)
    "resolution": (("id", "action", "target", "base_sha256", "evidence", "resolved_from", "held_for_person",
                    "review_source"), ("reasoning", "confidence")),
}


def _closed(item: dict, required, optional) -> None:
    _need(set(required) <= set(item) and not set(item) - set(required) - set(optional))
    for k, v in item.items():
        _need(FIELDS[k](v))


def _item_shape(item, kind: str) -> None:
    """The closed table for one stored item of a kind (ITEM_KEYS), and the
    rules between its fields."""
    _need(isinstance(item, dict))
    action = item.get("action")
    _need(action in ACTION_KEYS and (action != "flag" or kind == "run"))
    _need(action != "add" or kind in ("run", "accepted"))
    required, optional = ITEM_KEYS[kind]
    more, maybe = ACTION_KEYS[action]
    _closed(item, required + more, optional + maybe)
    if action == "add":
        from .pattern import add_shape_ok
        _need(add_shape_ok(item))
    if hot_change(item):
        _need(not all(key in item for key in HOT_CHANGES))
        _need(item.get("origin") == "request" and not item["evidence"] and item.get("held_for_person") is True
              and item.get("review_tier") == 3 and "bind_json" not in item and "depends_on" not in item)
    if "bind_json" in item:
        _need(item["origin"] == "request" and "depends_on" not in item
              and len(item["evidence"]) == 1 and "quote" not in item["evidence"][0])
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
        _need(("report_for" in item) == ("report_digest" in item))
        if "report_for" in item:
            _need("downgraded_from" not in item and item["origin"] == "kernel" and not item["evidence"])
            _need(len(item["cites"]) == 2 and len(flag_record_ids(item)) == 2)
            _need(item["cites"][0] == {"id": item["target"], "sha256": item["base_sha256"]})
        if "original" in item:
            original = item["original"]
            _item_shape(original, "original")
            _need(original["action"] == item.get("downgraded_from") and "cites" not in item)
            for key in ("target", "base_sha256", "evidence"):
                _need(canonical(original[key]) == canonical(item[key]))
        if "bound" in item:
            _need([b["id"] for b in item["bound"]] == flag_record_ids(item))


_REJECTED = _object({"origin": _one_of("kernel", "runtime"), "index": _int,
                     "action": lambda v: v is None or _text(v), "target": lambda v: v is None or _text(v),
                     "reasons": _list(_text)})
_RECHECK = _object({"flag": lambda v: isinstance(v, str) and bool(FLAG_REF_RE.match(v)),
                    "outcome": _one_of("re-raised", "proposed", "pending", "reported"),
                    "items": _list(_item_id)})


def _proposals_shape(run: str, data) -> None:
    _need(isinstance(data, dict) and {"run", "curator", "items", "rejected"} <= set(data)
          and not set(data) - {"run", "curator", "items", "rejected", "rechecks"})
    _need(data["run"] == run and data["curator"] == run.split("-")[1])
    _need(isinstance(data["items"], list) and _list(_REJECTED)(data["rejected"]))
    _need("rechecks" not in data or _list(_RECHECK)(data["rechecks"]))
    for item in data["items"]:
        _item_shape(item, "run")
        if hot_change(item):
            _need(data["curator"] == "propose")
        # Only the pattern curator adds, and it does nothing else.
        _need((item["action"] == "add") == (data["curator"] == "pattern"))
        if data["curator"] == "lineage":
            _need(item["action"] == "flag" and not item.get("evidence"))
            _need(len(item.get("cites", [])) == 2 and len(flag_record_ids(item)) == 2)
            _need({"id": item["target"], "sha256": item["base_sha256"]} in item["cites"])
    for report in (i for i in data["items"] if "report_for" in i):
        _need(data["curator"] == "contradiction" and len(data["items"]) == 1)
        _need(any(r == {"flag": report["report_for"], "outcome": "reported", "items": [report["id"]]}
                  for r in data.get("rechecks", [])))
    ids = [i["id"] for i in data["items"]]
    _need(len(set(ids)) == len(ids))


_STATEMENT = _object({"by": _text, "at": _text, "text": _text}, {"confirms_successor": lambda v: v is True, "confirms_source": _hex})


def original_change(flag):
    return dict(flag["original"], id=flag["id"], resolved_from=flag["id"], held_for_person=True)


def matches_saved_change(flag, item):
    return "original" in flag and canonical(original_change(flag)) == canonical(
        {k: v for k, v in item.items() if k != "review_source"})


# How a person confirmed a decision, when not at the terminal (the default).
# Recorded in the decision's commit message only: the decision record is a
# closed shape older versions read, and an extra key would make them refuse
# the whole run.
DECISION_CHANNELS = ("browser", "batch", "chat")


def _decision_shape(run: str, seq: int, data) -> None:
    _need(_object({"run": lambda v: v == run, "seq": lambda v: _int(v) and v == seq, "by": _text, "at": _text,
                   "accepted": lambda v: isinstance(v, list), "rejected": _list(_item_id),
                   "acknowledged": _list(_item_id), "statements": lambda v: isinstance(v, dict)})(data))
    _need(all(_item_id(k) and _STATEMENT(v) for k, v in data["statements"].items()))
    for entry in data["accepted"]:
        _need(_object({"id": _item_id, "digest": _hex, "item": lambda v: isinstance(v, dict)},
                      {"resolution": _text})(entry))
        _need(entry["item"].get("id") == entry["id"])
        if entry.get("resolution") == "original":
            _item_shape(entry["item"], "resolution")
        elif "resolution" in entry:
            head, at, target = entry["resolution"].partition("@")
            action, _, how = head.partition(":")
            _need(head != "original" and head in RESOLUTIONS and (not at or record_id_ok(target)))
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


# ----------------------------------------------------- counted apply outcomes


def _positive(value):
    return _int(value) and 0 < value < 2**63


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _sha(value):
    return isinstance(value, str) and _HEX64.fullmatch(value) is not None


def _checked_stale(reads, item, original):
    """Stale evidence can only refer to what this item or its flag bound."""
    ids = set(flag_record_ids(original)) | {item["target"]}
    if item.get("survivor"):
        ids.add(item["survivor"])
    refs = {e["ref"] for proposal in (original, item) for e in proposal.get("evidence", [])}
    for read in reads:
        _need(isinstance(read, dict))
        if "id" in read:
            _need(set(read) == {"id", "sha256"} and read["id"] in ids)
            _need(read["sha256"] is None or _sha(read["sha256"]))
        else:
            _need(read["ref"] in refs)
            if read["sha256"] is None:
                _need(set(read) == {"ref", "sha256", "reason"} and _nonempty(read["reason"]))
            else:
                _need(set(read) == {"ref", "sha256"} and _sha(read["sha256"]))


_APPLY = _object({
    "kind": _one_of("apply"), "run": _nonempty, "seq": _positive, "at": _nonempty,
    "review_seq": _positive, "review_sha256": _sha, "by": _nonempty, "approver": _nonempty,
    "applied": _list(_item_id),
    "stale": _list(_object({"id": _item_id, "new_read": lambda reads: isinstance(reads, list)},
                           {"reasons": lambda v: v == ["evidence_changed"]})),
    "refused": _list(_object({"id": _item_id, "count": _positive},
                             {"reasons": lambda v: v == ["change_refused"]})),
    "files": lambda files: isinstance(files, dict) and all(
        _nonempty(name) and (sha is None or _sha(sha)) for name, sha in files.items()),
})


class CheckedRun(dict):
    """Derived state never comes from a JSON field or gets serialized into a run."""

    def project(self, rows, retries):
        self.decisions = {}
        self.failures = {}
        self.awaiting = set()
        outcomes = {(r["review_seq"], r["id"]): r["outcome"] for r in rows}
        items = {item["id"]: item for item in self["items"]}
        from .review import _derivation_problem

        for seq, _, decision in self["decisions"]:
            seen = set()
            for key in ("acknowledged", "rejected", "accepted"):
                for value in decision[key]:
                    iid = value["id"] if key == "accepted" else value
                    _need(iid in items and iid not in seen and iid not in self.decisions)
                    seen.add(iid)
                    self.failures.pop(iid, None)
                    self.decisions[iid] = key
                    if key == "acknowledged":
                        _need(items[iid]["action"] == "flag")
                    if key != "accepted":
                        continue
                    item = value["item"]
                    _need(item["action"] != "flag" and value["digest"] == digest(item))
                    _need(not _derivation_problem(self, item, iid))
                    outcome = outcomes.get((seq, iid))
                    if outcome is None:
                        self.awaiting.add(iid)
                    elif outcome != "applied":
                        self.failures[iid] = outcome
                        if (seq, iid) in retries:
                            del self.decisions[iid]


def _checked_run(store, run_receipt, applies, decision_pins):
    from .review import _derivation_problem
    from .store import _curation_scope

    run = run_receipt["run"]
    _need(RUN_RE.fullmatch(run) and run_receipt["curator"] == run.split("-")[1])
    direct = run_receipt["curator"] in ("propose", "retract")
    _need(run_receipt["kind"] == ("proposal" if direct else "pass"))
    allowed = {"kind", "run", "curator", "runtime", "files", "at", "seq"}
    if not direct:
        allowed.update(("prompt", "prompt_sha256", "model", "counts", "estimated_input_tokens", "flag_only"))
        _need("flag_only" not in run_receipt or run_receipt["flag_only"] is True)
    files = run_receipt["files"]
    _need(set(run_receipt) <= allowed and _positive(run_receipt["seq"]) and _nonempty(run_receipt["at"]))
    _need(set(files) == _curation_scope(run_receipt["kind"], run_receipt) and all(map(_sha, files.values())))
    pins = {"proposals.json": run_receipt["files"]["proposals/%s/proposals.json" % run]}
    by_seq = {}
    for receipt in applies:
        _need(_APPLY(receipt) and receipt["run"] == run)
        _need(set(receipt["files"]) == _curation_scope("apply", receipt))
        seq = receipt["review_seq"]
        _need(seq not in by_seq and bool(receipt["files"]) == bool(receipt["applied"]))
        by_seq[seq] = receipt
        pins["decisions/%d.json" % seq] = receipt["review_sha256"]
    if decision_pins is not None:
        for name, sha in decision_pins.items():
            _need(name.startswith("decisions/") and pins.setdefault(name, sha) == sha)
    data = load_run(store, run, expected_digests=pins)
    if decision_pins is not None:
        _need({"decisions/" + path.name for _, path, _ in data["decisions"]} == set(decision_pins))
    decisions = {seq: review for seq, _, review in data["decisions"]}
    _need(len(decisions) == len(data["decisions"]))
    items = {item["id"]: item for item in data["items"]}
    if not direct:
        kept = run_receipt["counts"]["kept"]
        _need(_int(kept) and kept == len(items))
        _need(not run_receipt.get("flag_only") or all(i["action"] == "flag" for i in items.values()))
    rows, retries = [], set()
    for seq, receipt in sorted(by_seq.items()):
        decision = decisions[seq]
        _need(decision["by"] == receipt["approver"])
        for statement in decision["statements"].values():
            _need(statement["by"] == decision["by"] and statement["at"] == decision["at"])
        outcomes = [(iid, "applied") for iid in receipt["applied"]]
        outcomes += [(e["id"], kind) for kind in ("stale", "refused") for e in receipt[kind]]
        for kind in ("stale", "refused"):
            for failure in receipt[kind]:
                # Earlier versions logged only counts/reads. Preserve those
                # outcomes for inspection without changing historic decisions.
                if "reasons" in failure:
                    _need(kind != "stale" or failure["new_read"])
                    retries.add((seq, failure["id"]))
        states = dict(outcomes)
        _need(len(states) == len(outcomes) == len(decision["accepted"]))
        _need(set(states) == {entry["id"] for entry in decision["accepted"]})
        stale = {e["id"]: e["new_read"] for e in receipt["stale"]}
        for entry in decision["accepted"]:
            iid, item = entry["id"], entry["item"]
            _need(iid in states and ITEM_RE.fullmatch(iid))
            _need(iid not in decision["rejected"] and iid not in decision["acknowledged"])
            _need(entry["digest"] == digest(item) and not _derivation_problem(data, item, iid))
            _need(item["target"].isascii() and item["target"].isprintable())
            if "review_source" in item:
                _need(item["review_source"]["ref"] == "review:%s/%d#%s" % (run, seq, iid))
            if iid in stale:
                _checked_stale(stale[iid], item, items[iid])
            rows.append({"id": iid, "action": item["action"], "target": item["target"],
                         "outcome": states[iid], "review_seq": seq})
    checked = CheckedRun(data)
    checked.project(rows, retries)
    return checked, rows


def checked_run(store, run_receipt, applies, *, decision_pins=None):
    """A receipt-bound run and its apply outcomes from the same parsed files."""
    try:
        return _checked_run(store, run_receipt, applies, decision_pins)
    except (_Bad, KeyError, TypeError, ValueError, OSError, AttributeError, RecursionError, OverflowError):
        raise ProposalError("the apply receipts cannot be matched to a complete reviewed run") from None


def checked_outcomes(store, run_receipt, applies):
    """One action and outcome per reviewed item in a counted apply.

    Supply a single counted pass or proposal receipt and that run's counted
    apply receipts, inside a guarded store read. Never expose a partial run,
    evidence, statement text, reviewer names or source locations.
    """
    return checked_run(store, run_receipt, applies)[1]


# ------------------------------------------------------------ rejections


def _digests(item: dict) -> list:
    if hot_change(item):
        # A startup line change is a request about one exact startup record. It
        # has no source evidence and never competes with source repairs.
        return [item["base_sha256"]]
    out = []
    for e in item.get("evidence") or []:
        if isinstance(e, dict) and isinstance(e.get("sha256"), str):
            if item.get("action") == "add":
                # The same text in another file is another place (pattern
                # adds), so an add's rejection binds each span's text to its
                # (canonical) file, whatever selector reached it, and
                # records each cited file on its own (see repeats_rejection).
                # The same text elsewhere in one file is the same passage.
                out.append(digest({"ref": e.get("ref"), "sha256": e["sha256"]}))
                out.append(digest({"file": e.get("ref")}))
            else:
                out.append(e["sha256"])
    for c in item.get("cites") or []:
        if isinstance(c, dict) and isinstance(c.get("sha256"), str):
            out.append(c["sha256"])
    return sorted(set(out))


def rejection_key(item: dict) -> tuple:
    if hot_change(item):
        return hot_change(item), item.get("target")
    action = item.get("downgraded_from") or item.get("action")
    return action, item.get("target")


def _same_rejection(action, target, entry) -> bool:
    if entry.get("action") != action:
        return False
    # An add names an id the kernel assigned for one pass, so a replay gets
    # another. Any rejected add whose evidence covers it is the same
    # suggestion, whatever its subject or wording now.
    return action == "add" or entry.get("target") == target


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
            entry = audit_json.loads(line)
            if _REJECTION(entry):
                out.append(entry)
        except Exception:
            continue
    return out


def evidence_key(item: dict) -> tuple:
    """(spans, files): the digests check 7 compares, split into the span
    digests and, for an add, the digest of each cited file."""
    action, _ = rejection_key(item)
    mine = set(_digests(item))
    files = set()
    if action == "add":
        files = {digest({"file": e.get("ref")}) for e in item.get("evidence") or [] if isinstance(e, dict)}
    return mine - files, files


def repeats(key: tuple, theirs) -> bool:
    """Check 7's rule: an earlier proposal's digests (theirs, as
    `_digests` lists them) cover every span of this one, or this one is an
    add that shares a span with it and cites no file it did not. An add
    sharing a span and citing no new file is a padded replay; one sharing
    no span is about something else, even in the same files."""
    spans, files = key
    theirs = set(theirs)
    return bool(spans <= theirs or (files and files <= theirs and spans & theirs))


def _respelled_rejection(store, entry: dict) -> list:
    """A rejected add's digests with its files under their current names, or
    [] when the run cannot say. The log keeps digests only, so the names come
    from the run, and only while its item still has the digests the log
    recorded: an edited run cannot widen a rejection."""
    from .gate import respell

    try:
        items = load_run(store, entry["run"])["items"]
    except ProposalError:
        return []
    item = next((i for i in items if i["id"] == entry["item"]), None)
    try:
        if item is None or item["action"] != "add" or _digests(item) != entry["evidence"]:
            return []
        return _digests(respell(store, item))
    except ValueError:  # an edited ref no digest can encode
        return []


def repeats_rejection(store, item: dict, respelled: dict | None = None):
    """The rejection entry this item repeats with no new evidence, or None.
    An add is also compared with each rejected add as its files are named
    now; `respelled` keeps those digests for the rest of the pass."""
    respelled = {} if respelled is None else respelled
    action, target = rejection_key(item)
    key = evidence_key(item)
    for entry in rejections(store):
        if not _same_rejection(action, target, entry):
            continue
        if repeats(key, entry.get("evidence") or []):
            return entry
        if action == "add":
            # The evidence too: the answer depends on it, and an entry whose
            # digests don't match its run must not answer for one whose do.
            name = (entry["run"], entry["item"], tuple(entry["evidence"]))
            if name not in respelled:
                respelled[name] = _respelled_rejection(store, entry)
            if repeats(key, respelled[name]):
                return entry
    return None


def _now(store) -> str:
    from .store import _ts

    return _ts(store.clock())


# ------------------------------------------------------------ open flags


# What a flag is about, for staleness: a record's claim, status, validity
# window and supersession. Metadata such as review dates is not material.
MATERIAL_KEYS = ("claim", "status", "valid_from", "valid_to", "superseded_by", "supersedes")
# Passes that may be forced to recheck one flag. After that many it
# escalates to a person and stops using curation budget.
MAX_FORCED_ATTEMPTS = 2


def replacement(items, ids, ref):
    """Compute the complete ordered set of replacements, for both writer and reader."""
    if len(items) == 1 and items[0].get("report_for") == ref:
        return "reported", [items[0]["id"]]
    raised = [i["id"] for i in items if i["action"] == "flag" and "report_for" not in i
              and set(flag_record_ids(i)) >= set(ids)]
    proposed = [i["id"] for i in items if i["action"] != "flag" and i["target"] in ids]
    return ("re-raised", raised) if raised else ("proposed", proposed) if proposed else ("pending", [])


class Rechecks(dict):
    def __init__(self):
        super().__init__()
        self.closed = {}
        self.uncertain = False

    def include(self, runs, origins):
        for run, data in runs.items():
            refs = [r["flag"] for r in data.get("rechecks", [])]
            if len(set(refs)) != len(refs):
                continue
            for row in data.get("rechecks", []):
                ref = row["flag"]
                prior, _, iid = ref.partition("#")
                if prior not in runs or data["curator"] in ("propose", "retract"):
                    continue
                before = runs[prior]
                owner = before["curator"]
                if (data["curator"] != ("rot" if owner in ("propose", "retract") else owner)
                        or origins[prior][0]["seq"] >= origins[run][0]["seq"]):
                    continue
                flag = next((i for i in before["items"] if i["id"] == iid and i["action"] == "flag"), None)
                if not flag:
                    continue
                outcome, ids = replacement(data["items"], flag_record_ids(flag), ref)
                if (outcome, ids) != (row["outcome"], row["items"]):
                    continue
                self[ref] = self.get(ref, 0) + 1
                if outcome in ("re-raised", "proposed"):
                    self.closed[ref] = digest(flag)
                if outcome == "reported":
                    report = data["items"][0]
                    if (report.get("report_for") == ref and report["report_digest"] == digest(flag)
                            and flag_record_ids(report) == flag_record_ids(flag)
                            and any(seq in data.reviewed and report["id"] in d["acknowledged"]
                                    for seq, _, d in data["decisions"])):
                        self.closed[ref] = digest(flag)


def recheck_attempts(store) -> dict:
    """Only counted passes can force escalation or replace a stale flag."""
    out = Rechecks()
    needed = set()
    has_flags = False
    for run in iter_runs(store):
        try:
            data = load_run(store, run)
            has_flags = has_flags or any(i["action"] == "flag" for i in data["items"])
            rows = data.get("rechecks", [])
        except ProposalError:
            continue
        if rows:
            needed.add(run)
            needed.update(r["flag"].partition("#")[0] for r in rows)
    if needed or has_flags:
        from .review_queue import audit_history, verified

        audit = audit_history(store)
        if audit.bad:
            # Missing receipts cannot authorize a closure or restart a
            # forced-pass budget. Leave stale flags visible to a person.
            out.uncertain = True
            return out
        runs = {run: data for run in needed if (data := verified(store, run, audit)) is not None}
        out.include(runs, audit.origins)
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
    """Why a flag no longer describes the store, or None:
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


def flag_state(store, run: str, flag, attempts=None, snapshot=None) -> tuple:
    """(state, reason). `open`: it still describes the store. `needs_recheck`:
    a record it binds changed in substance and every one is still active;
    the label stays until a person or checked replacement settles it. The next pass
    is forced to select its records.
    `recheck_escalated`: the same, after MAX_FORCED_ATTEMPTS forced passes
    (recheck_attempts); the label stays, a person decides it, and no pass is
    forced to select it any more. `closed`: otherwise."""
    from .store import ACTIVE_DIRS

    attempts = recheck_attempts(store) if attempts is None else attempts
    if getattr(attempts, "closed", {}).get(flag_ref(run, flag)) == digest(flag):
        return "closed", "a checked pass settled this flag"
    why = flag_stale(store, flag, snapshot)
    if why is None:
        return "open", None
    ids = flag_record_ids(flag)
    states = [_record(store, rid, snapshot) for rid in ids]
    if ids and all(
            d in ACTIVE_DIRS and r is not None and r.get("status") == "active" for d, r in states):
        if getattr(attempts, "uncertain", False) or attempts.get(flag_ref(run, flag), 0) >= MAX_FORCED_ATTEMPTS:
            return "recheck_escalated", why
        return "needs_recheck", why
    return "closed", why


def _undecided_flags(store):
    audit = None
    for run in iter_runs(store):
        try:
            data = load_run(store, run)
        except ProposalError:
            continue
        if not any(i["action"] == "flag" and "report_for" not in i for i in data["items"]):
            continue
        if audit is None and any(d["accepted"] for _, _, d in data["decisions"]):
            from .review_queue import audit_history

            audit = audit_history(store)
        done = decided(store, run, data, audit=audit)
        for item in data["items"]:
            if item["action"] == "flag" and "report_for" not in item and item["id"] not in done:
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
    attempts = recheck_attempts(store)
    for run, _, item in _undecided_flags(store):
        if flag_state(store, run, item, attempts)[0] in ("open", "needs_recheck", "recheck_escalated"):
            out.setdefault(item["target"], []).append((run, item))
    return out


@_guarded
def refused_runs(store) -> list:
    """[(run, why)] for every run refused whole (doctor lists them)."""
    return [(run, why) for run, why in ((r, run_problem(store, r)) for r in iter_runs(store)) if why]


@_guarded
def escalated_rechecks(store) -> list:
    """Flag refs whose recheck escalated to a person (doctor lists them)."""
    attempts = recheck_attempts(store)
    return [flag_ref(run, item) for run, _, item in _undecided_flags(store)
            if flag_state(store, run, item, attempts)[0] == "recheck_escalated"]


@_guarded
def needs_recheck(store, curator: str, snapshot=None) -> list:
    """[{"flag": ref, "records": ids}] the curator's next pass must select:
    every flag that needs a recheck. A pass passes its snapshot, so the
    records it already read are not read again (choice 90)."""
    # Direct requests have no scheduled pass of their own. The rot
    # curator revisits their evidence if a bound record changes.
    owners = {"rot", "propose", "retract"} if curator == "rot" else {curator}
    attempts = recheck_attempts(store)
    return [{"flag": flag_ref(run, item), "records": flag_record_ids(item),
             "attempt": attempts.get(flag_ref(run, item), 0) + 1}
            for run, who, item in _undecided_flags(store)
            if who in owners and flag_state(store, run, item, attempts, snapshot)[0] == "needs_recheck"]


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
