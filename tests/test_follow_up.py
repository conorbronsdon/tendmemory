"""A stale decision can prompt fresh review, never automatic replay."""
import json

import pytest

from conftest import basic_input, write_files
from test_apply import APPROVED, accepted_supersede, at_terminal, mstore
from tendmemory import cli, curate, person, proposals, review
from tendmemory.store import StoreError


def stale(store, src):
    rid, run, sid, out = accepted_supersede(store, src)
    write_files(src, {"ops/approvals.md": APPROVED.replace("2026-11-30", "2026-12-01")})
    result = review.apply(store, run, out["review_sha256"])
    assert result.stale[0]["id"] == sid
    # Resolve the separate automated rot flag before requesting a new one.
    existing = [flag["id"] for _, flag in proposals.open_flags(store)[rid]]
    review.decide(store, run, acknowledge=existing, confirm_as_person=True)
    return rid, run, sid, out


def test_stale_item_can_start_fresh_review(mstore, src, at_terminal, capsys):
    rid, run, sid, out = stale(mstore, src)
    args = ["--store", str(mstore.root), "review", run]
    assert cli.main(args + ["--outcomes", "--format", "json"]) == 0
    payload = capsys.readouterr().out
    assert "approvals.md" not in payload and "Hosting" not in payload
    assert json.loads(payload)["items"] == [
        {"id": sid, "action": "supersede", "target": rid, "outcome": "stale", "review_seq": 1}]
    assert cli.main(args + ["--follow-up", sid]) == 4
    before = mstore.load(rid)
    assert cli.main(args + ["--follow-up", sid, "--confirm-as-person"]) == 0
    assert mstore.load(rid) == before
    [(fresh, flag)] = proposals.open_flags(mstore)[rid]
    assert flag["action"] == "flag" and flag["evidence"] == []
    assert "successor" not in flag and "review_source" not in flag
    assert fresh != run and run in flag["reasoning"] and sid in flag["reasoning"]
    assert cli.main(args + ["--follow-up", sid, "--confirm-as-person"]) == 1
    assert review.show(mstore, run, fmt="json")["decided"][sid] == "accepted"
    with pytest.raises(StoreError, match="already applied"):
        review.apply(mstore, run, out["review_sha256"])


def test_decisions_without_apply_and_successes_cannot_flag(mstore, src, at_terminal):
    from tendmemory import follow_up

    rid, run, sid, out = accepted_supersede(mstore, src)
    assert not follow_up.outcomes(mstore, run)["items"]
    with pytest.raises(StoreError):
        follow_up.request(mstore, run, sid, True)
    review.apply(mstore, run, out["review_sha256"])
    assert follow_up.outcomes(mstore, run)["items"][0]["outcome"] == "applied"
    with pytest.raises(StoreError):
        follow_up.request(mstore, run, sid, True)
    assert not proposals.open_flags(mstore)


def test_direct_request_audit(mstore, at_terminal):
    from tendmemory import follow_up

    rid = mstore.capture(basic_input()).id
    run = curate.retract(mstore, rid, "withdrawn").run
    out = review.decide(mstore, run, accept=["retract-001"], statements={"retract-001": "Withdraw this."},
                        confirm_as_person=True)
    review.apply(mstore, run, out["review_sha256"])
    assert follow_up.outcomes(mstore, run)["items"][0]["outcome"] == "applied"


def test_follow_up_rechecks_reviewed_file_after_confirmation(mstore, src, at_terminal, monkeypatch):
    from tendmemory import follow_up

    rid, run, sid, out = stale(mstore, src)

    def alter(prompt):
        with out["path"].open("ab") as file:
            file.write(b" ")
        return prompt.split("Type ", 1)[1].split(" to confirm", 1)[0]

    monkeypatch.setattr(person, "ask", alter)
    with pytest.raises(StoreError):
        follow_up.request(mstore, run, sid, True)
    assert not proposals.open_flags(mstore)


def test_outcomes_refuse_mixed_mutations(mstore, src, at_terminal):
    _, run, sid, _ = stale(mstore, src)
    for flags in [["--outcomes", "--reject", sid], ["--outcomes", "--follow-up", sid],
                  ["--follow-up", sid, "--format", "html"], ["--outcomes", "--confirm-as-person"]]:
        assert cli.main(["--store", str(mstore.root), "review", run] + flags) == 1


def test_propose_is_a_counted_operation(mstore):
    from tendmemory.follow_up import outcomes

    rid = mstore.capture(basic_input()).id
    result = curate.write_request_run(mstore, "propose", {
        "action": "flag", "target": rid, "base_sha256": proposals.record_digest(mstore, rid),
        "reasoning": "Recheck the evidence.", "cites": [{"id": rid, "sha256": proposals.record_digest(mstore, rid)}],
    })
    assert not mstore.counted_receipts()[1]
    assert outcomes(mstore, result.run)["items"] == []


def test_ambiguous_receipts_and_run_documents_are_refused(mstore, src, at_terminal):
    from tendmemory.store import UNPARSED, parse_receipt

    assert parse_receipt(b'{"kind":"apply","nested":{"x":1,"x":2}}') is UNPARSED
    assert parse_receipt(b'{"x":NaN}') is UNPARSED
    _, run, _, out = accepted_supersede(mstore, src)
    path = out["path"]
    path.write_bytes(path.read_bytes().replace(b'"seq": 1', b'"seq": 2, "seq": 1'))
    with pytest.raises(proposals.RunRefused):
        proposals.load_run(mstore, run)
