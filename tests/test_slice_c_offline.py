"""Curators read offline: no curator pass reaches a remote reader."""

from tendmemory import curate
from test_remote_readers import at_terminal, freeze_value, results, rstore  # noqa: F401


def test_a_curator_plan_and_pass_never_fetch(rstore):
    rid = rstore.capture(freeze_value()).id
    spy = rstore.remote.github
    n = len(spy.reads)
    plan = curate.plan(rstore, "rot")
    assert rid in [e["id"] for e in plan["selection"]]
    assert len(spy.reads) == n, spy.reads[n:]
    curate.curate(rstore, "rot", proposals=[])
    assert len(spy.reads) == n, spy.reads[n:]
