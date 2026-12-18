"""Dependency changes are reviewed replacements, separate from source repairs."""
import pytest

from conftest import ACME_ROW, basic_input
from test_apply import at_terminal, mstore
from tendmemory import curate, review, review_html
from tendmemory.proposals import record_digest


def propose(store, rid, edges, action="amend"):
    proposal = {"action": action, "target": rid, "base_sha256": record_digest(store, rid),
                "depends_on": edges,
                "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}
    return curate.curate(store, "rot", proposals=[proposal]).run


def test_review_replace_then_clear(mstore, at_terminal):
    mstore.config_change("modules.ui", "on")
    mstore.config_change("modules.dependencies", "on")
    rid = mstore.capture(basic_input()).id
    before = mstore.load(rid)[1]
    edges = [{"subject": "ops/approval"}, {"ref": "ops/approvals.md"}]
    for old, new in [([], edges), (edges, [])]:
        run = propose(mstore, rid, new)
        [item] = review.show(mstore, run, "json")["items"]
        assert item["depends_on"] == new
        for shown in [review.show(mstore, run), review_html.render(mstore, run)]:
            assert "Replace dependencies" in shown and "ops/approval" in shown
        out = review.decide(mstore, run, accept=[item["id"]], confirm_as_person=True)
        assert mstore.load(rid)[1].get("depends_on", []) == old
        assert review.apply(mstore, run, out["review_sha256"]).applied == [item["id"]]
        assert mstore.load(rid)[1] == (dict(before, depends_on=new) if new else before)


@pytest.mark.parametrize("edges", [[{"subject": "Bad Key"}], [{"record": "a", "ref": "b"}],
                                   [{"ref": "a"}, {"ref": "a"}], [{"ref": "../x"}], [{"ref": "x\ny"}],
                                   [{"ref": "person@example.org"}], [{"subject": basic_input().subject}],
                                   [{"ref": str(i)} for i in range(33)], [None]])
def test_bad_edges(mstore, edges):
    mstore.config_change("modules.dependencies", "on")
    rid = mstore.capture(basic_input()).id
    run = propose(mstore, rid, edges)
    assert review.show(mstore, run, "json")["rejected"]


def test_module_action_and_self_guards(mstore):
    rid = mstore.capture(basic_input()).id
    edges = [{"subject": "ops/approval"}]
    assert "dependencies" in review.show(mstore, propose(mstore, rid, edges))
    mstore.config_change("modules.dependencies", "on")
    for action, bad in [("amend", [{"record": rid}]), ("confirm", edges)]:
        assert review.show(mstore, propose(mstore, rid, bad, action), "json")["rejected"]


def test_disabled_after_review_stops_apply(mstore, at_terminal):
    mstore.config_change("modules.dependencies", "on")
    rid = mstore.capture(basic_input()).id
    run = propose(mstore, rid, [{"subject": "ops/approval"}])
    [item] = review.show(mstore, run, "json")["items"]
    out = review.decide(mstore, run, accept=[item["id"]], confirm_as_person=True)
    mstore.config_change("modules.dependencies", "off")
    assert not review.apply(mstore, run, out["review_sha256"]).applied
    assert "depends_on" not in mstore.load(rid)[1]
