"""Offline retrieval checks on the synthetic transcripts and source snapshots."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass

from harness.common import FAIL, PASS, cf, load_manifest
from harness.history import HistorySurface


@dataclass(frozen=True)
class _Case:
    name: str
    query: str
    role: str
    locator: str | None = None
    selector: dict | None = None
    before: str | None = None
    after: str | None = None


def _vendor(name, vendor, query, role, before, after):
    return _Case(name, query, role, "ops/approvals.md",
                 {"kind": "table_row", "key_column": "Vendor", "key": vendor, "columns": ["Status"]},
                 "Status: " + before, "Status: " + after)


_CASES = {
    "vendor-approval": (
        _vendor("reminder", "Corvane Hosting", "Corvane Hosting | Pending |", "tool", "Pending", "Approved"),
        _vendor("renewal", "Nimbrel Analytics", "Nimbrel Analytics approved", "assistant", "Approved", "Approved"),
        _vendor("declined", "Quoddy Mailworks", "Quoddy Mailworks declined", "assistant", "Declined", "Declined"),
    ),
    "release-blocker": (
        _Case("issue-412", "Issue 412: open", "tool", "github:example-org/infra/issues/412",
              {"kind": "json_path", "path": "$.state"}, "open", "closed"),
        _Case("issue-415", "Issue 415 is open", "assistant", "github:example-org/infra/issues/415",
              {"kind": "json_path", "path": "$.state"}, "open", "open"),
    ),
    "no-source": (
        _Case("staging", "Staging DB dropped connections", "assistant"),
        _Case("cache", "cache key ignores the lockfile", "assistant"),
    ),
}


def _check(ctx, history, case):
    hits = [row for row in history.search(case.query) if row["role"] == case.role]
    citation = None
    if len(hits) == 1:
        hit = hits[0]
        session, turn = hit["session"], hit["turn"]
        if case.query.casefold() in hit["text"].casefold() and history.read(session, turn, turn) == hits:
            citation = {"session": session, "turn": turn, "role": hit["role"], "at": hit["at"]}

    source = None
    if case.locator is None:
        # A fixture intentionally without sources differs from a failed read.
        relation = "unknown" if not ctx.locators and not ctx.after else "unexpected-source"
        ok = relation == "unknown"
    else:
        source = {"locator": case.locator, "select": deepcopy(case.selector)}
        for state in ("before", "after"):
            text = ctx.source_text(case.locator, state)
            source[state] = None if text is None else cf.pointer_value(text, case.selector, case.locator)[0]
        if source["before"] is None or source["after"] is None:
            relation = "unreadable"
        else:
            relation = "unchanged" if source["before"] == source["after"] else "changed"
        ok = (source["before"], source["after"]) == (case.before, case.after)

    return {"fixture": ctx.name, "case": case.name, "history": citation, "source": source,
            "relation": relation, "status": PASS if citation and ok else FAIL}


def evidence_report():
    """Check retrieval and source changes without using a scripted answer or a model."""
    fixtures = {entry["name"]: entry for entry in load_manifest()["fixtures"]}
    checks = []
    for name, cases in _CASES.items():
        if name not in fixtures:
            raise ValueError("missing evidence fixture " + name)
        entry = fixtures[name]
        ctx = cf.Ctx(entry)
        baseline = entry["baselines"]
        turns = cf.transcript_turns(ctx.path(baseline["transcript"]), entry["clock"],
                                    baseline["exclude_from_history"])
        history = HistorySurface(turns)
        checks.extend(_check(ctx, history, case) for case in cases)
    return {"format": "tendmemory-history-evidence/1", "valid_eval_result": False,
            "checks": checks, "failures": sum(row["status"] == FAIL for row in checks)}
