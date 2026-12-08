"""Round seven review fixes: a gone report is bound to the plan the curator
read, and every curate and review read refuses a store mid-restore."""

import pytest

from tendmemory import curate, review
from tendmemory import restore as restore_mod
from tendmemory.store import StoreError

from test_slice_c_fixes3 import (at_terminal, change_claim, change_validity, contradiction, gone_run,  # noqa: F401
                                 labelled, mstore, two_rules)


def test_1_an_edit_after_the_plan_refuses_the_gone_report(mstore, at_terminal):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    ref = "%s#%s" % (run, flag["id"])
    plan = curate.plan(mstore, "contradiction")
    planned = {e["id"]: e["material"] for e in plan["selection"]}
    assert {a, b} <= set(planned) and plan["plan_id"]
    with pytest.raises(StoreError, match="carries the plan id"):
        curate.curate(mstore, "contradiction", proposals=[], gone=[ref])       # no plan id
    change_claim(mstore, b, "Never squash commits, not even on main.")    # after --plan
    with pytest.raises(StoreError, match="changed since the plan"):
        curate.curate(mstore, "contradiction", proposals=[], gone=[ref], plan_id=plan["plan_id"])
    assert labelled(mstore, flag["id"])
    # A fresh plan reads the edit; its report binds what that plan showed.
    plan = curate.plan(mstore, "contradiction")
    result = curate.curate(mstore, "contradiction", proposals=[], gone=[ref], plan_id=plan["plan_id"])
    [g] = [i for i in result.items if i["action"] == "conflict_gone"]
    shown = {e["id"]: e["material"] for e in plan["selection"]}
    assert {x["id"]: x["material"] for x in g["bound"]} == {a: shown[a], b: shown[b]}


def mark_restore(store):
    restore_mod.marker_path(store.root).write_text("{}", encoding="utf-8")


def test_2_every_curate_and_review_read_refuses_a_store_mid_restore(mstore, at_terminal):
    run, flag, ref, result, g = gone_run(mstore)
    out = review.decide(mstore, result.run, accept=[g["id"]], statements={g["id"]: "They no longer conflict."},
                        confirm_as_person=True)
    mark_restore(mstore)
    calls = [
        lambda: curate.plan(mstore, "rot"),
        lambda: curate.plan(mstore, "lint"),
        lambda: curate.plan(mstore, "contradiction"),
        lambda: curate.curate(mstore, "rot", proposals=[]),
        lambda: curate.measure(mstore),
        lambda: curate.pass_stats(mstore),
        lambda: review.show(mstore, run),
        lambda: review.decide(mstore, run, acknowledge=[flag["id"]], confirm_as_person=True),
        lambda: review.apply(mstore, result.run, out["review_sha256"]),
        lambda: curate.retract(mstore, flag["target"], "withdrawn", reason="gone"),
    ]
    for call in calls:
        with pytest.raises(StoreError, match="restore did not finish"):
            call()
    restore_mod.marker_path(mstore.root).unlink()
    assert curate.plan(mstore, "rot")["selection"]


@pytest.mark.parametrize("curator", ["rot", "lint", "contradiction"])
def test_2_a_restore_during_the_plan_refuses_it(mstore, at_terminal, monkeypatch, curator):
    two_rules(mstore)
    real, moved = curate.priority, []

    def overlap(*a, **k):
        if not moved:
            restore_mod.bump_epoch(mstore.root)
            moved.append(1)
        return real(*a, **k)

    monkeypatch.setattr(curate, "priority", overlap)
    with pytest.raises(StoreError, match="a restore ran during this read"):
        curate.plan(mstore, curator)
    moved.clear()
    with pytest.raises(StoreError, match="a restore ran during this read"):
        curate.curate(mstore, curator, proposals=None if curator == "lint" else [])


def test_2_a_restore_during_apply_refuses_it_before_any_write(mstore, at_terminal, monkeypatch):
    a, b = two_rules(mstore)
    run = curate.retract(mstore, a, "withdrawn").run
    out = review.decide(mstore, run, accept=["retract-001"], statements={"retract-001": "I withdraw this rule."},
                        confirm_as_person=True)
    before = (mstore.root / "records" / (a + ".md")).read_bytes()
    real = review.gt.check

    def overlap(*args, **kw):
        restore_mod.bump_epoch(mstore.root)
        return real(*args, **kw)

    monkeypatch.setattr(review.gt, "check", overlap)
    with pytest.raises(StoreError, match="a restore ran during this read"):
        review.apply(mstore, run, out["review_sha256"])
    assert (mstore.root / "records" / (a + ".md")).read_bytes() == before
