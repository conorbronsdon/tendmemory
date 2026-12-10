"""The proposal gate (DESIGN section 5, Gate). Every proposal passes it before
a reviewer sees it, and again in full at apply.

Tests named test_05_* implement DESIGN section 9 conformance test 5."""
import json
import os
import shutil

import pytest

from tendmemory import gate
from tendmemory.gate import FLAG, PASS, REJECT, GateContext
from tendmemory.proposals import append_rejection, record_digest
from tendmemory.spans import span_digest

from conftest import ACME_ROW, REGISTER, commit_files, make_store, selected_input, store_on, write_files

APPROVED = REGISTER.replace("| Acme Hosting | Pending | 2026-10-05 |", "| Acme Hosting | Approved | 2026-11-30 |")
APPROVED_ROW = "| Acme Hosting | Approved | 2026-11-30 |"


@pytest.fixture
def setup(sstore, src):
    rid = sstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    return sstore, src, rid


def supersede(store, rid, **over):
    p = {
        "action": "supersede", "target": rid, "base_sha256": record_digest(store, rid),
        "reasoning": "The register shows Approved on 2026-11-30.",
        "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW), "quote": APPROVED_ROW}],
        "valid_to": "2026-12-07",
        "successor": {"claim": "The Acme Hosting migration was approved on 2026-11-30."},
        "confidence": "high",
    }
    p.update(over)
    return p


def run(store, proposal, curator="rot", **kw):
    return gate.check(store, proposal, GateContext.for_curate(store, curator, **kw))


# ------------------------------------------------------------ shape and trust


def test_unknown_fields_are_rejected(setup):
    store, _, rid = setup
    assert run(store, supersede(store, rid, sneaky=True)).outcome == REJECT


def test_unknown_action_is_rejected(setup):
    store, _, rid = setup
    assert run(store, supersede(store, rid, action="delete")).outcome == REJECT


def test_kernel_stamps_class_and_digest_and_ignores_the_curators(setup):
    store, _, rid = setup
    p = supersede(store, rid, review_tier=0)
    p["evidence"][0]["authority"] = "system_of_record"
    res = run(store, p)
    ev = res.item["evidence"][0]
    assert ev["authority"] == "agent_report"
    assert ev["sha256"] == span_digest(APPROVED_ROW)
    assert res.item["review_tier"] == 2  # a belief change on a standard store goes to a person


def test_target_must_be_an_active_record(setup):
    store, _, rid = setup
    assert run(store, supersede(store, rid, target="no-such-record")).outcome == REJECT


# ------------------------------------------------------------------ check 1


def test_check1_a_belief_change_needs_evidence(setup):
    store, _, rid = setup
    res = run(store, supersede(store, rid, evidence=[]))
    assert res.outcome == REJECT and any("evidence" in r for r in res.reasons)


def test_check1_a_retract_without_evidence_is_held_for_a_person(setup):
    store, _, rid = setup
    res = run(store, {"action": "retract", "target": rid, "base_sha256": record_digest(store, rid),
                      "kind": "withdrawn", "reason": "The owner asked to forget it.", "evidence": []})
    assert res.outcome == PASS and res.item["held_for_person"] is True


# ------------------------------------------------------------------ check 2


def test_05_evidence_inside_this_store_is_rejected(tmp_path, clock):
    # The source root holds the store itself, so a locator can name a record file.
    outer = tmp_path / "outer"
    outer.mkdir()
    store = store_on(tmp_path / "outer", clock, outer)
    write_files(outer, {"ops/approvals.md": REGISTER})
    rid = store.capture(selected_input()).id
    rel = store.root.relative_to(outer).as_posix()
    for ref in ("%s/records/%s.md" % (rel, rid), "%s/.sidecar/%s.enc" % (rel, rid)):
        p = supersede(store, rid, evidence=[{"ref": ref, "select": {"kind": "whole"}}])
        res = run(store, p)
        assert res.outcome == REJECT, ref
        assert any("memory store" in r for r in res.reasons)


def test_05_evidence_inside_another_store_is_rejected(setup):
    store, src, rid = setup
    other = src / "notes" / "other-store"
    (other / "records").mkdir(parents=True)
    (other / "receipts").mkdir()
    (other / "config.yaml").write_text("profile: standard\n", encoding="utf-8")
    (other / "records" / "x.md").write_text("Acme Hosting is approved.\n", encoding="utf-8")
    res = run(store, supersede(store, rid, evidence=[{"ref": "notes/other-store/records/x.md",
                                                      "select": {"kind": "whole"}}]))
    assert res.outcome == REJECT and any("memory store" in r for r in res.reasons)


def test_05_evidence_through_a_symlink_into_a_store_is_rejected(setup):
    store, src, rid = setup
    link = src / "linked.md"
    try:
        os.symlink(store.root / "records" / (rid + ".md"), link)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create a symlink here")
    res = run(store, supersede(store, rid, evidence=[{"ref": "linked.md", "select": {"kind": "whole"}}]))
    assert res.outcome == REJECT and any("memory store" in r for r in res.reasons)


def test_05_evidence_matching_a_blob_in_the_store_history_is_rejected(setup):
    store, src, rid = setup
    # An old commit of a record, copied out of the store into the source tree.
    old = (store.root / "records" / (rid + ".md")).read_bytes()
    (src / "notes").mkdir()
    (src / "notes" / "copy.md").write_bytes(old)
    res = run(store, supersede(store, rid, evidence=[{"ref": "notes/copy.md", "select": {"kind": "whole"}}]))
    assert res.outcome == REJECT and any("memory" in r for r in res.reasons)


def test_05_a_review_locator_from_a_curator_is_rejected(setup):
    store, _, rid = setup
    res = run(store, supersede(store, rid, evidence=[{"ref": "review:20261207T120000Z-rot-aaaaaa/1#rot-001",
                                                      "quote": "accepted"}]))
    assert res.outcome == REJECT


def test_05_evidence_the_kernel_cannot_place_does_not_count_and_becomes_a_flag(setup):
    store, _, rid = setup
    res = run(store, supersede(store, rid, evidence=[{"ref": "https://example.com/approvals",
                                                      "quote": "Acme Hosting: Approved"}]))
    assert res.outcome == FLAG
    assert res.item["action"] == "flag" and res.item["downgraded_from"] == "supersede"


# ------------------------------------------------------------------ check 3


def test_check3_a_quote_that_differs_from_the_span_now_is_rejected(setup):
    store, _, rid = setup
    p = supersede(store, rid)
    p["evidence"][0]["quote"] = "| Acme Hosting | Approved | 2026-01-01 |"
    assert run(store, p).outcome == REJECT


def test_check3_a_digest_that_differs_from_the_span_now_is_rejected(setup):
    store, _, rid = setup
    p = supersede(store, rid)
    p["evidence"][0]["sha256"] = "0" * 64
    assert run(store, p).outcome == REJECT


def test_check3_an_unreadable_location_makes_a_flag(setup):
    store, _, rid = setup
    p = supersede(store, rid, evidence=[{"ref": "ops/missing.md", "select": {"kind": "whole"}}])
    res = run(store, p)
    assert res.outcome == FLAG
    p = supersede(store, rid, evidence=[{"ref": "ops/approvals.md", "select": {"kind": "regex", "pattern": "(\\|)"}}])
    assert run(store, p).outcome == FLAG


# -------------------------------------------------------------- checks 4, 5


def test_check4_equal_rank_evidence_becomes_a_flag_with_authority_on(setup):
    store, _, rid = setup
    res = run(store, supersede(store, rid))
    assert res.outcome == FLAG
    assert res.item["downgraded_from"] == "supersede" and "original" not in res.item
    assert res.item["target"] == rid


def test_checks_4_and_5_do_not_run_with_authority_off(tmp_path, clock, src):
    store = store_on(tmp_path, clock, src, "minimal")
    rid = store.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    res = run(store, supersede(store, rid))
    assert res.outcome == PASS and res.item["action"] == "supersede"


def test_check4_and_check5_units():
    target = "agent_report"
    fresh_own = [{"class": "agent_report", "own_source_changed": True}]
    outranking = [{"class": "principal_statement", "own_source_changed": False}]
    equal = [{"class": "agent_report", "own_source_changed": False}]
    assert gate.qualifies_check4(target, fresh_own)
    assert gate.qualifies_check4(target, outranking)
    assert not gate.qualifies_check4(target, equal)
    assert gate.qualifies_check5(target, outranking)
    assert not gate.qualifies_check5(target, fresh_own)
    assert not gate.qualifies_check5("system_of_record", outranking)


def test_check4_lower_rank_evidence_becomes_a_flag(setup):
    store, _, rid = setup
    res = run(store, supersede(store, rid, evidence=[{"ref": "https://example.com/x", "quote": "Approved"}]))
    assert res.outcome == FLAG


def test_non_belief_changes_skip_checks_4_and_5(setup):
    store, _, rid = setup
    res = run(store, {"action": "down_weight", "target": rid, "base_sha256": record_digest(store, rid),
                      "factor": 0.5, "reason": "Rarely useful.",
                      "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]})
    assert res.outcome == PASS and res.item["review_tier"] == 1


# ------------------------------------------------------------------ check 6


def test_check6_a_stale_base_digest_is_rejected(setup):
    store, _, rid = setup
    res = run(store, supersede(store, rid, base_sha256="f" * 64))
    assert res.outcome == REJECT and any("base_sha256" in r for r in res.reasons)


# ------------------------------------------------------------------ check 7


def test_check7_a_rejected_proposal_is_not_raised_again_without_new_evidence(setup):
    store, src, rid = setup
    first = run(store, supersede(store, rid))
    append_rejection(store, "20261207T120000Z-rot-aaaaaa", first.item)
    again = run(store, supersede(store, rid))
    assert again.outcome == REJECT and any("rejected" in r for r in again.reasons)
    write_files(src, {"ops/approvals.md": APPROVED.replace("2026-11-30", "2026-12-01")})
    p = supersede(store, rid)
    p["evidence"][0]["quote"] = "| Acme Hosting | Approved | 2026-12-01 |"
    assert run(store, p).outcome != REJECT


# ------------------------------------------------------- flags about the store


def store_flag(store, *ids, target=None, **over):
    p = {"action": "flag", "target": target or ids[0], "base_sha256": record_digest(store, target or ids[0]),
         "reasoning": "These two cannot both be followed.",
         "cites": [{"id": i, "sha256": record_digest(store, i)} for i in ids]}
    p.update(over)
    return p


def test_a_flag_may_cite_records_with_current_digests(setup):
    store, _, rid = setup
    res = run(store, store_flag(store, rid))
    assert res.outcome == PASS and res.item["cites"][0]["id"] == rid


def test_a_flag_citing_a_stale_digest_is_rejected(setup):
    store, _, rid = setup
    p = store_flag(store, rid)
    p["cites"][0]["sha256"] = "a" * 64
    assert run(store, p).outcome == REJECT


def test_only_a_flag_may_cite_records(setup):
    store, _, rid = setup
    p = supersede(store, rid, cites=[{"id": rid, "sha256": record_digest(store, rid)}])
    assert run(store, p).outcome == REJECT


def test_contradiction_output_is_always_a_flag_on_two_records(sstore):
    a = sstore.capture(selected_input(id="rule-a", subject="x/a")).id
    from conftest import basic_input
    b = sstore.capture(basic_input(id="rule-b", subject="x/b")).id
    ok = run(sstore, store_flag(sstore, a, b), curator="contradiction")
    assert ok.outcome == PASS
    one = run(sstore, store_flag(sstore, a), curator="contradiction")
    assert one.outcome == REJECT
    not_flag = run(sstore, supersede(sstore, a), curator="contradiction")
    assert not_flag.outcome == REJECT


def test_flag_only_mode_turns_changes_into_flags(tmp_path, clock, src):
    store = store_on(tmp_path, clock, src, "minimal")
    rid = store.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    res = run(store, supersede(store, rid), flag_only=True)
    assert res.outcome == FLAG and res.item["downgraded_from"] == "supersede"


def test_selection_bounds_what_a_runtime_may_target(setup):
    store, _, rid = setup
    res = run(store, supersede(store, rid), selection={"some-other-id"})
    assert res.outcome == REJECT and any("selected" in r for r in res.reasons)


def test_28_why_output_saved_into_a_source_is_rejected_as_evidence(setup):
    """DESIGN test 28, second half: `why` output carries the historical
    banner and is rejected as evidence, even copied into a source file."""
    from tendmemory.history import render_why, why

    store, src, rid = setup
    write_files(src, {"notes/why.md": render_why(why(store, rid))})
    for select in ({"kind": "whole"}, {"kind": "lines", "from": 3, "to": 4}):
        p = supersede(store, rid, evidence=[{"ref": "notes/why.md", "select": select}])
        res = run(store, p)
        assert res.outcome == REJECT and "history-class" in " ".join(res.reasons), (select, res.reasons)


def test_credential_shaped_content_in_a_proposal_is_rejected(setup):
    store, _, rid = setup
    for field in ("reasoning", "successor"):
        secret = "key AKIA" + "Q7" * 8
        p = supersede(store, rid)
        if field == "successor":
            p["successor"] = {"claim": "The deploy key is " + secret}
        else:
            p["reasoning"] = secret
        res = run(store, p)
        assert res.outcome == REJECT and "credential" in " ".join(res.reasons), field


def test_a_held_item_at_apply_without_a_statement_is_rejected(setup):
    store, _, rid = setup
    p = {"action": "retract", "target": rid, "base_sha256": record_digest(store, rid),
         "kind": "withdrawn", "reason": "The owner asked to forget it.", "evidence": []}
    ctx = GateContext.for_apply(store, "retract", {"run": "r", "seq": 1, "by": "owner", "statements": {}})
    res = gate.check(store, p, ctx)
    assert res.outcome == REJECT and "statement" in " ".join(res.reasons)


# ------------------------------------------------------------ apply phase and policy


def _held_retract(store, rid, **over):
    p = {"id": "retract-001", "action": "retract", "target": rid, "base_sha256": record_digest(store, rid),
         "kind": "withdrawn", "reason": "The owner asked to forget it.", "evidence": [],
         "review_source": {"ref": "review:run-a/1#retract-001", "authority": "agent_report",
                           "observed_at": "2026-12-07T12:00:00Z", "quote": "Forget it."}}
    p.update(over)
    return p


def _apply_ctx(store, by="owner", text="Forget it."):
    return GateContext.for_apply(store, "retract", {"run": "run-a", "seq": 1, "by": by, "statements": {
        "retract-001": {"by": by, "at": "2026-12-07T12:00:00Z", "text": text}}})


def test_the_review_source_must_match_the_decision_record(setup):
    store, _, rid = setup
    assert gate.check(store, _held_retract(store, rid), _apply_ctx(store)).outcome == PASS
    other_run = _held_retract(store, rid)
    other_run["review_source"] = dict(other_run["review_source"], ref="review:run-b/1#retract-001")
    res = gate.check(store, other_run, _apply_ctx(store))
    assert res.outcome == REJECT and "resolve" in " ".join(res.reasons)
    res = gate.check(store, _held_retract(store, rid), _apply_ctx(store, text="Something else."))
    assert res.outcome == REJECT and "differs" in " ".join(res.reasons)
    assert run(store, _held_retract(store, rid)).outcome == REJECT   # a curator cannot add one
    # Stamped above what the kernel recomputes for a stored statement (choice 86).
    high = _held_retract(store, rid)
    high["review_source"] = dict(high["review_source"], authority="principal_statement")
    res = gate.check(store, high, _apply_ctx(store))
    assert res.outcome == REJECT and "recomputes" in " ".join(res.reasons)


def test_at_apply_a_proposal_that_would_be_a_flag_is_rejected(setup):
    store, _, rid = setup
    ctx = GateContext.for_apply(store, "rot", {"run": "r", "seq": 1, "by": "owner", "statements": {}})
    p = supersede(store, rid)
    p["evidence"][0]["sha256"] = span_digest(APPROVED_ROW)   # as reviewed
    res = gate.check(store, p, ctx)
    assert res.outcome == REJECT and "would be a flag now" in " ".join(res.reasons)


def test_a_sensitive_record_is_not_a_target(setup):
    from conftest import hand_write

    store, _, rid = setup
    hand_write(store, "records", {"schema_version": 1, "id": "secret-thing", "type": "semantic", "mode": "value",
                                  "subject": "x/secret", "claim": "[sensitive]", "status": "active",
                                  "sensitive": True, "sources": [{"ref": "session:a"}]})
    res = run(store, {"action": "flag", "target": "secret-thing", "base_sha256": record_digest(store, "secret-thing"),
                      "reasoning": "x", "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]})
    assert res.outcome == REJECT and "sensitive" in " ".join(res.reasons)


def test_a_procedural_record_has_no_successor_in_this_version(tmp_path, clock, src):
    from conftest import hand_write

    store = store_on(tmp_path, clock, src, "minimal")
    rid = store.capture(selected_input()).id
    path = store.root / "records" / (rid + ".md")
    from tendmemory.recordfile import read_text, split_record_file
    record, body = split_record_file(read_text(path))
    hand_write(store, "records", dict(record, type="procedural"), body)
    write_files(src, {"ops/approvals.md": APPROVED})
    res = run(store, supersede(store, rid))
    assert res.outcome == REJECT and "rule" in " ".join(res.reasons)


def test_add_is_refused_at_the_gate(setup):
    store, _, rid = setup
    res = run(store, {"action": "add", "target": rid, "base_sha256": record_digest(store, rid),
                      "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]})
    assert res.outcome == REJECT and "not applied by this version" in " ".join(res.reasons)


def test_a_record_in_records_that_is_not_active_is_not_a_target(setup):
    """A hand-edited status in records/ (lint reports it) is not a target either."""
    from conftest import hand_write
    from tendmemory.recordfile import read_text, split_record_file

    store, _, rid = setup
    record, body = split_record_file(read_text(store.root / "records" / (rid + ".md")))
    hand_write(store, "records", dict(record, status="superseded", valid_to="2026-12-07",
                                      superseded_by="someone-else"), body)
    res = run(store, supersede(store, rid))
    assert res.outcome == REJECT and "not an active record" in " ".join(res.reasons)
