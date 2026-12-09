"""Round nine review fixes: the gate uses the Stage 2 verifier, slice C
receipts count under the kernel commit rule, no sensitive record reaches a
receipt, and forced rechecks come from the eligible snapshot."""

import json

import pytest

from conftest import ACME_ROW, commit_files, git, hand_write
from test_slice_c_fixes3 import (at_terminal, change_validity, contradiction, gone_run, labelled, mstore,  # noqa: F401
                                 plan_id, two_rules)
from test_source_registry import REGISTRY, approve_registry, changed_register, pending_claim
from tendmemory import curate, person, review
from tendmemory.gate import GateContext, PASS, check
from tendmemory.proposals import record_digest
from tendmemory.recordfile import read_text, split_record_file

APPROVED_ROW = "| Acme Hosting | Approved | 2026-11-18 |"


@pytest.fixture
def person_at_terminal(monkeypatch):
    def answer(prompt):
        return answer.phrase or prompt.split("Type ", 1)[1].split(" to confirm", 1)[0]

    answer.phrase = None
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", answer)
    return answer


@pytest.fixture
def reg(sstore, person_at_terminal):
    store = approve_registry(sstore, person_at_terminal)
    person_at_terminal.phrase = None
    return store


# ----------------------------------------------------------- 1. the verifier


def test_1_a_principal_statement_cannot_retract_a_verified_system_of_record_fact(reg):
    rid = reg.capture(pending_claim()).id
    assert reg.get(rid).authority == "system_of_record"
    run = curate.retract(reg, rid, "never_true").run
    out = review.decide(reg, run, accept=["retract-001"],
                        statements={"retract-001": "That approval status is wrong; it never was pending."},
                        confirm_as_person=True)
    res = review.apply(reg, run, out["review_sha256"])
    assert res.applied == []
    assert reg.get(rid).record is not None and (reg.root / "records" / (rid + ".md")).exists()


def test_1_a_fresh_read_of_the_registered_source_drives_the_correction(reg, src):
    rid = reg.capture(pending_claim()).id
    changed_register(src)
    proposal = {"action": "supersede", "target": rid, "base_sha256": record_digest(reg, rid),
                "reasoning": "The register now shows Approved.", "confidence": "high",
                "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW), "quote": APPROVED_ROW}],
                "valid_to": "2026-12-07", "successor": {"claim": "Approved"}}
    res = check(reg, proposal, GateContext.for_curate(reg, "rot"))
    assert res.outcome == PASS, res.reasons
    assert res.item["evidence"][0]["authority"] == "system_of_record"
    # The same proposal on evidence that is not the registered source is held back.
    other = dict(proposal, evidence=[{"ref": "ops/approvals.md", "select": dict(ACME_ROW, key="Nimbrel Analytics"),
                                      "quote": "| Nimbrel Analytics | Approved | 2026-08-14 |"}])
    assert check(reg, other, GateContext.for_curate(reg, "rot")).outcome != PASS


# ------------------------------------------------- 2. receipts from slice C


def test_2_every_slice_c_receipt_counts(mstore, at_terminal):
    run, flag, ref, result, g = gone_run(mstore)
    out = review.decide(mstore, result.run, accept=[g["id"]], statements={g["id"]: "They no longer conflict."},
                        confirm_as_person=True)
    review.apply(mstore, result.run, out["review_sha256"])
    a = flag["target"]
    rrun = curate.retract(mstore, a, "withdrawn").run
    out = review.decide(mstore, rrun, accept=["retract-001"], statements={"retract-001": "I withdraw it."},
                        confirm_as_person=True)
    review.apply(mstore, rrun, out["review_sha256"])
    kinds = {json.loads(p.read_text(encoding="utf-8"))["kind"] for p in (mstore.root / "receipts").glob("*.json")}
    assert {"pass", "proposal", "apply"} <= kinds
    counted, problems = mstore.kernel_receipts()
    assert problems == {}, problems
    assert not [x for x in mstore.doctor().errors if x.startswith("receipt ")]


@pytest.mark.parametrize("subject,kind,payload", [
    ("tendmem curate: rot run R", "pass", {"run": "R", "files": {"proposals/R/proposals.json": "0" * 64}}),
    ("tendmem retract: run R", "proposal", {"run": "R", "files": {"proposals/R/proposals.json": "0" * 64}}),
    ("tendmem apply: run R review 1", "apply", {"run": "R", "files": {"records/x-rule.md": "0" * 64}}),
    ("tendmem budget: reset flag-only mode", "flag-only-reset", {}),
    ("tendmem review: run R decision 1", "flag-only-on", {"run": "R", "decision": "proposals/R/decisions/1.json"}),
])
def test_2_an_out_of_scope_file_in_a_slice_c_commit_does_not_count(mstore, subject, kind, payload):
    from test_stage2_review import forge

    extra = mstore.root / "notes.txt"
    extra.write_text("not named by the receipt\n", encoding="utf-8")
    forged = forge(mstore, kind, payload, commit_message=subject, extra=["notes.txt"])
    counted, problems = mstore.kernel_receipts()
    assert forged.name in problems and "outside its scope" in problems[forged.name]


# ---------------------------------------------------- 3. sensitive records


def test_3_no_digest_or_text_of_a_sensitive_record_reaches_a_receipt(mstore, at_terminal):
    run, flag, ref, result, g = gone_run(mstore)
    out = review.decide(mstore, result.run, accept=[g["id"]], statements={g["id"]: "They no longer conflict."},
                        confirm_as_person=True)
    b = g["records"][1]
    path = hand_write(mstore, "records", {"schema_version": 1, "id": b, "type": "semantic", "mode": "value",
                                          "subject": "x/secret", "claim": "[sensitive]", "status": "active",
                                          "sensitive": True, "sources": [{"ref": "session:a"}]}, commit=True)
    stub_digest = record_digest(mstore, b)
    res = review.apply(mstore, result.run, out["review_sha256"])
    assert [s["id"] for s in res.stale] == [g["id"]]
    text = res.receipt.read_text(encoding="utf-8")
    assert stub_digest not in text and "[sensitive]" not in text
    assert stub_digest not in json.dumps(res.stale)
    assert path.exists()


# ---------------------------------------------- 4. forced from the snapshot


def test_4_a_forced_recheck_never_brings_an_ineligible_record_into_the_plan(mstore):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    _, path = mstore._record_path(a)
    record, body = split_record_file(read_text(path))
    hand_write(mstore, "records", dict(record, valid_to="2027-12-31", derived_from=["no-such-parent"]), body,
               commit=True)
    assert mstore.get(a).record is None                 # ineligible now, still active on disk
    plan = curate.plan(mstore, "contradiction")
    assert a not in {e["id"] for e in plan["selection"]}


def test_2_the_flag_only_receipts_count(mstore, at_terminal):
    from test_slice_c_fixes import three_rejected_passes

    three_rejected_passes(mstore)
    curate.reset_flag_only(mstore, confirm_as_person=True)
    kinds = [json.loads(p.read_text(encoding="utf-8"))["kind"] for p in (mstore.root / "receipts").glob("*.json")]
    assert "flag-only-on" in kinds and "flag-only-reset" in kinds
    counted, problems = mstore.kernel_receipts()
    assert problems == {}, problems


def test_4_a_forced_recheck_reads_no_record_a_second_time(mstore, monkeypatch):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    reads = []
    real = mstore.iter_eligible

    def counting(*args, **kw):
        for rid, found in real(*args, **kw):
            reads.append(rid)
            yield rid, found

    monkeypatch.setattr(mstore, "iter_eligible", counting)
    monkeypatch.setattr(curate, "_active", lambda store: pytest.fail("contradiction rescanned the active records"))
    plan = curate.plan(mstore, "contradiction")
    assert a in {e["id"] for e in plan["selection"] if e.get("recheck")}
    assert len(reads) == len(set(reads))


def test_1_a_confirm_on_a_verified_registered_read_needs_no_statement(reg):
    rid = reg.capture(pending_claim()).id
    row = "| Acme Hosting | Pending | 2026-10-05 |"
    proposal = {"action": "confirm", "target": rid, "base_sha256": record_digest(reg, rid),
                "reasoning": "The register still shows Pending.", "confidence": "high",
                "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW), "quote": row}]}
    res = check(reg, proposal, GateContext.for_curate(reg, "rot"))
    assert res.outcome == PASS, res.reasons
    assert res.item["evidence"][0]["authority"] == "system_of_record"
    assert not res.item.get("held_for_person")


@pytest.mark.parametrize("subject,kind,payload,touched", [
    ("tendmem curate: rot run R", "pass", {"run": "R", "files": {"config.yaml": "0" * 64}}, "config.yaml"),
    ("tendmem retract: run R", "proposal", {"run": "R", "files": {"proposals/R/inputs.json": "0" * 64}},
     "proposals/R/inputs.json"),
    ("tendmem apply: run R review 1", "apply", {"run": "R", "files": {"config.yaml": "0" * 64}}, "config.yaml"),
    ("tendmem review: run R decision 1", "flag-only-on", {"run": "R", "decision": "config.yaml"}, "config.yaml"),
])
def test_2_a_receipt_cannot_widen_its_scope_by_naming_a_file(mstore, subject, kind, payload, touched):
    from test_stage2_review import forge

    path = mstore.root / touched
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text((path.read_text(encoding="utf-8") if path.exists() else "") + "# widened\n", encoding="utf-8")
    forged = forge(mstore, kind, payload, commit_message=subject, extra=[touched])
    counted, problems = mstore.kernel_receipts()
    assert forged.name in problems and "outside its scope" in problems[forged.name]
