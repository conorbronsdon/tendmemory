"""Round seven review fixes: every curate and review read refuses a store
mid-restore."""

import pytest

from tendmemory import curate, review
from tendmemory import restore as restore_mod
from tendmemory.store import StoreError

from test_slice_c_fixes3 import (at_terminal, change_claim, change_validity, contradiction, down,  # noqa: F401
                                 labelled, mstore, two_rules)


def mark_restore(store):
    restore_mod.marker_path(store.root).write_text("{}", encoding="utf-8")


def test_2_every_curate_and_review_read_refuses_a_store_mid_restore(mstore, at_terminal):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    changes = curate.curate(mstore, "rot", proposals=[down(mstore, b)]).run
    out = review.decide(mstore, changes, accept=["rot-001"], confirm_as_person=True)
    mark_restore(mstore)
    calls = [
        lambda: curate.plan(mstore, "rot"),
        lambda: curate.plan(mstore, "lint"),
        lambda: curate.plan(mstore, "contradiction"),
        lambda: curate.curate(mstore, "rot", proposals=[]),
        lambda: review.show(mstore, run),
        lambda: review.decide(mstore, run, acknowledge=[flag["id"]], confirm_as_person=True),
        lambda: review.apply(mstore, changes, out["review_sha256"]),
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
