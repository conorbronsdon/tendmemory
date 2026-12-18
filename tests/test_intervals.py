"""Review interval advice stays offline, aggregate and read-only."""
import json

import pytest

from conftest import ACME_ROW, REGISTER, basic_input, hand_write, selected_input, write_files
from test_apply import at_terminal
from tendmemory import intervals
from tendmemory.reader import SourceRoot
from tendmemory.store import SourceInput, StoreError


def _snapshot(store):
    return {p.relative_to(store.root): p.read_bytes() for p in store.root.rglob("*")
            if p.is_file() and ".git" not in p.relative_to(store.root).parts}


def test_current_local_changes_produce_only_aggregate_advice(sstore, src):
    saved = sstore.capture(selected_input(consequence="high"))
    sstore.capture(selected_input(subject="vendor/nimbrel", claim="Nimbrel is approved.", consequence="high",
                   sources=[SourceInput(ref="ops/approvals.md", select=dict(ACME_ROW, key="Nimbrel Analytics"))]))
    before = _snapshot(sstore)
    report = intervals.suggest(sstore)
    assert not report["partial"] and report["checked"] == 2
    assert report["groups"][0]["suggested_days"] is None
    assert report["groups"][0]["consider_pointer"] is False
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    report = intervals.suggest(sstore)
    assert report == {"partial": False, "source_reads": 2, "checked": 2, "changed": 1, "unknown": 0,
                      "groups": [{"volatility": "slow", "consequence": "high", "current_days": 30,
                                  "checked": 2, "changed": 1, "suggested_days": 7, "consider_pointer": True}]}
    assert all(s not in json.dumps(report) for s in (saved.id, "Acme", "approvals.md", "Nimbrel"))
    assert before == _snapshot(sstore)


def test_incomplete_sources_never_suggest_a_change(sstore, src):
    mixed = selected_input()
    mixed.sources.append(SourceInput(ref="session:example/turn-1"))
    sstore.capture(mixed)
    sstore.capture(basic_input())
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    report = intervals.suggest(sstore)
    assert report["unknown"] == 2 and not report["groups"] and not report["checked"]


def test_missing_source_and_non_monotone_configuration(sstore, src):
    sstore.capture(selected_input())
    sstore.config_change("review_days.slow.low", "2")
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    group, = intervals.suggest(sstore)["groups"]
    assert group["changed"] == 1 and group["current_days"] == 2
    assert group["suggested_days"] is None and not group["consider_pointer"]
    (src / "ops/approvals.md").unlink()
    report = intervals.suggest(sstore)
    assert report["unknown"] == 1 and report["groups"] == []


@pytest.mark.parametrize("cap", ["source_reads", "records"])
def test_configured_limits_bound_comparisons(sstore, src, cap):
    sstore.capture(selected_input(consequence="high"))
    sstore.capture(selected_input(subject="project/other"))
    sstore.config_change("curation." + cap, "1")
    report = intervals.suggest(sstore)
    assert report["partial"] and report["source_reads"] == report["checked"] == 1
    assert report["groups"][0]["consequence"] == "high"


def test_ambiguous_ids_and_pointers_do_not_supply_advice(sstore):
    saved = sstore.capture(selected_input())
    hand_write(sstore, "history", sstore.get(saved.id).record)
    sstore.capture(selected_input(subject="vendor/find", mode="pointer", claim="Find the approval.",
                                  pointer={"ref": "ops/approvals.md", "select": dict(ACME_ROW)}))
    result = intervals.suggest(sstore)
    assert result["partial"] and not result["groups"]


def test_cost_ledger_required(minimal):
    with pytest.raises(StoreError, match="cost-ledger"):
        intervals.suggest(minimal)


def test_linked_source_never_counts_as_evidence(sstore, monkeypatch):
    sstore.capture(selected_input())
    monkeypatch.setattr(SourceRoot, "link_problem", lambda self, ref: "linked")
    monkeypatch.setattr(SourceRoot, "read", lambda *a, **kw: pytest.fail("read linked source"))
    report = intervals.suggest(sstore)
    assert report["unknown"] == 1 and not report["groups"] and not report["source_reads"]


def test_cli_advice_is_read_only(sstore, src, capsys, at_terminal):
    from tendmemory.cli import main

    sstore.capture(selected_input(consequence="high"))
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    before = _snapshot(sstore)
    args = ["--store", str(sstore.root), "budget", "--intervals"]
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "Consider 7 days instead of 30" in text and "pointer" in text
    assert main(args + ["--json"]) == 0
    assert json.loads(capsys.readouterr().out) == intervals.suggest(sstore)
    assert main(args + ["--usage"]) != 0
    assert main(args + ["--confirm-as-person"]) != 0
    assert main(args + ["--reset-flag-only", "--confirm-as-person"]) != 0
    assert "separately" in capsys.readouterr().err
    assert before == _snapshot(sstore)
