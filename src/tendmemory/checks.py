"""Read-time source checks and read states (docs/DESIGN.md section 5, Recall).

Four states, all words, never a score:

| State            | Meaning at this read |
|------------------|----------------------|
| `verified`       | every checkable source's selected span matched its stored digest |
| `source changed` | a span differed, or a selector no longer matched exactly once |
| `unverifiable`   | this read could not compare: no checkable source, a failed read, or no budget left for a record that has an earlier check |
| `never checked`  | the budget skipped it and nothing has ever compared it |

A source is checkable when its locator is local, it has a selector, and it
stores a span digest. The state describes this read only. The last
completed check (its outcome and date) is a separate field, kept in
`.derived/checks.json` and keyed to the full identity of every checkable
source (locator, selector and stored digest), so an amended or retargeted
record never inherits an old `verified`. Only a completed check is kept:
one where every checkable source was read and compared. A failed or skipped
read never writes or overwrites it. The file is disposable: if it is lost,
corrupt or rebuilt, every record's last check is absent, which reads as
`never checked` when the budget skips it.

Nothing here changes a record. The read path labels and queues; it never acts.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import audit_json, reader
from . import selectors as sel
from .spans import span_digest
from .recordfile import read_text, replace_file

VERIFIED = "verified"
CHANGED = "source changed"
UNVERIFIABLE = "unverifiable"
NEVER = "never checked"
STATES = (VERIFIED, CHANGED, UNVERIFIABLE, NEVER)

DEFAULT_READ_BUDGET = 10   # source reads per recall (DESIGN section 12)
BUDGET_SPENT = "not read: the read budget for this call is spent"


def checkable_sources(record, remote: bool = True) -> list:
    """(index, source) for each source the kernel can compare with its
    origin: a local file, or with remote=True a locator a remote reader
    accepts (remote-readers). Git paths (check --since, impact) pass
    remote=False: a remote source is never in a diff."""
    out = []
    sources = record.get("sources") if isinstance(record, dict) else None
    for i, s in enumerate(sources if isinstance(sources, list) else []):
        ref = s.get("ref") if isinstance(s, dict) else None
        if (isinstance(s, dict) and (reader.is_local_ref(ref) or remote and reader.has_reader(ref))
                and isinstance(s.get("select"), dict) and isinstance(s.get("sha256"), str)):
            out.append((i, s))
    return out


def source_key(record, root: reader.SourceRoot) -> dict:
    """The identity a last check is bound to: the resolved source root the
    locators were read under, and [locator, selector, digest] for every
    checkable source, in order. A change to any of them is a different check,
    so a check made under another source root is never reused."""
    sources = checkable_sources(record)
    key = {"source_root": root.root.as_posix() if root.root is not None else None,
           "sources": [[s["ref"], json.dumps(s["select"], sort_keys=True, separators=(",", ":")), s["sha256"]]
                       for _, s in sources]}
    # An earlier completed comparison could not distinguish a JSON value
    # from its string spelling. Keep unrelated last checks on upgrade.
    if any(s["select"].get("kind") == "json_path" for _, s in sources):
        key["typed_json"] = 1
    return key


@dataclass
class Budget:
    remaining: int

    def take(self, n: int) -> bool:
        if n > self.remaining:
            return False
        self.remaining -= n
        return True


@dataclass
class SourceOutcome:
    index: int
    ref: str
    outcome: str          # verified, source changed, failed
    reason: str | None = None


@dataclass
class ReadState:
    state: str
    last_check: dict | None = None    # {"outcome", "at"} of the last completed check
    sources: list = field(default_factory=list)
    reason: str | None = None

    def as_json(self) -> dict:
        return {"state": self.state, "last_check": self.last_check, "reason": self.reason,
                "sources": [vars(s) for s in self.sources]}


def compare(source: dict, read: reader.Read) -> SourceOutcome:
    """One source against text that was (or failed to be) read."""
    if not read.ok:
        return SourceOutcome(-1, source.get("ref"), "failed", read.reason)
    selection = sel.select(read.text, source["select"], source.get("ref", ""))
    if selection.status == sel.INVALID:
        return SourceOutcome(-1, source.get("ref"), "failed", "selector cannot run: %s" % selection.reason)
    if selection.status == sel.NO_MATCH:
        return SourceOutcome(-1, source.get("ref"), CHANGED, selection.reason)
    if selection.legacy_digest(source["sha256"]):
        return SourceOutcome(-1, source.get("ref"), "failed", sel.LEGACY_TYPE)
    if selection.sha256 == source["sha256"]:
        return SourceOutcome(-1, source.get("ref"), VERIFIED)
    if selection.json_string is not None and span_digest(
            selection.span, json_string=not selection.json_string) == source["sha256"]:
        return SourceOutcome(-1, source.get("ref"), CHANGED,
                             "same display text, different value type (now %s)" % selection.value_type)
    return SourceOutcome(-1, source.get("ref"), CHANGED, "the selected span differs from the stored digest")


def combine(outcomes) -> str:
    """Record state from per-source outcomes. A change outranks a failure."""
    kinds = {o.outcome for o in outcomes}
    if CHANGED in kinds:
        return CHANGED
    if "failed" in kinds:
        return UNVERIFIABLE
    return VERIFIED


def _read_retrying(root, path) -> str | None:
    """read_text, waiting out a sharing conflict; None when path is not an
    ordinary file under root. On Windows a file that another process is
    replacing briefly refuses to open; taken as empty, the next save would
    drop every entry and the curator queue with them. The link check runs
    before every attempt, since the path can change during the wait."""
    from .store import plain_file_under

    for attempt in range(21):
        if not plain_file_under(root, path):
            return None
        try:
            return read_text(path)
        except PermissionError:
            if attempt == 20:
                raise
            time.sleep(0.01)


class ChecksFile:
    """`.derived/checks.json`: the last completed check per record.

    {"version": 3, "records": {id: {"key": {"source_root": ..., "sources": [[ref, selector, sha256], ...]},
                                    "outcome": ..., "at": ...}}}
    A corrupt or unreadable file counts as empty. Writes are atomic. A file
    that stayed locked is left alone by save: its entries are still good.
    """

    def __init__(self, store_root: Path):
        self.path = Path(store_root) / ".derived" / "checks.json"
        self.queue_path = Path(store_root) / ".derived" / "queue" / "source-changed.json"
        self._locked = set()
        self.data = self._load(self.path, {"version": 3, "records": {}})
        if self.data.get("version") != 3 or not isinstance(self.data.get("records"), dict):
            self.data = {"version": 3, "records": {}}
        self.queue = self._load(self.queue_path, {})

    def _load(self, path, empty):
        try:
            text = _read_retrying(self.path.parent.parent, path)
            if text is None:
                return empty
            data = audit_json.loads(text)
        except PermissionError:
            self._locked.add(path)
            return empty
        except (OSError, ValueError, RecursionError):
            return empty
        return data if isinstance(data, dict) else empty

    def last(self, rid: str, key: dict):
        entry = self.data["records"].get(rid)
        if not isinstance(entry, dict) or entry.get("key") != key:
            return None
        if entry.get("outcome") not in (VERIFIED, CHANGED) or not isinstance(entry.get("at"), str):
            return None
        return {"outcome": entry["outcome"], "at": entry["at"]}

    def record(self, rid: str, key: dict, outcome: str, at: str) -> None:
        self.data["records"][rid] = {"key": key, "outcome": outcome, "at": at}
        if outcome == CHANGED:
            self.queue[rid] = at
        else:
            self.queue.pop(rid, None)

    def save(self) -> None:
        from .store import derived_write_problems

        files = {self.path: self.data, self.queue_path: self.queue}
        problems = derived_write_problems(self.path.parent.parent, [p for p in files if p not in self._locked])
        for path, data in files.items():
            if path in self._locked or problems[path]:
                continue  # derived data: skipped, never written over entries that could not be
                # read, through a link, or onto a tracked file
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                # Concurrent readers must never share a staging filename.
                content = json.dumps(data, indent=2, sort_keys=True) + "\n"
                replace_file(path, content.encode("utf-8"))
            except (OSError, RecursionError, ValueError):
                pass  # derived data; the label at read time is the control


def completed_cache(store):
    """Only a keyed, completed comparison is useful. Never follow a link to
    either file opened by ChecksFile, or consult the unkeyed queue."""
    folder = store.root / ".derived"
    queue = folder / "queue" / "source-changed.json"
    if not store._is_plain_file(folder / "checks.json"):
        return None
    if os.path.lexists(queue.parent) and store._crosses_a_link(queue):
        return None
    if os.path.lexists(queue) and not store._is_plain_file(queue):
        return None
    return ChecksFile(store.root)


def read_state(record: dict, root: reader.SourceRoot, budget: Budget, checks: ChecksFile,
               at: str) -> ReadState:
    """The read state of one record at this read, spending the read budget.

    Records a completed check (every checkable source compared) in checks.
    """
    rid = record.get("id")
    cs = checkable_sources(record)
    key = source_key(record, root)
    last = checks.last(rid, key) if cs else None
    if not cs:
        return ReadState(UNVERIFIABLE, None, [], "no source the kernel can read and compare")
    if not budget.take(len(cs)):
        if last:
            return ReadState(UNVERIFIABLE, last, [], "the read budget was spent before this record")
        return ReadState(NEVER, None, [], "the read budget was spent before this record")
    outcomes = []
    for i, s in cs:
        o = compare(s, root.read(s["ref"], record.get("subject")))
        o.index = i
        outcomes.append(o)
    state = combine(outcomes)
    if all(o.outcome in (VERIFIED, CHANGED) for o in outcomes):
        checks.record(rid, key, state, at)
        last = {"outcome": state, "at": at}
    reason = "; ".join("%s: %s" % (o.ref, o.reason) for o in outcomes if o.reason) or None
    return ReadState(state, last, outcomes, reason)
