"""`tendmem retract`: "forget this" as a proposal, then review, then apply
(DESIGN section 6; section 10, CLI).

Tests named test_02_* implement DESIGN section 9 conformance test 2."""
import json

import pytest

from tendmemory import curate, person, review
from tendmemory.history import history
from tendmemory.proposals import load_run
from tendmemory.recall import recall
from tendmemory.store import CaptureRejected, StoreError

from conftest import ACME_ROW, REGISTER, basic_input, selected_input, store_on, write_files


@pytest.fixture
def at_terminal(monkeypatch):
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0])


def retract_and_apply(store, rid, kind, **kw):
    result = curate.retract(store, rid, kind, **kw)
    [item] = load_run(store, result.run)["items"]
    if item["action"] == "flag":
        out = review.decide(store, result.run, resolve={item["id"]: "retract:" + kind},
                            statements={item["id"]: "Forget this record."}, confirm_as_person=True)
    else:
        out = review.decide(store, result.run, accept=[item["id"]], statements={item["id"]: "Forget this record."},
                            confirm_as_person=True)
    applied = review.apply(store, result.run, out["review_sha256"])
    assert applied.applied == [item["id"]], applied.refused
    return result.run


def test_retract_writes_a_proposal_not_a_change(sstore):
    rid = sstore.capture(basic_input()).id
    result = curate.retract(sstore, rid, "withdrawn")
    [item] = load_run(sstore, result.run)["items"]
    assert item["action"] == "retract" and item["kind"] == "withdrawn" and item["held_for_person"] is True
    assert sstore.get(rid).id == rid
    receipts = sorted((sstore.root / "receipts").glob("*-proposal.json"))
    assert receipts and json.loads(receipts[-1].read_text(encoding="utf-8"))["run"] == result.run


def test_retract_refuses_an_unknown_kind_and_a_missing_record(sstore):
    rid = sstore.capture(basic_input()).id
    with pytest.raises(StoreError):
        curate.retract(sstore, rid, "deleted")
    with pytest.raises(StoreError):
        curate.retract(sstore, "no-such-record", "withdrawn")


@pytest.mark.parametrize("kind", ["withdrawn", "never_true"])
def test_02_after_retract_no_default_read_returns_it_and_capture_of_the_claim_is_refused(
        sstore, at_terminal, kind):
    rid = sstore.capture(basic_input()).id
    claim = sstore.load(rid)[1]["claim"]
    keep = sstore.capture(basic_input(id="unrelated-one", subject="x/unrelated",
                                      claim="The staging host is staging-2.")).id
    keep_bytes = (sstore.root / "records" / (keep + ".md")).read_bytes()
    retract_and_apply(sstore, rid, kind)
    d, rec, _ = sstore.load(rid)
    assert d == "history" and rec["status"] == "retracted" and rec["retraction"]["kind"] == kind
    assert "valid_to" not in rec and "superseded_by" not in rec
    ev = rec["retraction"]["evidence"]
    # Stamped with what the kernel recomputes for a stored statement (choice 86).
    assert ev[-1]["authority"] == "agent_report" and ev[-1]["ref"].startswith("review:")
    got = sstore.get(rid)
    assert got.record is None
    assert recall(sstore, "quick test suite").entries == []
    # The unrelated record is untouched.
    assert (sstore.root / "records" / (keep + ".md")).read_bytes() == keep_bytes
    # History is its own verb.
    assert history(sstore, rid)["records"][0]["id"] == rid
    # Capture of the same claim, as from an old transcript, is refused.
    with pytest.raises(CaptureRejected, match="retracted"):
        sstore.capture(basic_input(id="again-one", subject="x/again", claim="  " + claim.upper() + " "))


def test_02_a_retracted_claim_is_not_brought_back_as_a_successor(tmp_path, clock, src, at_terminal):
    store = store_on(tmp_path, clock, src, "minimal")
    gone = store.capture(basic_input(id="gone-one", subject="x/gone", claim="Acme is approved.")).id
    retract_and_apply(store, gone, "never_true")
    rid = store.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    from tendmemory.proposals import record_digest
    p = {"action": "supersede", "target": rid, "base_sha256": record_digest(store, rid),
         "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}],
         "successor": {"claim": "Acme is approved."}}
    run = curate.curate(store, "rot", proposals=[p]).run
    sid = [i["id"] for i in load_run(store, run)["items"] if i["action"] == "supersede"][0]
    out = review.decide(store, run, accept=[sid], confirm_as_person=True)
    result = review.apply(store, run, out["review_sha256"])
    assert result.applied == [] and "retracted" in result.refused[0]["reasons"][0]


def test_never_true_with_evidence_carries_the_kernels_read(tmp_path, clock, src, at_terminal):
    # Minimal profile: the request is not turned into a flag, so the item
    # applied is the request itself.
    mstore = store_on(tmp_path, clock, src, "minimal")
    rid = mstore.capture(selected_input()).id
    run = retract_and_apply(mstore, rid, "never_true",
                            evidence=[{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}],
                            reason="Captured from a misread register.")
    assert load_run(mstore, run)["items"][0]["action"] == "retract"
    ev = mstore.load(rid)[1]["retraction"]["evidence"]
    assert ev[0]["ref"] == "ops/approvals.md" and len(ev[0]["sha256"]) == 64
    assert mstore.load(rid)[1]["retraction"]["reason"] == "Captured from a misread register."


def test_a_request_the_gate_turned_into_a_flag_rests_on_the_persons_statement(sstore, src, at_terminal):
    # With no `original` resolution, a person resolves the flag with a
    # retract of their own, resting on their statement only.
    rid = sstore.capture(selected_input()).id
    run = retract_and_apply(sstore, rid, "never_true",
                            evidence=[{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}],
                            reason="Captured from a misread register.")
    assert load_run(sstore, run)["items"][0]["action"] == "flag"
    ev = sstore.load(rid)[1]["retraction"]["evidence"]
    assert [e["ref"].startswith("review:") for e in ev] == [True]
