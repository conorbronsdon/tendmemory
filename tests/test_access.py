"""Access inheritance on files, including empty intersections (MODULES §10)."""
import pytest

from conftest import basic_input, hand_write
from tendmemory import access
from tendmemory.recall import recall
from tendmemory.store import CaptureRejected, Report

SCOPE = {"level": "private", "name": "owner"}


def node(rid, *parents, readers=None, **fields):
    record = {"id": rid, **fields}
    if readers is not None:
        record["access"] = {"readers": readers}
    if parents:
        record["derived_from"] = list(parents)
    return record


@pytest.fixture
def graph(standard):
    standard.config_change("modules.access-inheritance", "on")
    return standard


def capture(store, rid, readers=None, *parents, **kw):
    return store.capture(basic_input(id=rid, subject="project/" + rid, claim="Memo about " + rid,
                                     readers=readers, derived_from=list(parents), **kw))


def test_disabled_leaves_existing_declarations_alone(standard):
    no_read = lambda _: pytest.fail("read an ancestor when disabled")
    assert access.read_problem(standard, node("summary", "absent", readers=[]), lookup=no_read) is None
    assert access.inherit(standard, node("summary", "absent")) == node("summary", "absent")
    capture(standard, "base", [])
    assert standard.get("base").record
    with pytest.raises(CaptureRejected, match="access-inheritance"):
        capture(standard, "summary", None, "base")
    standard.config_change("modules.access-inheritance", "on")
    assert standard.get("base").record is None


def test_missing_is_store_wide_only_at_direct_sources():
    assert access.effective(node("base"), None, SCOPE) is None
    assert access.effective(node("base", readers=[]), None, SCOPE) == frozenset()
    with pytest.raises(access.AccessError, match="explicit"):
        access.effective(node("summary", "base"), node, SCOPE)
    assert access.effective(node("summary", "base", readers=["Team"]), node, SCOPE) == {"Team"}


@pytest.mark.parametrize("bad", [None, {}, [], {"readers": "Team"}, {"readers": ["Team", "Team"]},
                                 {"readers": [""]}, {"readers": [None]}, {"readers": [], "extra": 1}])
def test_invalid_access_never_falls_back_to_store(bad):
    with pytest.raises(access.AccessError, match="invalid"):
        access.effective(node("base", access=bad), None, SCOPE)


@pytest.mark.parametrize("parents", [None, ["base", "base"], [1], ["../base"], ["con"], "base"])
def test_reject_bad_edges_before_lookup(parents):
    with pytest.raises(access.AccessError, match="derived_from"):
        access.effective(node("summary", derived_from=parents), None, SCOPE)


def test_cycles_unknown_ancestors_and_incorrect_file_ids():
    graph = {"one": node("one", "two"), "two": node("two", "one")}
    for parent in ("one", "summary"):
        with pytest.raises(access.AccessError, match="cycle"):
            access.effective(node("summary", parent), graph.get, SCOPE)
    for lookup in (graph.get, graph.__getitem__, lambda _: node("wrong")):
        with pytest.raises(access.AccessError, match="parent"):
            access.effective(node("summary", "absent"), lookup, SCOPE)


def test_long_valid_graph_reuses_ancestors_in_the_same_snapshot():
    seen = []

    def lookup(rid):
        seen.append(rid)
        depth = int(rid[1:])
        parents = [f"n{depth - 1:04d}"] if depth else []
        return node(rid, *parents, readers=["team"])

    memo = {}
    for rid in ("first", "second"):
        assert access.effective(node(rid, "n1200", readers=["team"]), lookup, SCOPE, memo=memo) == {"team"}
    assert len(seen) == 1201


def test_parent_scope_must_cover_both_store_and_child():
    project = {"level": "project", "name": "team"}
    child = node("summary", "base", readers=["team"])
    parent = lambda rid: node(rid, scope=project)
    assert access.effective(child, parent, SCOPE) == {"team"}
    for scope, own in ((SCOPE, dict(project, name="another")), (SCOPE, {"level": "unknown", "name": "a"}),
                       ({"level": "shared", "name": "everyone"}, SCOPE)):
        with pytest.raises(access.AccessError, match="scope"):
            access.effective(dict(child, scope=own), parent, scope)


def test_sensitive_parent_opaque_without_opening_a_sidecar():
    stub = node("base", sensitive=True)
    with pytest.raises(access.AccessError, match="stub"):
        access.effective(stub, None, SCOPE)
    with pytest.raises(access.AccessError, match="sensitive descendant"):
        access.effective(node("ordinary", "base", readers=[]), lambda _: stub, SCOPE)
    assert access.effective(dict(stub, access={"readers": []}), None, SCOPE) == frozenset()


def test_capture_computes_intersection_allows_narrowing_and_rejects_widening(graph):
    capture(graph, "first", ["zeta", "alpha", "other"])
    capture(graph, "second", ["alpha", "zeta", "team"])
    capture(graph, "third")
    parents = ("first", "second", "third")
    capture(graph, "joint", None, *parents)
    assert graph.get("joint").record["access"]["readers"] == ["alpha", "zeta"]
    capture(graph, "subset", ["alpha"], "joint")
    assert graph.get("subset").record["access"]["readers"] == ["alpha"]
    with pytest.raises(CaptureRejected, match="widen"):
        capture(graph, "wider", ["Alpha"], "subset")
    with pytest.raises(CaptureRejected, match="Specify readers"):
        capture(graph, "unknown", None, "third")
    capture(graph, "named", ["team"], "third")
    assert graph.get("named").record["access"]["readers"] == ["team"]
    assert not graph.lint().errors


def test_disjoint_parents_are_stored_without_default_readers(graph):
    capture(graph, "first", ["alpha"])
    capture(graph, "second", ["beta"])
    result = capture(graph, "joint", None, "first", "second")
    assert any("no shared readers" in message for message in result.warnings)
    assert graph._parent("joint")["access"] == {"readers": []}
    assert graph.get("joint").record is None
    assert any(access.EMPTY in reason for reason in graph.get("joint").reasons)
    found = recall(graph, "joint")
    assert not found.entries and found.omitted == 0
    assert not graph.lint().errors
    with pytest.raises(CaptureRejected, match="hot"):
        capture(graph, "pinned", None, "first", "second", hot=True)


def test_revocation_withholds_overbroad_branch_and_lint_redacts_names(graph):
    capture(graph, "first", ["hidden-role", "other"])
    capture(graph, "joint", None, "first")
    capture(graph, "summary", ["other"], "joint")
    assert graph.get("summary").record
    parent = graph._parent("first")
    parent["access"]["readers"] = ["other"]
    hand_write(graph, "records", parent)
    assert graph.get("summary").record is None
    assert graph.get("joint").record is None
    assert graph.get("first").record
    report = Report()
    access.lint(graph, report)
    assert len(report.errors) == 2
    assert all("widen" in message and "hidden-role" not in message for message in report.errors)
    assert any("repository-wide" in message for message in report.info)


@pytest.mark.parametrize("readers", [None, [], ["owner"]])
def test_sensitive_direct_reads_use_encrypted_declaration(graph, readers):
    result = graph.capture(basic_input(sensitive=True, readers=readers))
    assert (graph.get(result.id).record is None) is (readers == [])
    report = Report()
    access.lint(graph, report)
    assert not report.errors and not report.warnings
