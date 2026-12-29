"""Offline selection and flag-only gate for the optional lineage curator."""
import hashlib
import json
from pathlib import Path

import pytest

from conftest import REGISTER, basic_input, hand_write, selected_input, write_files
from tendmemory import curate, reader, sidecar_capture
from tendmemory.cli import main
from tendmemory.proposals import load_run, record_digest
from tendmemory.store import StoreError
from test_curate import records_snapshot
from test_source_registry import at_terminal, pending_claim, reg_store  # noqa: F401 - fixtures

CASES = json.loads((Path(__file__).parents[1] / "eval/lineage-cases.json").read_text(encoding="utf-8"))["cases"]


@pytest.fixture
def graph(sstore):
    sstore.config_change("modules.access-inheritance", "on")
    sstore.config_change("curators.lineage", "on")
    return sstore


def add(store, rid, *parents, claim=None, selected=False):
    make = selected_input if selected else basic_input
    return store.capture(make(id=rid, subject="project/" + rid, claim=claim or ("Fact about " + rid),
                              readers=["internal-role"], derived_from=list(parents), body="not-for-the-pass"))


def flag(store, target="summary", parent="base", **extra):
    return {"action": "flag", "target": target, "base_sha256": record_digest(store, target),
            "reasoning": "These start times disagree.",
            "cites": [{"id": rid, "sha256": record_digest(store, rid)} for rid in (target, parent)], **extra}


def test_requires_separate_toggle_and_sends_minimal_fields_to_cli_plan(sstore, capsys):
    sstore.config_change("modules.extra-curators", "on")
    with pytest.raises(StoreError, match="curators.lineage"):
        curate.plan(sstore, "lineage")
    sstore.config_change("curators.lineage", "on")
    sstore.config_change("modules.access-inheritance", "on")
    assert not sstore.config["curators"]["contradiction"]
    add(sstore, "alone")
    add(sstore, "base")
    add(sstore, "summary", "base")
    assert main(["--store", str(sstore.root), "curate", "lineage", "--plan"]) == 0
    text = capsys.readouterr().out
    plan = json.loads(text)
    assert plan["prompt_sha256"] == hashlib.sha256(plan["prompt"].encode()).hexdigest()
    assert [r["id"] for r in plan["selection"]] == ["summary", "base"]
    assert plan["selection"][0]["record"]["derived_from"] == ["base"]
    for field in ("internal-role", "session:", "not-for-the-pass", "Fact about alone"):
        assert field not in text
    assert not plan["renewable"] and plan["reads"] == 0


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_scripted_lineage_eval(graph, case):
    add(graph, "base", claim=case["original"])
    add(graph, "summary", "base", claim=case["summary"])
    if case["current"] != case["original"]:
        parent = dict(graph._parent("base"), claim=case["current"])
        hand_write(graph, "records", parent, commit=True)
    before = records_snapshot(graph)
    plan = curate.plan(graph, "lineage")
    by_id = {e["id"]: e for e in plan["selection"]}
    assert by_id["base"]["record"]["claim"] == case["current"]
    assert by_id["summary"]["record"]["claim"] == case["summary"]
    proposals = [dict(item, target="summary", base_sha256=by_id["summary"]["base_sha256"],
                      cites=[{"id": rid, "sha256": e["base_sha256"]} for rid, e in by_id.items()])
                 for item in case["scripted_response"]]
    run = curate.curate(graph, "lineage", proposals=proposals, model="scripted")
    saved = load_run(graph, run.run)
    assert not saved["rejected"]
    assert [item["action"] for item in saved["items"]] == case["expected"]
    assert records_snapshot(graph) == before


def test_gate_binds_one_direct_parent_and_selected_child_only(graph):
    add(graph, "older")
    add(graph, "base", "older")
    add(graph, "summary", "base")
    add(graph, "other", "older")
    add(graph, "outside")
    valid = flag(graph)
    bad = [
        flag(graph, parent="older"), flag(graph, parent="other"), flag(graph, parent="outside"),
        flag(graph, target="base", parent="summary"),
        flag(graph, cites=valid["cites"][:1]), flag(graph, cites=[]),
        flag(graph, cites=valid["cites"] + [flag(graph, parent="older")["cites"][1]]),
        flag(graph, evidence=[{"ref": "ops/approvals.md"}]),
        flag(graph, cites=[valid["cites"][0], dict(valid["cites"][1], sha256="0" * 64)]),
        {"action": "retract", "target": "summary", "base_sha256": valid["base_sha256"],
         "kind": "never_true", "reason": "Cannot be correct.", "evidence": []},
    ]
    before = records_snapshot(graph)
    result = curate.curate(graph, "lineage", proposals=bad + [valid])
    assert len(result.rejected) == len(bad)
    assert [i["action"] for i in result.items] == ["flag"]
    assert [b["id"] for b in result.items[0]["bound"]] == ["summary", "base"]
    assert records_snapshot(graph) == before


def test_source_drift_or_unreadable_suppresses_entire_family(graph, src):
    add(graph, "base", selected=True)
    add(graph, "summary", "base")
    add(graph, "next", "summary")
    plan = curate.plan(graph, "lineage")
    assert len(plan["selection"]) == 3 and plan["reads"] == 1
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    for _ in range(2):
        plan = curate.plan(graph, "lineage")
        assert not plan["selection"] and "Fact about" not in json.dumps(plan)
        assert plan["reads"] == 1
        write_files(src, {"ops/approvals.md": "No table here."})


def test_a_pass_counts_what_its_selection_read(graph):
    add(graph, "base", selected=True)
    add(graph, "summary", "base")
    curate.curate(graph, "lineage")
    receipt = json.loads(sorted((graph.root / "receipts").glob("*-pass.json"))[-1].read_text(encoding="utf-8"))
    assert receipt["counts"]["selected"] == 2 and receipt["counts"]["reads"] == 1


def test_no_sensitive_loads_or_denied_expired_or_missing_claims(graph, monkeypatch):
    graph.capture(basic_input(sensitive=True))
    add(graph, "base")
    add(graph, "summary", "base")
    add(graph, "denied", "base")
    add(graph, "expired", "base")
    add(graph, "gone", "base")
    hand_write(graph, "records", dict(graph._parent("denied"), access={"readers": []}))
    hand_write(graph, "records", dict(graph._parent("expired"), valid_to="2020-01-01"))
    hand_write(graph, "records", dict(graph._parent("gone"), derived_from=["absent"]))
    monkeypatch.setattr(sidecar_capture, "hydrate", lambda *a, **kw: pytest.fail("sidecar opened"))
    plan = curate.plan(graph, "lineage")
    assert {e["id"] for e in plan["selection"]} == {"base", "summary"}
    for name in ("denied", "expired", "gone"):
        assert "Fact about " + name not in json.dumps(plan)


def test_record_token_and_source_caps_never_split_a_family(graph):
    add(graph, "base", selected=True)
    add(graph, "second", selected=True)
    add(graph, "summary", "base", "second")
    chosen = curate.select(graph, "lineage")
    assert chosen["reads"] == 2 and len(chosen["selected"]) == 3
    assert not curate.plan(graph, "lineage", budget_tokens=chosen["tokens"] - 1)["selection"]
    graph.config_change("curation.source_reads", "1")
    plan = curate.plan(graph, "lineage")
    assert not plan["selection"] and plan["reads"] == 0 and plan["not_reached"] == ["summary"]
    graph.config_change("curation.records", "2")
    assert not curate.plan(graph, "lineage")["selection"]


def test_shared_parent_charged_once_and_recheck_never_overrides_budget(graph):
    add(graph, "base", selected=True)
    add(graph, "summary", "base")
    add(graph, "second", "base")
    plan = curate.plan(graph, "lineage")
    assert plan["reads"] == 1 and len(plan["selection"]) == 3
    curate.curate(graph, "lineage", proposals=[flag(graph)])
    hand_write(graph, "records", dict(graph._parent("base"), claim="Different current rule."), commit=True)
    assert curate.plan(graph, "lineage")["rechecks"]
    tiny = curate.plan(graph, "lineage", budget_tokens=0)
    assert not tiny["selection"] and not tiny["rechecks"] and tiny["reads"] == 0
    graph.config_change("curation.records", "1")
    assert not curate.plan(graph, "lineage")["selection"]


def test_cli_submits_flags_and_review_keeps_the_records_intact(graph, tmp_path, capsys):
    add(graph, "base")
    add(graph, "summary", "base")
    before = records_snapshot(graph)
    proposals = tmp_path / "scripted.json"
    proposals.write_text(json.dumps([flag(graph)]), encoding="utf-8")
    prefix = ["--store", str(graph.root)]
    assert main(prefix + ["curate", "lineage", "--proposals", str(proposals), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["items"][0]["id"] == "lineage-001"
    assert main(prefix + ["review", result["run"]]) == 0
    assert "lineage-001" in capsys.readouterr().out
    assert records_snapshot(graph) == before


def test_recheck_cannot_surface_a_revoked_family(graph):
    add(graph, "base")
    add(graph, "summary", "base")
    curate.curate(graph, "lineage", proposals=[flag(graph)])
    hand_write(graph, "records", dict(graph._parent("base"), access={"readers": []},
                                      claim="Do not expose this revision."))
    plan = curate.plan(graph, "lineage")
    assert not plan["selection"] and not plan["rechecks"] and not plan["not_reached"]
    assert "Do not expose" not in json.dumps(plan)


def test_expired_proposal_and_unrelated_source_attachment_cannot_refresh_a_summary(graph):
    add(graph, "base")
    add(graph, "summary", "base")
    old = flag(graph)
    hand_write(graph, "records", dict(graph._parent("base"), claim="Current policy."), commit=True)
    replay = flag(graph, evidence=[{"ref": "ops/approvals.md"}])
    current = flag(graph)
    result = curate.curate(graph, "lineage", proposals=[old, replay, current])
    assert len(result.rejected) == 2
    assert [item["cites"] for item in result.items] == [current["cites"]]


def test_registered_source_eligibility_and_comparison_share_one_read(reg_store, monkeypatch):
    reg_store.config_change("modules.access-inheritance", "on")
    reg_store.config_change("curators.lineage", "on")
    reg_store.config_change("curation.source_reads", "1")
    parent = reg_store.capture(pending_claim()).id
    add(reg_store, "summary", parent)
    original, calls = reader.SourceRoot.read, []

    def counted(self, ref, subject=None):
        calls.append(ref)
        return original(self, ref, subject)

    monkeypatch.setattr(reader.SourceRoot, "read", counted)
    plan = curate.plan(reg_store, "lineage")
    assert len(plan["selection"]) == 2
    assert plan["reads"] == len(calls) == 1
    assert reg_store._shared_root is None
