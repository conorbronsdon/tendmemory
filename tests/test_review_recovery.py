"""A reviewed change is recoverable only from a matching, audited history."""
import pytest

from test_apply import sup, NEW_CLAIM, APPROVED, at_terminal, selected_input, write_files
from test_slice_c_fixes3 import mstore, two_rules, change_validity, contradiction
from test_slice_c_fixes7 import _rewrite_run
from test_follow_up import stale
from tendmemory import curate, review, proposals, review_queue, follow_up
from tendmemory.store import StoreError


def original(store, src):
    rid = store.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    result = curate.curate(store, "rot", proposals=[sup(store, rid)])
    [flag] = [i for i in result.items if i.get("downgraded_from")]
    return rid, result.run, flag["id"]


def test_original_claim_is_visible_and_bound(sstore, src, at_terminal):
    rid, run, iid = original(sstore, src)
    assert NEW_CLAIM in review.show(sstore, run, "diff")
    with pytest.raises(StoreError, match="statement"):
        review.decide(sstore, run, resolve={iid: "original"}, confirm_as_person=True)
    out = review.decide(sstore, run, resolve={iid: "original"}, statements={iid: NEW_CLAIM},
                        confirm_as_person=True)
    assert review.apply(sstore, run, out["review_sha256"]).applied == [iid]
    assert sstore.load(sstore.load(rid)[1]["superseded_by"])[1]["claim"] == NEW_CLAIM
    assert not review_queue.overview(sstore)["partial"]


def test_original_cannot_be_substituted(sstore, src, at_terminal):
    rid, run, iid = original(sstore, src)

    def edit(data):
        next(i for i in data["items"] if i["id"] == iid)["original"]["successor"]["claim"] = "Different"

    _rewrite_run(sstore, run, edit)
    with pytest.raises(StoreError, match="verify"):
        review.decide(sstore, run, resolve={iid: "original"}, statements={iid: "Different"},
                      confirm_as_person=True)


def test_reraised_flag_requires_a_matching_receipt(mstore):
    a, b = two_rules(mstore)
    run, old = contradiction(mstore, a, b)
    change_validity(mstore, a)
    later, new = contradiction(mstore, a, b)
    assert proposals.flag_state(mstore, run, old)[0] == "closed"
    assert review_queue.overview(mstore)["counts"]["needs_recheck"] == 0
    _rewrite_run(mstore, later, lambda data: data["items"][0].update(reasoning="Edited"))
    assert proposals.flag_state(mstore, run, old)[0] == "needs_recheck"


def test_retry_requires_a_new_decision_and_preserves_history(mstore, src, at_terminal):
    rid, run, iid, first = stale(mstore, src)
    assert iid not in proposals.decided(mstore, run)
    second = review.decide(mstore, run, accept=[iid], confirm_as_person=True)
    assert review_queue.overview(mstore)["counts"]["awaiting_apply"] == 1
    with pytest.raises(StoreError, match="already applied"):
        review.apply(mstore, run, first["review_sha256"])
    write_files(src, {"ops/approvals.md": APPROVED})
    assert review.apply(mstore, run, second["review_sha256"]).applied == [iid]
    assert [r["outcome"] for r in follow_up.outcomes(mstore, run)["items"]] == ["stale", "applied"]
    assert not review_queue.overview(mstore)["runs"]


def test_report_requires_a_live_plan_and_human_acceptance(mstore, at_terminal):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    ref = proposals.flag_ref(run, flag)
    plan = curate.plan(mstore, "contradiction")
    with pytest.raises(StoreError, match="plan"):
        curate.curate(mstore, "contradiction", conflict_gone=ref, plan_id="0" * 64)
    report = curate.curate(mstore, "contradiction", conflict_gone=ref, plan_id=plan["plan_id"])
    [item] = report.items
    assert proposals.open_flags(mstore)[a][0][0] == run
    assert "conflict" in review.show(mstore, report.run)
    review.decide(mstore, report.run, accept=[item["id"]], confirm_as_person=True)
    assert not proposals.open_flags(mstore)
    assert not review_queue.overview(mstore)["runs"]
    _rewrite_run(mstore, report.run, lambda data: data["items"][0].update(reasoning="Edited"))
    assert proposals.open_flags(mstore)[a][0][0] == run


def test_low_acceptance_requires_a_person_to_reset(mstore, at_terminal):
    from test_slice_c_fixes import three_rejected_passes
    from test_slice_c_fixes3 import down
    from tendmemory.cli import main

    mstore.config_change("curation.accept_floor", "0.25")
    rid = three_rejected_passes(mstore)
    for n in range(4):
        result = curate.curate(mstore, "rot", proposals=[down(mstore, rid, n)])
        assert all(i["action"] == "flag" for i in result.items)
        assert curate.plan(mstore, "rot")["flag_only"]
    args = ["--store", str(mstore.root), "budget", "--reset-flag-only"]
    assert main(args) == 4
    assert main(args + ["--confirm-as-person"]) == 0
    assert curate.curate(mstore, "rot", proposals=[down(mstore, rid, 9)]).items[0]["action"] == "down_weight"


@pytest.mark.parametrize("change", ["id_only", "extra", "bad_read", "legacy", "wrong_decision"])
def test_incomplete_receipt_never_reopens(mstore, src, at_terminal, monkeypatch, change):
    _, run, iid, _ = stale(mstore, src)
    receipts = mstore.counted_receipts()
    receipt = next(r for _, r in receipts[0] if r.get("kind") == "apply")
    row = receipt["stale"][0]
    if change == "id_only":
        receipt["stale"] = [{"id": iid}]
    elif change == "extra":
        row["extra"] = True
    elif change == "bad_read":
        row["new_read"] = [{"id": "other", "sha256": None}]
    elif change == "legacy":
        del row["reasons"]
    else:
        receipt["review_sha256"] = "0" * 64
    monkeypatch.setattr(mstore, "counted_receipts", lambda: receipts)
    assert proposals.decided(mstore, run)[iid] == "accepted"
    assert not review_queue.overview(mstore)["counts"]["proposals"]


def test_acceptance_window_refuses_changed_pass(mstore, at_terminal):
    from test_slice_c_fixes import three_rejected_passes

    mstore.config_change("curation.accept_floor", "0.35")
    three_rejected_passes(mstore)
    [run, *_] = proposals.iter_runs(mstore)
    _rewrite_run(mstore, run, lambda data: data["items"][0].update(reason="Changed"))
    with pytest.raises(StoreError, match="verify"):
        curate.curate(mstore, "rot")

    curate.reset_flag_only(mstore, confirm_as_person=True)
    assert not curate.plan(mstore, "rot")["flag_only"]


@pytest.mark.parametrize("attempts", [0, 2])
def test_bad_receipt_cannot_restart_forced_attempts(mstore, monkeypatch, attempts):
    a, b = two_rules(mstore)
    run, old = contradiction(mstore, a, b)
    change_validity(mstore, a)
    for _ in range(attempts):
        curate.curate(mstore, "contradiction", proposals=[])
    audit = review_queue.audit_history(mstore)
    monkeypatch.setattr(review_queue, "audit_history", lambda store: audit._replace(bad=1))
    assert not proposals.needs_recheck(mstore, "contradiction")
    assert proposals.flag_state(mstore, run, old)[0] == "recheck_escalated"
    queue = review_queue.overview(mstore)
    assert queue["partial"] and queue["counts"]["recheck_escalated"] == 1


def test_unusable_config_receipt_never_raises_caps(mstore, monkeypatch):
    mstore.config_change("curation.records", "1")
    receipt = mstore._last_config_receipt()
    receipt["config"]["curation"]["records"] = 0
    monkeypatch.setattr(mstore, "_last_config_receipt", lambda: receipt)
    (mstore.root / "config.yaml").write_text("broken", encoding="utf-8")
    with pytest.raises(StoreError, match="config"):
        curate.curate(mstore, "rot")
    assert curate.plan(mstore, "rot")["budget"]["records"] == 1


def test_cli_report_cannot_settle_changed_records(mstore, at_terminal, capsys):
    import json
    from tendmemory.cli import main

    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    args = ["--store", str(mstore.root), "curate", "contradiction"]
    assert main(args + ["--plan"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert main(args + ["--conflict-gone", proposals.flag_ref(run, flag),
                        "--plan-id", plan["plan_id"], "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["rechecks"][0]["outcome"] == "reported"
    change_validity(mstore, b)
    with pytest.raises(StoreError, match="changed"):
        review.decide(mstore, result["run"], accept=[result["items"][0]["id"]], confirm_as_person=True)
    assert proposals.open_flags(mstore)[a][0][0] == run


def test_rejected_report_leaves_original_flag(mstore, at_terminal):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    plan = curate.plan(mstore, "contradiction")
    report = curate.curate(mstore, "contradiction", conflict_gone=proposals.flag_ref(run, flag),
                           plan_id=plan["plan_id"])
    review.decide(mstore, report.run, reject=[report.items[0]["id"]], confirm_as_person=True)
    assert proposals.open_flags(mstore)[a][0][0] == run
    assert review_queue.overview(mstore)["counts"]["needs_recheck"] == 1


def test_older_outcome_cannot_generate_another_followup_after_rejection(mstore, src, at_terminal):
    _, run, iid, _ = stale(mstore, src)
    review.decide(mstore, run, reject=[iid], confirm_as_person=True)
    assert not review_queue.overview(mstore)["runs"]
    with pytest.raises(StoreError, match="current"):
        follow_up.request(mstore, run, iid, True)


def test_acceptance_floor_does_not_count_unreviewed_passes(mstore):
    from conftest import basic_input
    from test_slice_c_fixes3 import down

    mstore.config_change("curation.accept_floor", "1")
    rid = mstore.capture(basic_input()).id
    for n in range(4):
        result = curate.curate(mstore, "rot", proposals=[down(mstore, rid, n)])
        assert result.items[0]["action"] == "down_weight"
    assert mstore.config_change("curation.accept_floor", "0")["status"] == "pending"


def test_one_item_show_uses_the_whole_run_s_decision_state(mstore, src, at_terminal):
    """The page shows one item; a decision cleared by a counted stale apply
    must not reappear as accepted because the run was filtered first."""
    rid, run, iid, first = stale(mstore, src)
    assert review.show(mstore, run, "json", only=iid)["decided"] == {}
    assert iid not in proposals.decided(mstore, run)
