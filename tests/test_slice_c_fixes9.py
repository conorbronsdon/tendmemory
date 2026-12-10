"""Round 19: a scope cut. Review state changes only when a person acts:
no `original` resolution, no recheck that closes an old flag, no apply
receipt that reopens an accepted item. Apply reads receipt facts only from
the checked loader, `retracted_claim` reads history through no link, and
an item id takes the width the pass cap needs."""

import json

import pytest

from test_slice_c_fixes3 import at_terminal, change_validity, contradiction, down, labelled, mstore, two_rules  # noqa: F401
from test_slice_c_fixes7 import _rewrite_run
from test_slice_c_fixes8 import _dir_link, _item, refused
from test_stage2_review import forge
from tendmemory import curate, review
from tendmemory import proposals as props
from tendmemory.proposals import load_run
from tendmemory.recordfile import read_text, render_record_file, split_record_file
from tendmemory.store import StoreError

from conftest import basic_input, git, selected_input


def _downgraded(store):
    """A pass whose one item is a change the gate turned into a flag."""
    rid = store.capture(selected_input()).id
    p = dict(down(store, rid), evidence=[{"ref": "ops/nothing-here.md", "select": {"kind": "whole"}}])
    result = curate.curate(store, "rot", proposals=[p])
    [item] = result.items
    assert item["action"] == "flag" and item["downgraded_from"] == "down_weight", item
    return rid, result.run, item


def _rewrite_decision(store, run, seq, change):
    path = store.root / "proposals" / run / "decisions" / ("%d.json" % seq)
    data = json.loads(read_text(path))
    change(data)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    git(store.root, "add", "-A")
    git(store.root, "commit", "-q", "-m", "notes: edit by hand")


# ------------------------------------------------ cut 1: the `original` resolution


def test_r19_a_downgraded_flag_carries_no_original_and_original_is_no_resolution(mstore, at_terminal):
    rid, run, flag = _downgraded(mstore)
    assert "original" not in flag
    with pytest.raises(StoreError, match="resolution is one of"):
        review.decide(mstore, run, resolve={flag["id"]: "original"}, statements={flag["id"]: "Rarely used."},
                      confirm_as_person=True)
    # A person still resolves it with a change of their own.
    out = review.decide(mstore, run, resolve={flag["id"]: "retract:withdrawn"},
                        statements={flag["id"]: "Rarely used."}, confirm_as_person=True)
    assert review.apply(mstore, run, out["review_sha256"]).applied == [flag["id"]]


def test_r19_a_stored_original_on_a_flag_refuses_the_run(mstore):
    rid, run, flag = _downgraded(mstore)
    original = {"action": "down_weight", "target": rid, "base_sha256": flag["base_sha256"],
                "evidence": flag["evidence"], "review_tier": 2, "factor": 0.5, "reason": "Rarely used 0."}
    _rewrite_run(mstore, run, lambda data: _item(data, flag["id"]).__setitem__("original", original))
    refused(mstore, run)


def test_r19_a_stored_original_resolution_refuses_the_run(mstore, at_terminal):
    rid, run, flag = _downgraded(mstore)
    out = review.decide(mstore, run, resolve={flag["id"]: "retract:withdrawn"},
                        statements={flag["id"]: "Rarely used."}, confirm_as_person=True)
    _rewrite_decision(mstore, run, out["seq"], lambda d: d["accepted"][0].__setitem__("resolution", "original"))
    refused(mstore, run)


# ------------------------------------------------ cut 2: rechecks that close flags


def labels(store):
    return {(r, i["id"]) for flags in props.open_flags(store).values() for r, i in flags}


def test_r19_a_reraised_flag_leaves_the_old_flag_for_a_person(mstore, at_terminal):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    run2, new = contradiction(mstore, a, b)
    assert [r["outcome"] for r in load_run(mstore, run2)["rechecks"]] == ["re-raised"]
    assert props.flag_state(mstore, run, flag)[0] == "needs_recheck"
    assert {(run, flag["id"]), (run2, new["id"])} <= labels(mstore)
    # A person acknowledging it is what takes it off the list.
    review.decide(mstore, run, acknowledge=[flag["id"]], confirm_as_person=True)
    assert (run, flag["id"]) not in labels(mstore) and (run2, new["id"]) in labels(mstore)


def test_r19_a_stored_proposed_recheck_with_no_items_closes_nothing(mstore):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    later = curate.curate(mstore, "contradiction", proposals=[], budget_tokens=1).run
    ref = "%s#%s" % (run, flag["id"])
    _rewrite_run(mstore, later, lambda data: data.__setitem__(
        "rechecks", [{"flag": ref, "outcome": "proposed", "items": []}]))
    assert props.flag_state(mstore, run, flag)[0] == "needs_recheck" and labelled(mstore, flag["id"])


def test_r19_forced_passes_that_propose_escalate_to_a_person(mstore):
    a = mstore.capture(selected_input()).id
    flag = {"action": "flag", "target": a, "base_sha256": props.record_digest(mstore, a), "reasoning": "Looks rare.",
            "evidence": [{"ref": "ops/approvals.md", "select": {"kind": "whole"}}]}
    first = curate.curate(mstore, "rot", proposals=[flag])
    [item] = [i for i in first.items if i["origin"] == "runtime"]
    change_validity(mstore, a)
    for n in (1, 2):
        assert props.flag_state(mstore, first.run, item)[0] == "needs_recheck"
        result = curate.curate(mstore, "rot", proposals=[down(mstore, a, n)])
        assert [r["outcome"] for r in result.rechecks] == ["proposed"]
    # Two forced passes, then a person decides it and no pass is forced again.
    assert props.flag_state(mstore, first.run, item)[0] == "recheck_escalated"
    assert labelled(mstore, item["id"]) and curate.plan(mstore, "rot")["rechecks"] == []


# ------------------------------------------------ cut 3: receipts that reopen items


def test_r19_a_stale_apply_leaves_the_item_decided(mstore, at_terminal):
    a = mstore.capture(basic_input(id="ordinary-rule")).id
    run = curate.curate(mstore, "rot", proposals=[down(mstore, a)]).run
    [iid] = [i["id"] for i in load_run(mstore, run)["items"]]
    out = review.decide(mstore, run, accept=[iid], confirm_as_person=True)
    change_validity(mstore, a)
    result = review.apply(mstore, run, out["review_sha256"])
    assert [e["id"] for e in result.stale + result.refused] == [iid]
    assert props.decided(mstore, run) == {iid: "accepted"}


def test_r19_a_receipt_naming_refused_ids_reopens_nothing(mstore, at_terminal):
    a = mstore.capture(basic_input(id="ordinary-rule")).id
    run = curate.curate(mstore, "rot", proposals=[down(mstore, a)]).run
    [iid] = [i["id"] for i in load_run(mstore, run)["items"]]
    out = review.decide(mstore, run, accept=[iid], confirm_as_person=True)
    forge(mstore, "apply", {"run": run, "review_seq": out["seq"], "review_sha256": "0" * 64, "applied": [],
                            "stale": [], "refused": [{"id": iid}]}, commit_message="notes: by hand")
    assert props.decided(mstore, run) == {iid: "accepted"}


# ------------------------------------------------ fix 3: apply reads receipts once, checked


def test_r19_a_too_deep_receipt_does_not_break_apply(mstore, at_terminal):
    a = mstore.capture(basic_input(id="ordinary-rule")).id
    run = curate.curate(mstore, "rot", proposals=[down(mstore, a)]).run
    [iid] = [i["id"] for i in load_run(mstore, run)["items"]]
    out = review.decide(mstore, run, accept=[iid], confirm_as_person=True)
    (mstore.root / "receipts" / "999999-20261207T120000Z-apply.json").write_text("[" * 200000, encoding="utf-8")
    assert review.apply(mstore, run, out["review_sha256"]).applied == [iid]


@pytest.mark.parametrize("value", [5, "not a digest", None], ids=repr)
def test_r19_an_apply_receipt_with_a_malformed_digest_refuses_the_run(mstore, value):
    a = mstore.capture(basic_input(id="ordinary-rule")).id
    run = curate.curate(mstore, "rot", proposals=[down(mstore, a)]).run
    forge(mstore, "apply", {"run": run, "review_seq": 1, "review_sha256": value, "applied": [], "stale": [],
                            "refused": []}, commit_message="notes: by hand")
    refused(mstore, run)


def test_r19_an_applied_review_is_known_from_the_loader(mstore, at_terminal):
    a = mstore.capture(basic_input(id="ordinary-rule")).id
    run = curate.curate(mstore, "rot", proposals=[down(mstore, a)]).run
    [iid] = [i["id"] for i in load_run(mstore, run)["items"]]
    out = review.decide(mstore, run, accept=[iid], confirm_as_person=True)
    review.apply(mstore, run, out["review_sha256"])
    assert out["review_sha256"] in load_run(mstore, run)["applied"]
    with pytest.raises(StoreError, match="already applied"):
        review.apply(mstore, run, out["review_sha256"])


# ------------------------------------------------ fix 4: retracted_claim through no link


def _retracted_file(store, folder):
    """A retracted record's file in `folder`, its id gone from records/."""
    rid = store.capture(basic_input(id="retired-rule", claim="Deploy only on Tuesdays.")).id
    _, path = store._record_path(rid)
    record, body = split_record_file(read_text(path))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / path.name).write_text(render_record_file(dict(record, status="retracted"), body), encoding="utf-8",
                                    newline="\n")
    path.unlink()
    return rid


def test_r19_retracted_claim_reads_history(mstore):
    rid = _retracted_file(mstore, mstore.root / "history")
    assert mstore.retracted_claim("Deploy only on Tuesdays.") == rid


def test_r19_retracted_claim_never_follows_a_linked_history(mstore, tmp_path):
    outside = tmp_path / "elsewhere"
    _retracted_file(mstore, outside)
    history = mstore.root / "history"
    for p in history.iterdir():
        p.unlink()
    history.rmdir()
    if not _dir_link(history, outside):
        pytest.skip("no directory links here")
    assert mstore.retracted_claim("Deploy only on Tuesdays.") is None


# ------------------------------------------------ fix 5: ids as wide as the cap needs


def _renumber(store, run, new):
    old = [i["id"] for i in load_run(store, run)["items"]]
    _rewrite_run(store, run, lambda data: [i.__setitem__("id", n) for i, n in zip(data["items"], new)])
    return old


def test_r19_ids_past_999_load_decide_and_apply(mstore, at_terminal):
    a = mstore.capture(basic_input(id="ordinary-rule")).id
    b = mstore.capture(basic_input(id="other-rule", subject="x/other")).id
    run = curate.curate(mstore, "rot", proposals=[down(mstore, a, 0), down(mstore, b, 1)]).run
    _renumber(mstore, run, ["rot-999", "rot-1000"])
    assert [i["id"] for i in load_run(mstore, run)["items"]] == ["rot-999", "rot-1000"]
    out = review.decide(mstore, run, accept=["rot-1000"], confirm_as_person=True)
    assert review.apply(mstore, run, out["review_sha256"]).applied == ["rot-1000"]
    assert props.FLAG_REF_RE.match("%s#rot-1000" % run)
    assert props.REVIEW_REF_RE.match("review:%s/1#rot-1000" % run)


@pytest.mark.parametrize("bad", ["rot-0999", "rot-99", "rot-01000"])
def test_r19_a_non_canonical_item_id_refuses_the_run(mstore, bad):
    a = mstore.capture(basic_input(id="ordinary-rule")).id
    run = curate.curate(mstore, "rot", proposals=[down(mstore, a)]).run
    _renumber(mstore, run, [bad])
    refused(mstore, run)
