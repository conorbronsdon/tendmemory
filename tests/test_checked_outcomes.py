"""Receipt-bound apply outcomes used for review and aggregate cost reports."""
import copy
import hashlib
import json

import pytest

from conftest import basic_input, write_files
from tendmemory import curate, proposals, review
from test_apply import APPROVED, accepted_supersede, at_terminal, mstore  # noqa: F401


def receipts(store, run):
    counted, _ = store.counted_receipts()
    related = [r for _, r in counted if r.get("run") == run]
    origin, = [r for r in related if r["kind"] in ("pass", "proposal")]
    applies = [r for r in related if r["kind"] == "apply"]
    return origin, applies


def test_direct_retraction_has_an_outcome_without_a_pass(mstore, at_terminal):
    rid = mstore.capture(basic_input()).id
    run = curate.retract(mstore, rid, "withdrawn").run
    iid = "retract-001"
    decision = review.decide(mstore, run, accept=[iid], statements={iid: "Private statement."},
                             confirm_as_person=True)
    assert proposals.checked_outcomes(mstore, *receipts(mstore, run)) == []
    assert review.apply(mstore, run, decision["review_sha256"]).applied == [iid]
    assert proposals.checked_outcomes(mstore, *receipts(mstore, run)) == [
        {"id": iid, "action": "retract", "target": rid, "outcome": "applied", "review_seq": 1}]


@pytest.mark.parametrize("kind", ["changed", "missing", "refused"])
def test_complete_matched_outcomes_only(mstore, src, at_terminal, kind):
    rid, run, iid, decision = accepted_supersede(mstore, src)
    if kind == "changed":
        write_files(src, {"ops/approvals.md": APPROVED.replace("2026-11-30", "2026-12-01")})
    elif kind == "missing":
        (src / "ops/approvals.md").unlink()
    else:
        mstore.renew_by_person(rid, "2027-06-01", confirm_as_person=True)
    review.apply(mstore, run, decision["review_sha256"])
    origin, (receipt,) = receipts(mstore, run)
    outcome = "refused" if kind == "refused" else "stale"
    assert proposals.checked_outcomes(mstore, origin, [receipt]) == [
        {"id": iid, "action": "supersede", "target": rid, "outcome": outcome, "review_seq": 1}]
    bad = [dict(receipt, extra="secret-canary"), dict(receipt, review_seq=True),
           dict(receipt, approver="wrong"), dict(receipt, review_sha256="0" * 64),
           dict(receipt, run=run + "extra"), dict(receipt, applied=[iid]), dict(receipt, stale=[], refused=[]),
           dict(receipt, stale=[], refused=[{"id": iid, "count": True}]),
           dict(receipt, stale=[], refused=[{"id": iid, "count": 1, "text": "private"}])]
    for read in ({"ref": "other", "sha256": "1" * 64}, {"id": "other", "sha256": None},
                 {"ref": "ops/approvals.md", "sha256": 0},
                 {"ref": "ops/approvals.md", "sha256": "1" * 64, "other": True}):
        bad.append(dict(receipt, refused=[], stale=[{"id": iid, "new_read": [read]}]))
    for invalid in bad:
        with pytest.raises(proposals.ProposalError) as exc:
            proposals.checked_outcomes(mstore, origin, [invalid])
        assert "secret-canary" not in str(exc.value)
    with pytest.raises(proposals.ProposalError):
        proposals.checked_outcomes(mstore, origin, [receipt, copy.deepcopy(receipt)])


def test_review_payload_must_still_derive_from_proposal(mstore, src, at_terminal):
    _, run, _, decision = accepted_supersede(mstore, src)
    review.apply(mstore, run, decision["review_sha256"])
    origin, (receipt,) = receipts(mstore, run)
    data = json.loads(decision["path"].read_bytes())
    entry = data["accepted"][0]
    entry["item"]["successor"]["claim"] = "A different claim."
    entry["digest"] = proposals.digest(entry["item"])
    raw = json.dumps(data).encode("utf-8")
    decision["path"].write_bytes(raw)
    receipt["review_sha256"] = hashlib.sha256(raw).hexdigest()
    with pytest.raises(proposals.ProposalError):
        proposals.checked_outcomes(mstore, origin, [receipt])
