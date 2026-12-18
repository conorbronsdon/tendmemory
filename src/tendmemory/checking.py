"""`tendmem check` and `tendmem impact` (docs/DESIGN.md section 5, Memory
impact in code review; section 9, the `check` and `impact` operations).

Both compare selected spans, never lines. `check` with no ref re-reads every
active record's checkable sources in the working tree. `check --since REF`
and `impact --base REF` take the files changed between REF and the head
commit of the source repository, find the records whose checkable sources
live in those files, evaluate each selector at both commits, and treat a
record as affected only when a selected span differs. An edit elsewhere in
the file affects nothing.

Neither changes a record. `check` writes the last completed check to
`.derived/checks.json`, and only for the source tree config.yaml names;
`impact` writes nothing.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import checks as chk
from . import reader
from . import selectors as sel
from .recordfile import RecordFileError, split_record_file
from .store import ACTIVE_DIRS, Store, StoreError, _ts, refuses_unfinished_restore

EXIT_NONE = 0
EXIT_AFFECTED = 1
EXIT_CONFIG = 2


class ConfigProblem(StoreError):
    """The source repository or a ref cannot be used. impact --ci exits 2."""


def active_records(store: Store):
    """(id, record) for every record file that says it is active. Status, not
    eligibility: a record past its review date still rests on its sources."""
    for _, p in store.iter_record_files(ACTIVE_DIRS):
        try:
            record, _ = split_record_file(store._read_record_text(p))
        except (OSError, UnicodeDecodeError, RecordFileError):
            continue
        if isinstance(record, dict) and record.get("status") == "active" and record.get("id") == p.stem \
                and not record.get("sensitive"):
            yield p.stem, record


def span_at(read: reader.Read, source: dict):
    """(kind, digest, reason): kind is ok, no_match or failed."""
    if not read.ok:
        return "failed", None, read.reason
    selection = sel.select(read.text, source["select"], source.get("ref", ""))
    if selection.status == sel.INVALID:
        return "failed", None, "selector cannot run: %s" % selection.reason
    if selection.status == sel.NO_MATCH:
        return "no_match", None, selection.reason
    if selection.legacy_digest(source.get("sha256")):
        return "failed", selection.sha256, sel.LEGACY_TYPE
    return "ok", selection.sha256, None


def head_state(source: dict, at_head) -> str:
    kind, digest, _ = at_head
    if kind == "failed":
        return "failed"
    if kind == "no_match" or digest != source["sha256"]:
        return chk.CHANGED
    return chk.VERIFIED


@dataclass
class Affected:
    id: str
    state: str
    sources: list = field(default_factory=list)   # [{"ref", "base", "head"}]
    complete: bool = True   # every checkable source was read at head


@dataclass
class DiffReport:
    base: str
    head: str
    candidates: int = 0
    affected: list = field(default_factory=list)
    unreadable: list = field(default_factory=list)  # [{"id", "end", "reason"}]
    wrote_checks: bool = False
    limited: bool = False

    def as_json(self, ci: bool = False) -> dict:
        out = {
            "base": self.base, "head": self.head,
            "counts": {"candidates": self.candidates, "affected": len(self.affected),
                       "unreadable": len(self.unreadable)},
            "affected": [{"id": a.id, "state": a.state} for a in self.affected],
            "unreadable": [dict(u) for u in self.unreadable],
        }
        if self.limited:
            out["limited"] = True
        if not ci:
            for item, a in zip(out["affected"], self.affected):
                item["sources"] = a.sources
        return out


def _repo(store: Store, repo) -> "reader.SourceRoot":
    if repo is not None:
        root = reader.SourceRoot(repo, [store.root])
    else:
        root = store.source_root()
    problem = root.problem()
    if problem:
        raise ConfigProblem(problem)
    if not reader.is_work_tree(root.root):
        raise ConfigProblem("the source root is not a git work tree")
    return root


@refuses_unfinished_restore
def diff_spans(store: Store, base: str, head: str = "HEAD", repo=None) -> DiffReport:
    """Records whose selected spans differ between two commits."""
    return diff_records(_repo(store, repo), base, head, active_records(store))


def diff_records(root: reader.SourceRoot, base: str, head: str, records, *, budget=None, _completed=None) -> DiffReport:
    """Compare a caller's (id, record) pairs under its own guarded read.

    Maintenance checks supply all active records. Session starts supply
    only records already cleared by eligibility and cap Git blob reads.
    A candidate needs one read at HEAD per source, plus one at the base
    per changed file selection. Skip the whole candidate if it won't fit.
    """
    path = root.root
    try:
        base_c = reader.resolve_commit(path, base)
        head_c = reader.resolve_commit(path, head)
        changed = set(reader.changed_files(path, base_c, head_c))
    except reader.GitError as exc:
        raise ConfigProblem(str(exc)) from None
    report = DiffReport(base_c, head_c)
    # Several records often select rows from one file. Reuse a few Git
    # blobs within this start only, while charging every selection to the
    # budget so a single large table cannot trigger unbounded comparisons.
    read_at = lru_cache(maxsize=4)(root.read_at) if budget is not None else root.read_at
    for rid, record in records:
        # Git paths never read a remote source: it is in no diff.
        cs = chk.checkable_sources(record, remote=False)
        remote_too = len(chk.checkable_sources(record)) > len(cs)
        if not any(s["ref"] in changed for _, s in cs):
            continue
        report.candidates += 1
        if budget is not None and not budget.take(len(cs) + sum(s["ref"] in changed for _, s in cs)):
            report.limited = True
            continue
        diffs, states = [], []
        for _, s in cs:
            if s["ref"] in changed:
                at_base = span_at(read_at(base_c, s["ref"]), s)
                at_head = span_at(read_at(head_c, s["ref"]), s)
            else:
                at_head = span_at(read_at(head_c, s["ref"]), s)
                at_base = at_head
            for end, result in (("base", at_base), ("head", at_head)):
                if result[0] == "failed":
                    report.unreadable.append({"id": rid, "end": end, "reason": result[2]})
            if at_base[:2] != at_head[:2]:
                diffs.append({"ref": s["ref"], "base": at_base[0], "head": at_head[0]})
            states.append(head_state(s, at_head))
        if diffs:
            if chk.CHANGED in states:
                state = chk.CHANGED
            elif "failed" in states:
                state = chk.UNVERIFIABLE
            else:
                state = chk.VERIFIED
            # A record that also rests on a remote source was not read in
            # full: its last check is not recorded from here.
            complete = "failed" not in states and not remote_too
            report.affected.append(Affected(rid, state, diffs, complete))
            if _completed is not None and complete and state in (chk.VERIFIED, chk.CHANGED):
                # Bind the check to the exact selectors and digests we just
                # compared. A later scan could pick up a replacement record.
                _completed.append((rid, chk.source_key(record, root), state))
    return report


@refuses_unfinished_restore
def _checked_diff(store: Store, since: str, repo):
    """Keep completed keys private and verify the restore epoch before saving."""
    completed = []
    report = diff_records(_repo(store, repo), since, "HEAD", active_records(store), _completed=completed)
    return report, completed


@refuses_unfinished_restore
def check_since(store: Store, since: str, repo=None) -> DiffReport:
    """`check --since`: update the last check of exactly the records whose
    selected span differs between `since` and the head commit."""
    report, completed = _checked_diff(store, since, repo)
    if _is_configured_root(store, repo):
        checks = chk.ChecksFile(store.root)
        at = _ts(store.clock())
        for rid, key, state in completed:
            checks.record(rid, key, state, at)
        checks.save()
        report.wrote_checks = True
    return report


def _is_configured_root(store: Store, repo) -> bool:
    configured = store.source_root()
    if repo is None:
        return configured.configured
    return configured.configured and Path(repo).resolve() == configured.root


@dataclass
class CheckAll:
    states: dict = field(default_factory=dict)   # id -> ReadState
    wrote_checks: bool = False


@refuses_unfinished_restore
def check_all(store: Store, repo=None, remote_sources: bool = False) -> CheckAll:
    """`check` with no ref: every active record against the working tree.
    Remote sources are read only with remote_sources (`check --remote`,
    DESIGN section 5): without it they are unverifiable at this check and
    no last check is recorded for their records."""
    from . import remote as rmt

    if repo is not None:
        root = reader.SourceRoot(repo, [store.root], **rmt.wiring(store, remote_sources))
    else:
        root = store.source_root(remote_sources=remote_sources)
    problem = root.problem()
    if problem and not (remote_sources and not root.configured):
        raise ConfigProblem(problem)
    writes = _is_configured_root(store, repo)
    checks = chk.ChecksFile(store.root)
    scratch = chk.ChecksFile(store.root) if not writes else checks
    at = _ts(store.clock())
    out = CheckAll()
    for rid, record in active_records(store):
        budget = chk.Budget(len(chk.checkable_sources(record)))
        out.states[rid] = chk.read_state(record, root, budget, scratch, at)
    if writes:
        checks.save()
        out.wrote_checks = True
    return out
