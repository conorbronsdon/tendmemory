"""The proposal gate (DESIGN section 5, Gate; MODULES section 4).

Every proposal passes through check() before a reviewer sees it, and again
in full at apply. The kernel checks it mechanically and decides one of
three outcomes:

- pass: the proposal goes to review as it is (normalized: the kernel's own
  read of every evidence span, its own class stamps and its own review tier;
  nothing the curator wrote about authority, digests or tiers is kept).
- flag: the proposal cannot change what the store believes and becomes a
  flag for a person, naming the action it was (`downgraded_from`); a person
  can resolve it with the saved proposal or their own change. This happens
  when evidence is at a location the kernel cannot read
  (check 3), when the evidence does not outrank the record or does not come
  from its authority holder (checks 4 and 5, `authority` module).
- reject: the proposal is malformed, cites memory content (check 2), quotes
  a span that is not there now (check 3), targets a record that changed
  since it was written (check 6), or repeats a rejection (check 7).

One exception, for flags only (keyed on `action == "flag"` and nothing
else): a flag about the store itself may cite records by id and current file
digest. Checks 1 and 2 accept those citations, check 3 is the kernel
re-hashing each cited record, and checks 4 and 5 do not apply. A flag's
resolution never inherits the citations as evidence (review.py).

The gate reads sources and the store; it writes nothing.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import authority as auth
from . import selectors as sel
from .credentials import credential_findings
from .proposals import ACTIONS, REVIEW_REF_RE, hot_change, record_digest, record_file, repeats_rejection
from .checks import BUDGET_SPENT
from .reader import EXCLUDED_DIRS, Read, is_local_ref
from .recordfile import RecordFileError, read_text, split_record_file
from .spans import span_digest

PASS, FLAG, REJECT, STALE = "pass", "flag", "reject", "stale"

# Actions that change what the store believes (DESIGN section 5, Propose).
BELIEF_CHANGES = ("supersede", "retract", "repoint", "add")
# Actions this version can apply. Only the optional `pattern` curator may
# propose an `add` (_check_add).
APPLIED = ("confirm", "amend", "supersede", "retract", "repoint", "merge", "down_weight", "flag", "add")

KEYS = {"id", "action", "target", "base_sha256", "reasoning", "evidence", "confidence", "review_tier",
        "valid_to", "valid_from", "successor", "survivor", "survivor_sha256", "kind", "reason", "factor",
        "cites", "depends_on", "bind_json", "demote_hot", "promote_hot", "record"}
EVIDENCE_KEYS = {"ref", "select", "quote", "sha256", "authority", "observed_at"}
SUCCESSOR_KEYS = {"id", "claim", "mode", "pointer", "body"}
MAX_EVIDENCE = 10
MAX_REASONING = 2000
# The type of every proposal field, checked before any field is used. A
# field is left out rather than sent as null.
FIELD_TYPES = {"id": str, "action": str, "target": str, "base_sha256": str, "reasoning": str, "evidence": list,
               "confidence": str, "review_tier": int, "valid_to": str, "valid_from": str, "successor": dict,
               "survivor": str, "survivor_sha256": str, "kind": str, "reason": str, "factor": (int, float),
               "demote_hot": bool, "promote_hot": bool, "depends_on": list, "bind_json": dict, "cites": list, "review_source": dict,
               "resolved_from": str, "downgraded_from": str,
               "held_for_person": bool, "record": dict}
MAX_FIELD_TEXT = 2000
MAX_BODY = 65536
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")


@dataclass
class GateResult:
    outcome: str
    reasons: list = field(default_factory=list)
    item: dict | None = None
    new_read: list = field(default_factory=list)   # stale at apply: what the kernel reads now


class _Reject(Exception):
    pass


class _Stale(Exception):
    def __init__(self, reason, new_read):
        super().__init__(reason)
        self.new_read = new_read


# ------------------------------------------------------------ memory index


def is_store_dir(path: Path) -> bool:
    """A directory laid out as a memory store (any store, not only this one)."""
    try:
        return ((path / "config.yaml").is_file() and (path / "records").is_dir()
                and (path / "receipts").is_dir())
    except OSError:
        return True  # cannot tell: fail closed


class MemoryIndex:
    """Digests of everything in the store's git object database (every blob
    of every commit, reachable or not) and its working tree. Evidence whose
    span matches one is memory content, whatever path it was read from."""

    def __init__(self, store):
        self.store = store
        self._digests = None

    def _load(self) -> set:
        from .store import _store_git_args, git_env

        out = set()
        root = self.store.root
        proc = subprocess.run(
            ["git", "-C", str(root), *_store_git_args(root), "cat-file", "--batch-all-objects", "--batch"],
            cwd=str(root), capture_output=True, env=git_env())
        data = proc.stdout if proc.returncode == 0 else b""
        pos = 0
        while pos < len(data):
            nl = data.find(b"\n", pos)
            if nl < 0:
                break
            header = data[pos:nl].split()
            if len(header) != 3:
                break
            size = int(header[2])
            body = data[nl + 1:nl + 1 + size]
            pos = nl + 1 + size + 1
            if header[1] == b"blob":
                self._add(out, body)
        for d in ("records", "history", "review", "inbox", "proposals", "receipts", ".sidecar"):
            base = root / d
            if self.store._crosses_a_link(base / ".gitkeep"):
                continue
            for p in base.rglob("*"):
                try:
                    if self.store._is_plain_file(p):
                        self._add(out, p.read_bytes())
                except OSError:
                    continue
        return out

    @staticmethod
    def _add(out: set, body: bytes) -> None:
        out.add(hashlib.sha256(body).hexdigest())
        try:
            out.add(span_digest(body.decode("utf-8")))
        except (UnicodeDecodeError, ValueError):
            pass

    def matches(self, span: str) -> bool:
        if self._digests is None:
            self._digests = self._load()
        return (span_digest(span) in self._digests
                or hashlib.sha256(span.encode("utf-8")).hexdigest() in self._digests)


# ------------------------------------------------------------ context


class PassReads:
    """The files one curation pass reads, for its selection and then for the
    gate, each once under any spelling. The selection keeps to its own
    allowance. From `limited` on, a new file is read only within
    `curation.source_reads`, which every file read so far counts against. A
    flag due a recheck is selected ahead of that budget (choice 87), so its
    reads can pass it. Once the files read reach it, the gate reads no new
    file."""

    def __init__(self, store):
        self.store, self.reader, self.limit = store, store.source_root(), None
        self.kept, self.names = {}, {}

    def __getattr__(self, name):
        return getattr(self.reader, name)

    def limited(self, limit) -> PassReads:
        self.limit = limit
        return self

    @property
    def spent(self) -> int:
        return len(self.kept)

    def _name(self, ref):
        if ref not in self.names:
            self.names[ref] = ref
            try:
                name = _canonical_ref(self.store, ref)
                if name != ref and _same_file(self.root / ref, self.root / name):
                    self.names[ref] = name
            except (OSError, ValueError, RuntimeError):
                pass
        return self.names[ref]

    def _opens(self, ref) -> bool:
        """False for a locator the gate refuses without a read."""
        try:
            return is_local_ref(ref) and locate(self.store, ref)[0] == "ok"
        except (OSError, ValueError, RuntimeError):
            return True

    def fits(self, refs) -> bool:
        return len(self.kept.keys() | {self._name(r) for r in refs if self._opens(r)}) <= max(self.limit, self.spent)

    def read(self, ref, subject=None):
        if not is_local_ref(ref):  # a pass is offline: nothing is read
            return self.reader.read(ref, subject)
        name = self._name(ref)
        if name not in self.kept:
            if self.limit is not None and self.spent >= self.limit:
                return Read(None, BUDGET_SPENT)
            self.kept[name] = self.reader.read(ref, subject)
        return self.kept[name]


class PassSnapshot:
    """The source root for the other reads of a pass, such as a registered
    source's check: a file the pass has read is not read again, and one it
    has not is read as anywhere else, outside the budget."""

    def __init__(self, reads):
        self.reads = reads

    def __getattr__(self, name):
        return getattr(self.reads, name)

    def read(self, ref, subject=None):
        kept = self.reads.kept.get(self.reads._name(ref)) if is_local_ref(ref) else None
        return self.reads.reader.read(ref, subject) if kept is None else kept


def _same_file(a, b) -> bool:
    """One file on this file system: where case counts, a respelled name is
    another file, or none (that raises)."""
    return os.path.samefile(a, b)


@dataclass
class GateContext:
    curator: str
    phase: str                       # "curate" or "apply"
    now: datetime
    selection: set | None = None     # ids a runtime's proposals may target in this pass
    memory: MemoryIndex | None = None
    review: dict | None = None       # at apply: {"run", "seq", "by", "statements"}
    reserved: set | None = None      # at curate: ids open adds already hold (pattern)
    applied: list | None = None      # at apply: (run, item, digests) of applied adds, loaded once
    respelled: dict = field(default_factory=dict)   # rejected adds under their files' current names
    sources: PassReads | None = None  # in a curation pass: its bounded source reads

    def root(self, store):
        return store.source_root() if self.sources is None else self.sources

    @classmethod
    def for_curate(cls, store, curator, selection=None):
        return cls(curator, "curate", store.clock(), set(selection) if selection is not None else None,
                   MemoryIndex(store))

    @classmethod
    def for_apply(cls, store, curator, review):
        return cls(curator, "apply", store.clock(), None, MemoryIndex(store), review)


# ------------------------------------------------------------ helpers


def locate(store, ref):
    """Where a locator resolves: ("ok", None, path), ("memory", reason, None),
    or ("unknown", reason, None) when the kernel cannot determine it."""
    if not is_local_ref(ref):
        return "unknown", "the kernel cannot determine where this locator resolves", None
    root = store.source_root()
    if root.root is None:
        return "unknown", "no source_root is configured, so the kernel cannot place this locator", None
    problem = root.problem()
    if problem:
        kind = "memory" if "memory store" in problem else "unknown"
        return kind, problem, None
    lexical = root.root / ref
    try:
        resolved = lexical.resolve()
    except (OSError, RuntimeError):
        return "unknown", "the locator cannot be resolved", None
    for path in (lexical, resolved):
        for anc in (path, *path.parents):
            if anc == store.root or is_store_dir(anc):
                return "memory", "the locator resolves inside a memory store", None
    if any(p.casefold() in EXCLUDED_DIRS for p in ref.split("/")):
        return "unknown", "the locator is in an excluded directory", None
    try:
        resolved.relative_to(root.root)
    except ValueError:
        return "unknown", "the locator resolves outside the source root", None
    return "ok", None, resolved


def _target(store, rid):
    """(record, body, directory) of an active target, or raise _Reject."""
    from .store import ACTIVE_DIRS, unsafe_id, valid_id

    if not valid_id(rid) or unsafe_id(rid):
        raise _Reject("the target is not a usable record id")
    d, path = record_file(store, rid)
    if path is None or d not in ACTIVE_DIRS:
        raise _Reject("no active record %s" % rid)
    try:
        record, body = split_record_file(read_text(path))
    except (OSError, UnicodeDecodeError, RecordFileError):
        raise _Reject("the record file of %s cannot be read" % rid) from None
    if not isinstance(record, dict) or record.get("status") != "active" or record.get("id") != rid:
        raise _Reject("%s is not an active record" % rid)
    if record.get("sensitive"):
        raise _Reject("%s is a sensitive stub; this version has no sidecar to curate it" % rid)
    return record, body, d


def _is_date(value) -> bool:
    if not isinstance(value, str) or not _DATE.match(value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def _text(value, limit, what, required=False):
    if value is None:
        if required:
            raise _Reject("%s is required" % what)
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise _Reject("%s must be text of 1 to %d characters" % (what, limit))
    return value


def qualifies_check4(target_class: str, entries: list) -> bool:
    """Check 4: at least one item outranks the record, or is a fresh read of
    the record's own source showing a different span. (A successor from the
    same authority holder needs an identity this version does not have.)"""
    for e in entries:
        if auth.RANK[e["class"]] > auth.RANK[target_class] or e.get("own_source_changed"):
            return True
    return False


def qualifies_check5(target_class: str, entries: list, same_principal: bool = False) -> bool:
    """Check 5: the evidence comes from the record's authority holder
    (MODULES section 4). A record resting on a system of record changes only
    on a newer read of that registered source, which needs source-registry;
    a principal's own record changes on a later statement by the same
    principal; anything lower changes on a source that outranks it."""
    if target_class == "system_of_record":
        # A verified system_of_record target is one whose registered span
        # still reads as captured; a newer read of a changed span lowers the
        # target's class first, and is then the source that outranks it
        # (choice 91).
        return False
    if target_class == "principal_statement":
        return any(e["class"] == "principal_statement" and same_principal for e in entries) or any(
            auth.RANK[e["class"]] > auth.RANK[target_class] for e in entries)
    return any(auth.RANK[e["class"]] > auth.RANK[target_class] for e in entries)


def review_tier(store, action: str, target: dict | None, classes: list, confidence) -> int:
    """Tier from policy (DESIGN section 5, Review). Never the curator's."""
    review = (target or {}).get("review") or {}
    scope = (target or {}).get("scope") or store.config["scope"]
    if action in ("retract", "add", "flag", "repoint"):
        return 2
    if target and (target.get("type") == "procedural" or (target.get("retrieval") or {}).get("hot")
                   or scope.get("level") == "shared" or review.get("consequence") == "high"):
        return 2
    if action in ("confirm", "amend", "down_weight", "merge"):
        return 1
    if (action == "supersede" and scope.get("level") == "private" and review.get("consequence") == "low"
            and "system_of_record" in classes and confidence == "high"):
        return 1
    return 2


# ------------------------------------------------------------ the gate


def check(store, proposal, ctx: GateContext) -> GateResult:
    try:
        return _check(store, proposal, ctx)
    except _Reject as exc:
        return GateResult(REJECT, [str(exc)])
    except _Stale as exc:
        return GateResult(STALE, [str(exc)], new_read=exc.new_read)
    except (OSError, ValueError) as exc:
        # A locator the filesystem refuses (Windows raises ValueError on a
        # path that is too long). Refused on its own; the pass runs on.
        return GateResult(REJECT, ["the proposal cannot be checked: the filesystem refused a locator (%s)"
                                   % type(exc).__name__])


def _shape(proposal: dict) -> None:
    """Every field has its type, and no text field is empty or huge, before
    any of them is used. A malformed proposal is refused on its own."""
    for k, v in proposal.items():
        want = FIELD_TYPES.get(k)
        if want is None:
            continue
        if v is None:
            raise _Reject("%s is null; leave a field out instead" % k)
        if (isinstance(v, bool) and want is not bool) or not isinstance(v, want):
            raise _Reject("%s has the wrong type" % k)
        if isinstance(v, str) and (not v.strip() or len(v) > MAX_FIELD_TEXT):
            raise _Reject("%s must be text of 1 to %d characters" % (k, MAX_FIELD_TEXT))
        if k == "review_tier" and not 0 <= v <= 3:
            raise _Reject("review_tier is 0 to 3, and the kernel sets it")
    if "bind_json" in proposal:
        from .proposals import valid_binding
        if not valid_binding(proposal["bind_json"]) or "depends_on" in proposal:
            raise _Reject("bind-json requires one source index, type and preview digest in a separate amendment")
    if "depends_on" in proposal:
        from .proposals import valid_dependencies
        if not valid_dependencies(proposal["depends_on"]):
            raise _Reject("depends_on requires at most 32 distinct, plain record, subject or ref edges")
    # Every nested element, before anything hashes, compares or looks up a
    # value in it (selection, digests, record lookups).
    evidence = proposal.get("evidence") or []
    if len(evidence) > MAX_EVIDENCE:
        raise _Reject("evidence is a list of at most %d items" % MAX_EVIDENCE)
    for n, e in enumerate(evidence, 1):
        if isinstance(e, dict) and any(v is None for v in e.values()):
            raise _Reject("evidence %d has a null field; leave it out instead" % n)
        if not isinstance(e, dict) or set(e) - EVIDENCE_KEYS or not _short_text(e.get("ref")):
            raise _Reject("evidence %d is an object with a ref and at most %s" % (n, ", ".join(sorted(EVIDENCE_KEYS))))
        if any(not isinstance(e[k], str) for k in ("quote", "sha256", "authority", "observed_at") if k in e):
            raise _Reject("evidence %d: quote, sha256, authority and observed_at are text" % n)
        if "select" in e and not isinstance(e["select"], dict):
            raise _Reject("evidence %d: a selector is an object" % n)
    for c in proposal.get("cites") or []:
        if not isinstance(c, dict) or set(c) != {"id", "sha256"} or not _short_text(c["id"])                 or not _short_text(c["sha256"]):
            raise _Reject("each citation is {id, sha256}")
    succ = proposal.get("successor")
    if succ is not None:
        if set(succ) - SUCCESSOR_KEYS:
            raise _Reject("successor is an object with %s" % ", ".join(sorted(SUCCESSOR_KEYS)))
        if any(v is None for v in succ.values()):
            raise _Reject("a successor field is null; leave it out instead")
        if any(not _short_text(succ[k]) for k in ("id", "claim", "mode") if k in succ):
            raise _Reject("successor.id, claim and mode are text")
        if "body" in succ and (not isinstance(succ["body"], str) or len(succ["body"]) > MAX_BODY):
            raise _Reject("successor.body is text of at most %d characters" % MAX_BODY)
        pointer = succ.get("pointer")
        if pointer is not None:
            if not isinstance(pointer, dict) or any(v is None for v in pointer.values()):
                raise _Reject("successor.pointer is an object with no null field")
            if ("ref" in pointer and not _short_text(pointer["ref"])) or (
                    "select" in pointer and not isinstance(pointer["select"], dict)):
                raise _Reject("successor.pointer has a text ref and an object selector")
    src = proposal.get("review_source")
    if src is not None and any(not isinstance(v, str) for v in src.values()):
        raise _Reject("the review source is malformed")


def _short_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= MAX_FIELD_TEXT


def supported_claim(proposal: dict, target: dict) -> tuple:
    """(claim, confirmed) a person's statement on this item supports. A
    supersede's statement supports its successor's claim, which must be
    verbatim in it unless the person confirmed it in the same decision. A
    retract or confirm names the record itself, which the person decided by
    id in a typed confirmation."""
    if proposal.get("action") in ("supersede", "repoint"):
        return (proposal.get("successor") or {}).get("claim", ""), False
    return target.get("claim", ""), True


def statement_class(store, proposal: dict, target: dict, statement: dict) -> str:
    """The class the kernel verifies at apply for a person's review
    statement: their own words (a principal quote) supporting the claim."""
    claim, confirmed = supported_claim(proposal, target)
    confirmed = confirmed or statement.get("confirms_successor") is True
    on = bool(store.config["modules"].get("authority"))
    return auth.stamp_source("review:", auth.CHANNEL_AGENT, statement.get("text"), claim,
                             auth.Verification(principal_quote=True), on, confirmed)


def stored_statement_class(store, claim: str, quote: str, confirmed: bool) -> str:
    """The class a stored statement source reads as: what the kernel
    recomputes for it on every read, which is what every stamp written from
    it carries. Never higher."""
    on = bool(store.config["modules"].get("authority"))
    return auth.read_class({"ref": "review:", "authority": "principal_statement", "quote": quote}, claim, on,
                           confirmed)


def _check(store, proposal, ctx: GateContext) -> GateResult:
    if not isinstance(proposal, dict):
        raise _Reject("a proposal is a JSON object")
    # Shape first, before selection, hashing or any lookup (choice 88).
    _shape(proposal)
    extra = set(proposal) - KEYS - ({"review_source", "held_for_person", "downgraded_from",
                                     "resolved_from", "review_tier"} if ctx.phase == "apply" else set())
    if extra:
        raise _Reject("unknown fields: %s" % ", ".join(sorted(extra)))
    if credential_findings(proposal, ""):
        raise _Reject("credential-shaped content; nothing from this proposal is kept")
    action = proposal.get("action")
    if action not in ACTIONS:
        raise _Reject("unknown action")
    if action not in APPLIED:
        raise _Reject("%s is not applied by this version" % action)
    if (action == "add") != (ctx.curator == "pattern"):
        raise _Reject("only the pattern curator adds a record, and it proposes nothing else")
    if action == "add":
        return _check_add(store, proposal, ctx)
    if "record" in proposal:
        raise _Reject("only an add proposes a record")
    if ctx.curator == "contradiction" and ctx.phase == "curate" and action != "flag":
        # At apply, a person's resolution of its flag is the change.
        raise _Reject("the contradiction curator only flags")
    if ctx.curator == "contradiction" and ctx.phase == "curate" and "cites" not in proposal:
        raise _Reject("a contradiction cites exactly two active records, each with its digest")
    if ctx.curator == "lineage" and ctx.phase == "curate":
        if ctx.selection is None:
            raise _Reject("a lineage flag requires a current selection")
        if action != "flag" or "cites" not in proposal or proposal.get("evidence"):
            raise _Reject("the lineage curator only flags a child and its parent by citation")
    if "cites" in proposal and action != "flag":
        raise _Reject("only a flag may cite records; records are never evidence for a change")

    rid = proposal.get("target")
    target, _, _ = _target(store, rid)
    item = {"action": action, "target": rid}
    if isinstance(proposal.get("id"), str):
        item["id"] = proposal["id"]

    # Check 6: the target still matches base_sha256.
    base = proposal.get("base_sha256")
    if not isinstance(base, str) or not _SHA.match(base):
        raise _Reject("base_sha256 is required: the digest of the target's file as the curator read it")
    if record_digest(store, rid) != base:
        raise _Reject("the target changed since the proposal was written (base_sha256 differs)")
    item["base_sha256"] = base

    if ctx.selection is not None:
        named = [rid] + [c.get("id") for c in proposal.get("cites") or [] if isinstance(c, dict)]
        if action == "merge":
            named.append(proposal.get("survivor"))
        outside = [n for n in named if n not in ctx.selection]
        if outside:
            raise _Reject("names a record not selected in this pass: %s" % ", ".join(map(str, outside)))

    reasoning = _text(proposal.get("reasoning"), MAX_REASONING, "reasoning", required=(action == "flag"))
    if reasoning:
        item["reasoning"] = reasoning
    confidence = proposal.get("confidence")
    if "confidence" in proposal:
        if confidence not in ("high", "medium", "low"):
            raise _Reject("confidence is high, medium or low")
        item["confidence"] = confidence
    _params(store, proposal, action, target, item, ctx)

    # Citations, for a flag about the store itself (checks 1 to 3 for flags).
    if action == "flag" and "cites" in proposal:
        item["cites"] = _cites(store, proposal["cites"], rid, ctx)
        if ctx.curator == "lineage" and ctx.phase == "curate":
            parents = target.get("derived_from")
            others = [c["id"] for c in item["cites"] if c["id"] != rid]
            if len(others) != 1 or not isinstance(parents, list) or others[0] not in parents:
                raise _Reject("a lineage flag cites its target and exactly one direct parent")

    # Evidence: checks 2 and 3, item by item.
    raw = proposal.get("evidence")
    if raw is None:
        raw = []
    if not isinstance(raw, list) or len(raw) > MAX_EVIDENCE:
        raise _Reject("evidence is a list of at most %d items" % MAX_EVIDENCE)
    # Evidence is stamped against the claim it would support: a successor's
    # for a supersede or repoint, else the record's own (choice 91).
    claim = supported_claim(proposal, target)[0]
    authority = store._authority()
    own = {(s.get("ref"), _sel_key(s.get("select"))): s.get("sha256")
           for s in target.get("sources") or [] if isinstance(s, dict)}
    evidence, entries, uncounted = [], [], []
    for n, e in enumerate(raw, 1):
        norm, entry, why_not = _evidence(store, e, n, claim, own, ctx, target, authority)
        evidence.append(norm)
        if entry is not None:
            entries.append(entry)
        else:
            uncounted.append(why_not)
    item["evidence"] = evidence
    if "bind_json" in item and (uncounted or len(evidence) != 1 or evidence[0].get("authority") != "agent_report"):
        raise _Reject("bind-json requires one ordinary, verifiable source")

    # The review step's source: the reviewer's own statement, at apply only.
    statement = None
    if "review_source" in proposal:
        statement = _review_source(store, proposal, target, ctx)
        item["review_source"] = proposal["review_source"]
        # The class the kernel verified for this statement now: the person's
        # own words, bound to a decision record they confirmed, and holding
        # the claim it supports verbatim or confirmed. Never a fixed class.
        entries.append({"class": statement_class(store, proposal, target, statement), "own_source_changed": False,
                        "review": True, "same_principal": statement["by"] == store.config["principal"]})
    for k in ("resolved_from",):
        if k in proposal and ctx.phase == "apply":
            item[k] = proposal[k]

    # Check 1: evidence is present. A retract with none is held for the
    # person whose request or knowledge is its evidence (DESIGN section 6).
    store_flag = action == "flag" and bool(item.get("cites"))
    held = False
    if not raw and not store_flag:
        # A retract is held for the person whose request is its evidence. At
        # apply, a person's resolution of a flag rests on their statement.
        if hot_change(item) or action == "retract" or (statement is not None and action in ("confirm", "supersede")):
            held = True
        else:
            raise _Reject("no evidence (check 1)")
    if action == "confirm":
        # A confirm rests on a source the kernel stamps top class (a
        # registered span the Stage 2 verifier reads now, choice 91), or on a
        # person's check, which moves next_review and writes no
        # last_verified (choice 86).
        held = held or not any(e["class"] in auth.TOP_CLASSES for e in entries if not e.get("review"))
    if held:
        item["held_for_person"] = True
        if ctx.phase == "apply" and statement is None:
            raise _Reject("held for a person's statement, and the review added none")

    reasons = []
    downgrade = None
    if uncounted and action != "flag":
        # Every evidence item must be one the kernel read and digested: a
        # change never reaches review resting on a source nobody can check.
        downgrade = "evidence the kernel could not read and check (check 3): %s" % "; ".join(uncounted)
    authority_on = bool(store.config["modules"].get("authority"))
    if downgrade is None and authority_on and action in BELIEF_CHANGES and not (held and statement is None):
        target_class = auth.effective_class(target, store._parent, authority)
        same = any(e.get("same_principal") for e in entries)
        if not qualifies_check4(target_class, entries):
            downgrade = ("no evidence outranks the record (%s) or is a fresh read of its own source "
                         "showing a different span (check 4)" % target_class)
        elif not qualifies_check5(target_class, entries, same):
            downgrade = ("the evidence does not come from the record's authority holder; a %s record "
                         "changes only on a source that outranks it (check 5)" % target_class)

    # Check 7: not a repeat of a rejection without new evidence.
    if ctx.phase == "curate" and repeats_rejection(store, item):
        raise _Reject("repeats a rejected proposal with no new evidence (check 7)")

    classes = [e["class"] for e in entries]
    if downgrade is not None:
        if ctx.phase == "apply":
            raise _Reject("would be a flag now: %s" % downgrade)
        flag = {"action": "flag", "target": rid, "base_sha256": base, "evidence": evidence,
                "reasoning": reasoning or "The gate turned a %s into a flag." % action,
                "downgraded_from": action,
                "original": {k: v for k, v in item.items() if k not in ("id", "held_for_person")},
                "review_tier": review_tier(store, "flag", target, classes, confidence)}
        if "id" in item:
            flag["id"] = item["id"]
        return GateResult(FLAG, [downgrade], flag)
    item["review_tier"] = 3 if hot_change(item) else review_tier(store, action, target, classes, confidence)
    if ctx.phase == "curate" and action == "amend" and not {"bind_json", "depends_on"} & set(item):
        from .review import amend_sources
        moves = amend_sources(store, target, item.get("evidence") or [])[1]
        if moves:
            item["moves"] = moves
    return GateResult(PASS, reasons, item)


def _check_add(store, proposal, ctx: GateContext) -> GateResult:
    """A new record from the pattern curator. It rests on spans the kernel
    reads and digests now, in at least two distinct files; anything it
    cannot read is refused, never turned into a flag, since there is no
    record a flag could be about. The subject must have no active record,
    and the claim must not be a retracted one. Checks 4 and 5 compare
    evidence with an existing record, so they do not apply: the kernel
    stamps the new record's class from its sources at apply."""
    from . import pattern

    allowed = {"action", "record", "evidence", "reasoning", "confidence", "id"}
    if ctx.phase == "apply":
        allowed |= {"target", "base_sha256"}
    extra = set(proposal) - allowed
    if extra:
        raise _Reject("an add takes no %s" % ", ".join(sorted(extra)))
    payload = proposal.get("record")
    problem = pattern.payload_problem(payload)
    if problem:
        raise _Reject(problem)
    payload = {k: payload[k] for k in ("subject", "claim", "type") if k in payload}
    from .credentials import find_credentials
    from .sidecar import personal_data_shapes
    # A regex can spell any value through escapes, so no shape check can
    # clear one: an add's evidence uses another selector kind.
    for e in proposal.get("evidence") or []:
        select = e.get("select") if isinstance(e, dict) else None
        if isinstance(select, dict) and select.get("kind") == "regex":
            raise _Reject("an add's evidence may not use a regex selector; use a heading or line range")
        # A json_path step decodes JSON escapes, so a backslash anywhere in
        # a selector can spell a value the shape scan below never sees.
        if any("\\" in v for v in _strings(select)):
            raise _Reject("an add's selector may not contain a backslash: an escape can spell a value "
                          "no shape check reads")
    # Every string the proposal keeps, reasoning and selectors included: the
    # run stores it, review prints it, and an evidence item is copied whole
    # into the record's sources. An add never becomes a sensitive record, so
    # personal data refuses it. Credential shapes are refused for every
    # proposal before this branch (_check).
    if any(personal_data_shapes(v) for v in _strings(proposal)):
        raise _Reject("the proposed record holds personal data; capture it locally instead")
    reasoning = _text(proposal.get("reasoning"), MAX_REASONING, "reasoning", required=True)
    item = {"action": "add"}
    if isinstance(proposal.get("id"), str):
        item["id"] = proposal["id"]
    if ctx.phase == "apply":
        from .store import unsafe_id, valid_id
        rid, base = proposal.get("target"), proposal.get("base_sha256")
        if not isinstance(rid, str) or not valid_id(rid) or unsafe_id(rid):
            raise _Reject("the target is not a usable record id")
        if base != pattern.add_digest(payload):
            raise _Reject("the proposed record differs from the one reviewed (base_sha256 differs)")
        if rid in store._taken_ids():
            raise _Reject("id %s is already used in this store; ids are never reused" % rid)
    else:
        # The id must be free in the store and not held by an open add,
        # earlier or kept in this pass, or two adds would race for one file.
        from .store import _rand
        rid = store._generate_id(payload["subject"])
        stem = rid
        while rid in (ctx.reserved or ()):
            rid = "%s-%s" % (stem, _rand(6))
        # The id is stored in the run and the rejection log; one spelled
        # from a subject such as 415/555/0123 must not carry that shape.
        if personal_data_shapes(rid) or find_credentials(rid):
            raise _Reject("the record id generated from the subject would hold personal data; reword the subject")
        base = pattern.add_digest(payload)
    # A pass hands its refusals back to the runtime. At apply a person decided.
    problem = pattern.holder_problem(store, payload, for_runtime=ctx.phase == "curate")
    if problem:
        raise _Reject(problem)
    item.update(target=rid, base_sha256=base, record=payload, reasoning=reasoning)
    if "confidence" in proposal:
        if proposal["confidence"] not in ("high", "medium", "low"):
            raise _Reject("confidence is high, medium or low")
        item["confidence"] = proposal["confidence"]
    raw = proposal.get("evidence")
    if not isinstance(raw, list) or len(raw) < pattern.MIN_EVIDENCE:
        raise _Reject("an add rests on at least %d spans in different files (check 1)" % pattern.MIN_EVIDENCE)
    authority = store._authority()
    evidence, files, spans = [], set(), set()
    for n, e in enumerate(raw, 1):
        norm, entry, why_not = _evidence(store, e, n, payload["claim"], {}, ctx, {"subject": payload["subject"]},
                                         authority)
        if entry is None:
            raise _Reject("an add rests only on spans the kernel reads now: %s (check 3)" % why_not)
        # The locator as the file system spells it, relative to the source
        # root, so another spelling (case on a case-insensitive disk) binds
        # a rejection and counts as the same file.
        # The canonical name passes the same shape checks as the proposal;
        # one that does not is not stored, and the ref stays as given.
        canonical = _stored_ref(store, norm["ref"])
        if canonical != norm["ref"]:
            # Classify the spelling that is stored: registry matching is
            # exact, so curate, review and apply must see the same ref.
            norm, entry, why_not = _evidence(store, dict(e, ref=canonical), n, payload["claim"], {}, ctx,
                                             {"subject": payload["subject"]}, authority)
            if entry is None:
                raise _Reject("an add rests only on spans the kernel reads now: %s (check 3)" % why_not)
        # One place is one file, whatever its name: a hard link or another
        # spelling of a path is the same file. Several items may share a
        # file, but only distinct files count. The same text in two files
        # is two places, and so is the same text at two places in one file
        # (one file still counts once); the very same span, the same file
        # and selector, given twice is refused.
        identity = _file_identity(store, norm["ref"])
        if identity is None:
            raise _Reject("evidence %d: the kernel cannot identify the file it read (check 3)" % n)
        span_key = (identity, json.dumps(norm.get("select"), sort_keys=True), norm["sha256"])
        if span_key in spans:
            raise _Reject("evidence %d repeats a span another item already cites" % n)
        spans.add(span_key)
        files.add(identity)
        evidence.append(norm)
    if len(files) < pattern.MIN_EVIDENCE:
        raise _Reject("an add rests on spans in at least %d different files; one place is not a pattern"
                      % pattern.MIN_EVIDENCE)
    item["evidence"] = evidence
    if ctx.phase == "curate" and repeats_rejection(store, item, ctx.respelled):
        raise _Reject("repeats a rejected proposal with no new evidence (check 7)")
    if ctx.phase == "apply":
        # One correction is one record: an add is refused when an add that
        # already applied, under any subject, still has an active record and
        # the two repeat each other by check 7's span rule in either
        # direction (one covers every span of the other, or they share a
        # span and one cites no file the other does not). The relation is
        # symmetric, so the outcome does not depend on apply order. The item
        # itself is never compared with its own entry.
        from .curate import applied_adds
        from .proposals import evidence_key, repeats

        if ctx.applied is None:
            ctx.applied = applied_adds(store)
        mine, own = evidence_key(item), ((ctx.review or {}).get("run"), item.get("id"))
        for run, iid, (spans, files) in ctx.applied:
            if (run, iid) != own and (repeats(mine, spans | files) or repeats((spans, files), mine[0] | mine[1])):
                raise _Reject("an add with the same evidence applied in %s and its record is active" % run)
    # The record the apply would write must pass the store's profile now.
    from .review import Refused, _check_record
    _, record, body = pattern.build_record(store, item, "check")
    try:
        _check_record(store, record, body)
    except Refused as exc:
        raise _Reject("the new record would be refused: %s" % exc) from None
    item["review_tier"] = review_tier(store, "add", None, [], item.get("confidence"))
    return GateResult(PASS, [], item)


def _fold_name(name: str) -> str:
    """A file name for comparison: case and Unicode spelling do not count, as
    on macOS, where an accented letter opens the same file whether it is
    written as one character or as a letter and a mark."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def _composed(folder, name: str) -> str:
    """The name with each accent as one character, where that opens the same
    file, as on macOS. Git lists it that way there, whatever the disk holds,
    and a clone on Linux has only that name. Elsewhere, the name as it is."""
    composed = unicodedata.normalize("NFC", name)
    try:
        return composed if composed != name and _same_file(folder / composed, folder / name) else name
    except OSError:
        return name


def _canonical_ref(store, ref):
    """A local ref as the resolved path under the source root, each part in
    its on-disk spelling, accents as Git lists them (_composed). Path.resolve keeps the given case on POSIX, so
    every part is matched against its directory listing: an exact name
    wins, else the one name equal under _fold_name; none or several keep the
    ref as given. Never keyed on inode or device: the rejection log is in
    git, and those do not survive a clone. Hard links have no portable
    canonical name; within one proposal, file identity catches them."""
    status, _, path = locate(store, ref)
    if status != "ok":
        return ref
    try:
        top = store.source_root().root.resolve()
        parts = path.relative_to(top).parts
        here, spelled = top, []
        for part in parts:
            names = os.listdir(here)
            if part not in names:
                wanted = _fold_name(part)
                folded = [n for n in names if _fold_name(n) == wanted]
                if len(folded) != 1:
                    return ref
                part = folded[0]
            spelled.append(_composed(here, part))
            here = here / part
    except (ValueError, OSError, RuntimeError):
        return ref
    rel = "/".join(spelled)
    return rel if rel and is_local_ref(rel) else ref


def _stored_ref(store, ref):
    """The spelling of a ref a run stores: the canonical one, unless that
    holds a personal-data or credential shape; then the ref as given."""
    from .credentials import find_credentials
    from .sidecar import personal_data_shapes

    canonical = _canonical_ref(store, ref)
    return ref if personal_data_shapes(canonical) or find_credentials(canonical) else canonical


def respell(store, item: dict) -> dict:
    """A stored add with each evidence ref in the spelling a new add would
    store now. An add's span digests bind the file name, so a file renamed
    only by case or Unicode spelling would otherwise no longer match itself
    (issues 78 and 145). For
    comparison keys only; the stored item and its digests never change."""
    if item.get("action") != "add":
        return item

    def now(ref):
        try:
            current = _stored_ref(store, ref)
        except ValueError:  # a name this file system cannot encode
            return ref
        # Spelling only: a link put at the old name leads to another file,
        # which the earlier add never cited.
        return current if _fold_name(current) == _fold_name(ref) else ref

    return dict(item, evidence=[dict(e, ref=now(e["ref"])) for e in item["evidence"]])


def _strings(value):
    """Every string in a JSON value, keys included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def _file_identity(store, ref):
    """(device, inode) of the local file a locator resolves to, or None."""
    import os

    status, _, path = locate(store, ref)
    if status != "ok" or path is None:
        return None
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    if not st.st_ino:
        # No stable file id on this filesystem: fall back to the resolved path.
        return ("path", os.path.normcase(str(path)))
    return (st.st_dev, st.st_ino)


def successor_dates(target: dict, item: dict, today) -> tuple:
    """(predecessor valid_to, successor valid_from) for a supersede. The
    successor starts at the proposal's valid_from, else the stated end, else
    today; the predecessor ends at the stated end, else its own valid_to,
    else where the successor begins."""
    start = item.get("valid_from") or item.get("valid_to") or today.isoformat()
    end = item.get("valid_to") or target.get("valid_to") or start
    return end, start


def successor_dates_problem(target: dict, item: dict, today):
    """Why the two validity windows would be wrong, or None: a successor may
    not start before its predecessor did, nor while it is still valid."""
    end, start = successor_dates(target, item, today)
    own = target.get("valid_from")
    if _is_date(own) and start < own:
        return "the successor's valid_from (%s) is before the record's valid_from (%s)" % (start, own)
    if start < end:
        return "the successor would overlap the record: it begins %s, the record ends %s" % (start, end)
    return None


def _sel_key(selector):
    import json

    return json.dumps(selector, sort_keys=True) if isinstance(selector, dict) else None


def _params(store, proposal, action, target, item, ctx) -> None:
    """Per-action fields, checked for shape."""
    from .store import unsafe_id, valid_id

    allowed = {
        "amend": {"depends_on", "bind_json", "demote_hot", "promote_hot"},
        "supersede": {"successor", "valid_to", "valid_from"},
        "repoint": {"successor", "valid_to", "valid_from"},
        "retract": {"kind", "reason"},
        "merge": {"survivor", "survivor_sha256"},
        "down_weight": {"factor", "reason"},
    }.get(action, set())
    given = {k for k in ("successor", "valid_to", "valid_from", "survivor", "survivor_sha256", "kind", "reason",
                         "factor", "depends_on", "bind_json", "demote_hot", "promote_hot")
             if k in proposal}
    if given - allowed:
        raise _Reject("%s takes no %s" % (action, ", ".join(sorted(given - allowed))))
    if "demote_hot" in proposal:
        from .hotset import _is_hot

        if (ctx.curator != "propose" or given != {"demote_hot"} or proposal["demote_hot"] is not True
                or proposal.get("evidence", []) != [] or not _is_hot(target)):
            raise _Reject("demotion requires a separate request on a hot record and a statement at review")
        if store._validate_for_profile(target):
            raise _Reject("repair the record to meet the store profile before demotion. Run tendmem lint")
        item["demote_hot"] = True
    if "promote_hot" in proposal:
        from .hotset import promotion_problem

        if (ctx.curator != "propose" or given != {"promote_hot"} or proposal["promote_hot"] is not True
                or proposal.get("evidence", []) != []):
            raise _Reject("adding a startup line is a separate request with a statement at review")
        problem = promotion_problem(store, target["id"])
        if problem:
            raise _Reject(problem)
        item["promote_hot"] = True
    if "bind_json" in proposal:
        from . import bind_json
        from .store import StoreError

        if ctx.curator != "propose":
            raise _Reject("use tendmem bind-json to request a single source amendment")
        try:
            bind_json.checked(store, proposal)
        except StoreError as exc:
            if ctx.phase == "apply":
                raise _Stale(str(exc), []) from None
            raise _Reject(str(exc)) from None
        item["bind_json"] = dict(proposal["bind_json"])
    if "depends_on" in proposal:
        if not store.config["modules"].get("dependencies"):
            raise _Reject("enable modules.dependencies to amend dependencies")
        edges = proposal["depends_on"]
        if {"record": target["id"]} in edges or {"subject": target.get("subject")} in edges:
            raise _Reject("a record cannot depend on itself")
        item["depends_on"] = [dict(edge) for edge in edges]
    today = ctx.now.date()
    if action in ("supersede", "repoint"):
        succ = proposal.get("successor")
        if not isinstance(succ, dict) or set(succ) - SUCCESSOR_KEYS:
            raise _Reject("successor is an object with %s" % ", ".join(sorted(SUCCESSOR_KEYS)))
        if any(v is None for v in succ.values()):
            raise _Reject("a successor field is null; leave it out instead")
        _text(succ.get("claim"), 1000, "successor.claim", required=True)
        mode = succ.get("mode", "pointer" if action == "repoint" else "value")
        if mode not in ("pointer", "value"):
            raise _Reject("successor.mode is pointer or value")
        if (action == "repoint") != (mode == "pointer"):
            raise _Reject("a repoint's successor is a pointer, and a supersede's is a value record")
        if (mode == "pointer") != ("pointer" in succ) or ("pointer" in succ and not isinstance(succ["pointer"], dict)):
            raise _Reject("a pointer successor needs a pointer block, and a value successor has none")
        if "id" in succ and (not isinstance(succ["id"], str) or not valid_id(succ["id"]) or unsafe_id(succ["id"])):
            raise _Reject("successor.id is not a usable record id")
        if "body" in succ and (not isinstance(succ["body"], str) or len(succ["body"]) > MAX_BODY):
            raise _Reject("successor.body is text of at most %d characters" % MAX_BODY)
        if mode == "pointer":
            from .store import CaptureRejected

            try:
                store._capture_pointer(succ["pointer"], ctx.root(store), succ["claim"])
            except CaptureRejected as exc:
                raise _Reject("the successor's pointer: %s" % exc) from None
        if target.get("type") == "procedural":
            raise _Reject("a rule's successor needs a principal's confirmation of its wording, "
                          "which this version cannot record")
        item["successor"] = dict(succ, mode=mode)
        for k in ("valid_to", "valid_from"):
            if k in proposal:
                if not _is_date(proposal[k]) or date.fromisoformat(proposal[k]) > today:
                    raise _Reject("%s is a past or present date (YYYY-MM-DD)" % k)
                item[k] = proposal[k]
        start = target.get("valid_from")
        if "valid_to" in item and _is_date(start) and item["valid_to"] < start:
            raise _Reject("valid_to is before the record's valid_from")
        problem = successor_dates_problem(target, item, today)
        if problem:
            raise _Reject(problem)
    elif action == "retract":
        if proposal.get("kind") not in ("never_true", "withdrawn"):
            raise _Reject("a retract's kind is never_true or withdrawn")
        item["kind"] = proposal["kind"]
        item["reason"] = _text(proposal.get("reason"), 300, "reason", required=True)
    elif action == "merge":
        survivor = proposal.get("survivor")
        if survivor == item["target"]:
            raise _Reject("a record cannot merge into itself")
        _target(store, survivor)
        digest = proposal.get("survivor_sha256")
        if not isinstance(digest, str) or not _SHA.match(digest):
            raise _Reject("survivor_sha256 is required: the digest of the survivor's file as the curator read it")
        if record_digest(store, survivor) != digest:
            raise _Reject("the survivor changed since the proposal was written (survivor_sha256 differs)")
        item["survivor"] = survivor
        item["survivor_sha256"] = digest
    elif action == "down_weight":
        factor = proposal.get("factor")
        if isinstance(factor, bool) or not isinstance(factor, (int, float)) or not 0 < factor < 1:
            raise _Reject("factor is a number between 0 and 1")
        item["factor"] = factor
        item["reason"] = _text(proposal.get("reason"), 200, "reason", required=True)


def _cites(store, cites, rid, ctx):
    if not isinstance(cites, list) or not cites:
        raise _Reject("cites is a list of {id, sha256}")
    out, ids = [], []
    for c in cites:
        if (not isinstance(c, dict) or set(c) != {"id", "sha256"} or not isinstance(c["id"], str)
                or not isinstance(c["sha256"], str)):
            raise _Reject("each citation is {id, sha256}")
        record, _, _ = _target(store, c["id"])
        if record_digest(store, c["id"]) != c["sha256"]:
            raise _Reject("cited record %s changed since it was cited" % c["id"])
        out.append({"id": c["id"], "sha256": c["sha256"]})
        ids.append(c["id"])
    if len(set(ids)) != len(ids):
        raise _Reject("a record is cited twice")
    if rid not in ids:
        raise _Reject("a flag about the store cites its own target")
    if ctx.curator == "contradiction" and len(ids) != 2:
        raise _Reject("a contradiction cites exactly two records")
    return out


def _history_class(text: str) -> bool:
    from .history import NOT_EVIDENCE

    flat = " ".join(text.split())
    return " ".join(NOT_EVIDENCE.split()) in flat


def _unread(norm, n, reason, ctx):
    """Evidence the kernel cannot read and select now. At curate it is kept,
    marked, and does not count; at apply the reviewed span is gone, so apply
    returns the item stale."""
    if ctx.phase == "apply":
        raise _Stale("evidence %d: the reviewed span cannot be read now: %s" % (n, reason),
                     [{"ref": norm["ref"], "sha256": None, "reason": reason}])
    norm["unverified"] = reason
    return norm, None, "evidence %d: %s" % (n, reason)


def _evidence(store, e, n, claim, own, ctx, target, authority):
    """(normalized item, ranking entry or None, why it does not count)."""
    if isinstance(e, dict) and any(v is None for v in e.values()):
        raise _Reject("evidence %d has a null field; leave it out instead" % n)
    if not isinstance(e, dict) or set(e) - EVIDENCE_KEYS or not isinstance(e.get("ref"), str) or not e["ref"]:
        raise _Reject("evidence %d is an object with a ref and at most %s" % (n, ", ".join(sorted(EVIDENCE_KEYS))))
    if len(e["ref"]) > MAX_FIELD_TEXT or any(not isinstance(e[k], str) for k in ("authority", "observed_at")
                                             if k in e):
        raise _Reject("evidence %d: ref, authority and observed_at are text, a ref of at most %d characters"
                      % (n, MAX_FIELD_TEXT))
    ref = e["ref"]
    quote = e.get("quote")
    if quote is not None and (not isinstance(quote, str) or len(quote) > 500):
        raise _Reject("evidence %d: a quote is text of at most 500 characters" % n)
    selector = e.get("select")
    if selector is not None and not isinstance(selector, dict):
        raise _Reject("evidence %d: a selector is an object" % n)
    given = e.get("sha256")
    if ctx.phase == "apply" and (not isinstance(given, str) or not _SHA.match(given)):
        # Apply binds every evidence span to the digest a person reviewed.
        raise _Reject("evidence %d carries no reviewed digest" % n)
    if ref.startswith("review:"):
        # Decision records are store content. Only the review step adds a
        # reviewer's statement, and never as a curator's evidence.
        raise _Reject("evidence %d is memory content: a review record (check 2)" % n)
    status, reason, _ = locate(store, ref)
    if status == "memory":
        raise _Reject("evidence %d is memory content: %s (check 2)" % (n, reason))
    norm = {"ref": ref}
    if selector is not None:
        norm["select"] = selector
    if quote is not None:
        norm["quote"] = quote
    if status == "unknown":
        return _unread(norm, n, reason, ctx)
    if selector is None:
        return _unread(norm, n, "no selector, so the kernel has no span to compare", ctx)
    problem = sel.validate(selector)
    if problem:
        raise _Reject("evidence %d: the selector cannot run: %s" % (n, problem))
    read = ctx.root(store).read(ref)
    if not read.ok:
        return _unread(norm, n, read.reason, ctx)
    if _history_class(read.text):
        # DESIGN test 28: `why` and `history` output describes what the
        # store holds. Copied into a file, it is still memory content, and
        # the whole file is refused, not just a span holding the banner.
        raise _Reject("evidence %d is history-class output from `why` or `history` (check 2)" % n)
    selection = sel.select(read.text, selector, ref)
    if not selection.ok:
        return _unread(norm, n, selection.reason, ctx)
    span = selection.span
    now_digest = selection.sha256
    new_read = [{"ref": ref, "sha256": now_digest}]
    if quote is not None and quote != span:
        if ctx.phase == "apply":
            raise _Stale("evidence %d: the selected span changed after review" % n, new_read)
        raise _Reject("evidence %d: the quote differs from the selected span now (check 3)" % n)
    if given is not None and given != now_digest:
        if ctx.phase == "apply":
            raise _Stale("evidence %d: the selected span changed after review" % n, new_read)
        raise _Reject("evidence %d: the digest differs from the selected span now (check 3)" % n)
    if ctx.memory is not None and ctx.memory.matches(span):
        raise _Reject("evidence %d matches content held in a memory store (check 2)" % n)
    # The Stage 2 verifier stamps it: a registered span read now is
    # system_of_record, as at capture; anything else is agent_report at most.
    probe = {"subject": target.get("subject"), "claim": claim}
    source = dict(norm, sha256=now_digest)
    cls = auth.stamp_source(ref, auth.CHANNEL_AGENT, quote, claim,
                            auth._verify(authority, probe, None, source), bool(authority))
    norm.update(sha256=now_digest, authority=cls, observed_at=_ts(ctx.now))
    stored = own.get((ref, _sel_key(selector)), "absent")
    own_changed = stored != "absent" and stored != now_digest and not selection.legacy_digest(stored)
    return norm, {"class": cls, "own_source_changed": own_changed}, None


def _review_source(store, proposal, target, ctx):
    """The source the review step added: it must resolve to this run's
    decision record, which holds the reviewer's statement keyed by item id."""
    src = proposal.get("review_source")
    if ctx.phase != "apply" or ctx.review is None:
        raise _Reject("only the review step adds a reviewer's statement")
    if not isinstance(src, dict) or set(src) != {"ref", "authority", "observed_at", "quote"}:
        raise _Reject("the review source is malformed")
    m = REVIEW_REF_RE.match(src.get("ref") or "")
    if not m or m.group("run") != ctx.review["run"] or int(m.group("seq")) != ctx.review["seq"] \
            or m.group("item") != proposal.get("id"):
        raise _Reject("the review source does not resolve to this decision record")
    st = (ctx.review.get("statements") or {}).get(proposal.get("id"))
    if not isinstance(st, dict) or st.get("text") != src["quote"] or st.get("at") != src["observed_at"] \
            or ctx.review.get("by") != st.get("by") or not isinstance(st.get("text"), str):
        raise _Reject("the review source differs from the statement in the decision record")
    claim, confirmed = supported_claim(proposal, target)
    if not (confirmed or st.get("confirms_successor") is True or auth._claim_in_quote(claim, st["text"])):
        # In every profile, not only through checks 4 and 5.
        raise _Reject("the successor's claim is neither verbatim in the statement nor confirmed by the person")
    if src["authority"] != stored_statement_class(store, claim, st["text"],
                                                  confirmed or st.get("confirms_successor") is True):
        raise _Reject("the review source is stamped other than the kernel recomputes for it")
    return st


def _ts(moment: datetime) -> str:
    from .store import _ts as ts

    return ts(moment)
