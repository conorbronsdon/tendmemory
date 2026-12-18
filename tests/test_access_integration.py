"""Reader inheritance across review, restore and normal reads."""
import json

import pytest

from conftest import basic_input, hand_write, selected_input, write_files
from test_apply import APPROVED, at_terminal, item_ids, mstore, sup
from tendmemory import curate, hotset, review
from tendmemory.recall import recall_many
from tendmemory.store import Store


@pytest.fixture
def graph(standard):
    standard.config_change("modules.access-inheritance", "on")
    return standard


def add(store, rid, readers=None, parents=(), **fields):
    return store.capture(basic_input(id=rid, subject="project/" + rid, claim="Release note on " + rid,
                                     readers=readers, derived_from=list(parents), **fields)).id


def test_deep_lineage_read(graph):
    root = add(graph, "initial", ["ops"])
    base = graph.load(root)[1]
    latest = root
    for i in range(400):
        name = f"memo-{i:04d}"
        hand_write(graph, "records", dict(base, id=name, subject="project/" + name, derived_from=[latest]))
        latest = name
    assert graph.get(latest).record["access"] == {"readers": ["ops"]}


def test_revocation_refreshes_reads_and_hot_index(graph):
    root = add(graph, "initial", ["ops", "support"])
    child = add(graph, "child", parents=[root])
    leaf = add(graph, "launch", ["ops"], [child], hot=True)
    assert leaf in hotset.load(graph).text
    assert recall_many(graph, [leaf])[0].entries
    _, record, body = graph.load(root)
    record["access"]["readers"] = ["ops"]
    hand_write(graph, "records", record, body, commit=True)
    assert graph.get(leaf).record is None
    assert leaf not in hotset.load(graph).text
    assert not recall_many(graph, [leaf])[0].entries
    assert leaf not in json.dumps(curate.plan(graph, "rot"))
    assert graph.get(root).record


@pytest.mark.parametrize("level", ["private", "project"])
def test_restore_rechecks_destination_scope(graph, tmp_path, clock, at_terminal, level):
    parent = add(graph, "initial", ["ops"])
    child = add(graph, "launch", parents=[parent], hot=True)
    other = add(graph, "details", ["support"])
    hidden = add(graph, "hidden", parents=[parent, other])
    dst, _ = Store.init(tmp_path / "imported", clock=clock, scope_level=level)
    dst.config_change("modules.access-inheritance", "on")
    outcome = dst.restore(graph.export(), confirm_as_person=True)
    assert not outcome.read[hidden]["served"]
    assert outcome.read[parent]["served"]
    assert dst.load(hidden)[1]["access"] == {"readers": []}
    served = level == "private"
    assert outcome.read[child]["served"] is served
    assert (child in hotset.load(dst).text) is served
    assert bool(dst.get(child).record) is served
    assert bool(dst.lint().errors) is not served


def test_review_supersede_inherits_parent_and_audience(mstore, src, at_terminal):
    mstore.config_change("modules.access-inheritance", "on")
    parent = add(mstore, "initial", ["ops", "support"])
    target = mstore.capture(selected_input(derived_from=[parent], readers=["ops"])).id
    write_files(src, {"ops/approvals.md": APPROVED})
    run = curate.curate(mstore, "rot", proposals=[sup(mstore, target)]).run
    [sid] = item_ids(mstore, run, "supersede")
    decision = review.decide(mstore, run, accept=[sid], confirm_as_person=True)
    assert review.apply(mstore, run, decision["review_sha256"]).applied == [sid]
    successor = mstore.get(target).record
    assert successor["id"] != target
    assert successor["derived_from"] == [parent]
    assert successor["access"] == {"readers": ["ops"]}


@pytest.mark.parametrize("bundled", [True, False], ids=["restore", "live"])
def test_authority_visits_each_ancestor_once_and_rejects_cycles(bundled):
    from tendmemory import authority, restore

    def node(name, *parents):
        return {"id": name, "sources": [{"ref": "session:planning"}], "derived_from": list(parents)}

    # Two parents per generation with shared grandparents. Thousands of
    # levels must not consume the interpreter stack or expand every path.
    rows = {"initial": node("initial")}
    previous = ["initial"]
    for depth in range(1200):
        current = [f"left-{depth}", f"right-{depth}"]
        for name in current:
            rows[name] = node(name, *previous)
        previous = current
    summary = node("summary", *previous)
    check = restore.bundle_class if bundled else authority.recompute
    seen = set()

    def lookup(rid):
        assert rid not in seen
        seen.add(rid)
        return rows[rid]

    assert check(summary, lookup, False) == "agent_report"
    assert seen == rows.keys()
    rows["initial"]["derived_from"] = [previous[1]]
    assert check(summary, rows.get, False) == "untrusted"


def test_cycle_withholds_branch_but_keeps_unrelated_reads(graph):
    parent = add(graph, "initial", ["ops"])
    child = add(graph, "child", parents=[parent])
    leaf = add(graph, "launch", parents=[child], hot=True)
    other = add(graph, "unaffected", ["ops"], hot=True)
    _, row, body = graph.load(parent)
    hand_write(graph, "records", dict(row, derived_from=[child]), body)
    assert graph.get(leaf).record is None
    assert [rid for rid, _ in graph.iter_eligible()] == [other]
    lines = hotset.load(graph).text
    assert leaf not in lines and other in lines
    assert any("cycle" in error for error in graph.lint().errors)


@pytest.mark.parametrize("readers", ["ops", {"ops": True}, 1, ["ops", None], [""], [["ops"]], ["ops", "ops"]])
def test_capture_rejects_malformed_audience_without_converting_it(standard, readers):
    from tendmemory.store import CaptureRejected

    # The capture type contract holds even when inheritance is disabled.
    with pytest.raises(CaptureRejected, match="readers") as exc:
        standard.capture(basic_input(readers=readers))
    assert "ops" not in str(exc.value)
    assert not list(standard.iter_record_files())


def test_stored_parent_authority_cannot_supply_missing_evidence():
    from tendmemory import authority

    parent = {"id": "initial", "sources": [], "authority": "principal_statement"}
    child = {"id": "summary", "sources": [{"ref": "session:planning"}], "derived_from": ["initial"]}
    assert authority.recompute(child, lambda _: parent, True) == "untrusted"
