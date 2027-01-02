"""Assumption warnings and read-only forecasts (DESIGN tests 26 and 30)."""
import json

import pytest

from conftest import REGISTER, REPO, basic_input, commit_files, git, hand_write, selected_input, write_files
from test_retract import at_terminal, retract_and_apply  # noqa: F401 - fixture
from tendmemory import checking, checks, curate, dependencies, reader, restore, sdk, sidecar
from tendmemory.cli import EXIT_REFUSED, main
from tendmemory.recall import recall, render_result
from tendmemory.store import Report, SourceInput, StoreError


@pytest.fixture
def graph(sstore):
    sstore.config_change("modules.dependencies", "on")
    return sstore


def write(store, rid, *assumptions, **updates):
    """A stored record fixture. No capture path for unreviewed edges."""
    record = {
        "id": rid, "subject": "project/" + rid, "claim": "Memo for " + rid, "mode": "value",
        "status": "active", "sources": [{"ref": "session:" + rid + "/turn-1"}],
        "review": {"next_review": "2027-06-01"}, "recorded_at": "2026-12-07T12:00:00Z",
        "depends_on": list(assumptions),
    }
    record.update(updates)
    return hand_write(store, "records" if record["status"] == "active" else "history", record)


def retired(store, rid="base-old", **updates):
    return write(store, rid, status="superseded", valid_to="2026-12-07",
                 superseded_by="base-new", **updates)


def test_disabled_by_default_leaves_reads_and_lint_alone(sstore, monkeypatch):
    retired(sstore)
    write(sstore, "memo-one", {"record": "base-old"}, {"record": "absent"})
    monkeypatch.setattr(dependencies, "_scan", lambda *a, **kw: pytest.fail("read disabled graph"))
    assert not dependencies.changed_ids(sstore)
    assert dependencies.LABEL not in render_result(recall(sstore, "memo"))
    report = Report()
    dependencies.lint(sstore, report)
    assert not report.warnings
    with pytest.raises(StoreError, match="modules.dependencies on"):
        dependencies.whatif(sstore, "memo-one")


def test_30_real_retraction_only_flags_the_dependent(graph, src, clock, at_terminal):
    parent = graph.capture(basic_input(id="vendor-approval", subject="vendor/acme/approval",
                                       claim="Acme is approved."))
    child = graph.capture(basic_input(id="release-plan", subject="project/child", claim="Memo for release."))
    # Exercise the documented amendment through the real gate, decision and apply.
    commit_files(src, {"ops/release-policy.md": "Deployment requires vendor approval.\n"})
    example = (REPO / "docs" / "DEPENDENCIES.md").read_text(encoding="utf-8")
    [proposal] = json.loads(example.split("```json")[1].split("```")[0])
    memory = sdk.Memory(graph.root, clock=clock)
    proposal["base_sha256"] = memory.get(child.id).sha256
    batch = memory.curate("rot", proposals=[proposal])
    [item] = batch.items
    assert item["action"] == "amend"
    decision = memory.decide(batch.run, accept=[item["id"]], confirm_as_person=True)
    assert memory.apply(batch.run, confirm=decision["review_sha256"]).applied == [item["id"]]
    other = graph.capture(basic_input(id="memo-another", subject="project/another", claim="Memo for staging."))
    forecast = dependencies.whatif(graph, parent.id)
    assert memory.whatif(parent.id) == forecast
    assert forecast["stale"] == [] and forecast["flagged"] == [child.id]
    assert not dependencies.changed_ids(graph)
    before = recall(graph, "memo").entries
    retract_and_apply(graph, parent.id, "withdrawn")
    assert graph.get(parent.id).record is None
    assert dependencies.changed_ids(graph) == {child.id}
    assert dependencies.whatif(graph, parent.id) == forecast
    after = recall(graph, "memo").entries
    assert [e["id"] for e in after] == [e["id"] for e in before]
    for entry in after:
        assert entry == sdk.lookup(graph, entry["id"]).entry
        if entry["id"] == child.id:
            entry["labels"].remove(dependencies.LABEL)
        else:
            assert entry["id"] == other.id
    assert after == before
    assert graph.get(child.id).record is not None


def test_30_superseded_id_and_names_in_scope(graph):
    retired(graph, subject="vendor/alpha", sources=[{"ref": "ops/quota.md"}])
    write(graph, "base-new", subject="vendor/alpha", sources=[{"ref": "ops/quota.md"}])
    write(graph, "by-name", {"subject": "vendor/alpha"})
    write(graph, "by-ref", {"ref": "ops/quota.md"})
    write(graph, "by-id", {"record": "base-old"})
    write(graph, "by-other", {"record": "base-new"})
    write(graph, "by-later", {"subject": "vendor/alpha"}, recorded_at="2026-12-08T00:00:00Z")
    write(graph, "by-project", {"subject": "vendor/alpha"}, {"ref": "ops/quota.md"},
          scope={"level": "project", "name": "unrelated"})
    assert dependencies.changed_ids(graph) == {"by-id", "by-name", "by-ref"}
    assert dependencies.whatif(graph, "base-old")["flagged"] == ["by-id", "by-name", "by-ref"]
    assert graph.get("base-old").id == "base-new"
    assert dependencies.LABEL not in sdk.lookup(graph, "base-old").entry["labels"]
    assert all(graph.get(rid).record is not None for rid in dependencies.changed_ids(graph))


@pytest.mark.parametrize("queries", [["release", "Acme"], ["Acme", "release"]])
def test_fresh_batch_withholds_newly_disproved_assumptions(graph, src, monkeypatch, queries):
    parent = graph.capture(selected_input())
    write_files(src, {"ops/plan.txt": "release"})
    child = graph.capture(selected_input(subject="project/release", claim="Schedule the release.",
                          sources=[SourceInput(ref="ops/plan.txt", select={"kind": "whole"})]))
    record = graph.get(child.id).record
    record["depends_on"] = [{"record": parent.id}]
    hand_write(graph, "records", record)
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    receipts = []
    monkeypatch.setattr(sdk.recall, "record_load", lambda store, rows: receipts.extend(rows))
    results = sdk.recall.recall_many(graph, queries, fresh=True)
    assert all(r.withheld == 1 and not r.entries for r in results)
    assert not receipts


@pytest.mark.parametrize("edge", [{"record": "base-long"}, {"subject": "vendor/long"}, {"ref": "ops/approvals.md"}])
@pytest.mark.parametrize("parent_first", [True, False])
def test_fresh_recall_checks_an_assumption_too_long_to_show(graph, src, edge, parent_first):
    write_files(src, {"ops/plan.txt": "release"})
    graph.capture(selected_input(id="base-long", subject="vendor/long", claim="Acme " + "x" * 490))
    child = graph.capture(selected_input(subject="project/release", claim="Acme release.",
                          sources=[SourceInput(ref="ops/plan.txt", select={"kind": "whole"})]))
    for rid, hints, edges in (("base-long", {"hot": parent_first}, []), (child.id, {"hot": not parent_first}, [edge])):
        record = dict(graph.get(rid).record, retrieval=hints)
        if edges:
            record["depends_on"] = edges
        hand_write(graph, "records", record)
    before = recall(graph, "acme", fresh=True, token_budget=120)
    assert [e["id"] for e in before.entries] == [child.id] and before.omitted == 1
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    after = recall(graph, "acme", fresh=True, token_budget=120)
    assert not after.entries and after.withheld == 1 and after.omitted == 1


@pytest.mark.parametrize("edge", [{"record": "base-p"}, {"subject": "vendor/p"}, {"ref": "ops/approvals.md"}])
def test_fresh_recall_says_when_an_assumption_was_not_checked(graph, src, monkeypatch, edge):
    write_files(src, {"ops/plan.txt": "release"})
    graph.capture(selected_input(id="base-p", subject="vendor/p", claim="Acme parent."))
    child = graph.capture(selected_input(subject="project/release", claim="Acme release.",
                          sources=[SourceInput(ref="ops/plan.txt", select={"kind": "whole"})])).id
    hand_write(graph, "records", dict(graph.get(child).record, retrieval={"hot": True}, depends_on=[edge]))
    receipts = []
    monkeypatch.setattr(sdk.recall, "record_load", lambda store, rows: receipts.append(dict(rows)))

    def labelled(queries, **options):
        results = sdk.recall.recall_many(graph, queries, **options)
        entries = [e for r in results for e in r.entries if e["id"] == child]
        assert len(entries) == 1 and receipts[-1][child] == sdk.recall.render(entries[0])
        return dependencies.UNCHECKED in entries[0]["labels"]

    assert labelled(["acme"], fresh=True, read_budget=1)        # no read left for it
    assert labelled(["release"], fresh=True)                    # the search did not match it
    assert not labelled(["acme"], fresh=True)                   # read after the dependent one
    assert not labelled(["release", "parent"], fresh=True)      # read for a later query
    assert not labelled(["acme"], read_budget=1)                # an ordinary recall promises nothing
    (src / "ops" / "approvals.md").unlink()
    assert labelled(["acme"], fresh=True)                       # read, but not confirmed


def test_an_assumed_source_is_enough_when_only_another_source_changed(graph, src):
    write_files(src, {"ops/plan.txt": "release", "ops/extra.txt": "one"})
    whole = {"kind": "whole"}
    graph.capture(selected_input(id="base-p", subject="vendor/p", claim="Acme parent.", sources=[
        SourceInput(ref="ops/plan.txt", select=whole), SourceInput(ref="ops/extra.txt", select=whole)]))
    child = graph.capture(selected_input(subject="project/release", claim="Acme release.")).id
    record = graph.get(child).record
    for edge, expected in (({"ref": "ops/plan.txt"}, []), ({"ref": "ops/extra.txt"}, None)):
        hand_write(graph, "records", dict(record, depends_on=[edge]))
        write_files(src, {"ops/extra.txt": "two"})
        shown = [e for e in recall(graph, "acme", fresh=True).entries if e["id"] == child]
        assert (shown[0]["labels"] if shown else None) == expected


def test_fresh_lookup_withholds_a_verified_value_with_a_changed_assumption(graph):
    retired(graph)
    saved = graph.capture(selected_input())
    record = graph.get(saved.id).record
    record["depends_on"] = [{"record": "base-old"}]
    hand_write(graph, "records", record)
    assert sdk.lookup(graph, saved.id).entry["read_state"] == "verified"
    result = sdk.lookup(graph, saved.id, fresh=True)
    assert result.entry is None and result.reasons == [dependencies.LABEL]
    search = recall(graph, subject=record["subject"], fresh=True)
    assert search.withheld == 1 and not search.entries


def test_30_derivations_cascade_but_warnings_stop_at_one_edge(graph):
    write(graph, "root-value")
    write(graph, "child-one", derived_from=["root-value"])
    write(graph, "child-two", {"record": "root-value"}, derived_from=["child-one"])
    write(graph, "memo-direct", {"record": "root-value"}, {"subject": "project/root-value"})
    write(graph, "memo-leaf", {"record": "child-two"})
    write(graph, "memo-unrelated", {"record": "memo-leaf"})
    write(graph, "memo-derived", derived_from=["memo-direct"])
    before = dependencies.whatif(graph, "root-value")
    assert before["stale"] == ["child-one", "child-two"]
    assert before["flagged"] == ["memo-direct", "memo-leaf"]
    assert not before["evidence"] and not dependencies.changed_ids(graph)
    # A cycle in hand-written lineage cannot loop or report the target itself.
    write(graph, "root-value", derived_from=["child-two"])
    assert dependencies.whatif(graph, "root-value") == before
    (graph.root / "records" / "root-value.md").unlink()
    retired(graph, "root-value")
    assert sorted(dependencies.changed_ids(graph)) == before["flagged"]


def test_26_untrusted_edge_only_changes_its_owner_and_graph_is_scanned_once(graph, monkeypatch):
    retired(graph)
    for rid in ("memo-one", "memo-two", "memo-three"):
        write(graph, rid, {"record": "base-old"})
    before = recall(graph, "memo").entries
    write(graph, "memo-forum", {"record": "memo-two"}, {"record": "base-old"},
          sources=[{"ref": "https://forum.example.com/t/1", "authority": "untrusted"}],
          authority="untrusted", stance="reported")
    scans = []
    scan = dependencies._scan

    def counted(*args, **kwargs):
        scans.append(True)
        return scan(*args, **kwargs)

    monkeypatch.setattr(dependencies, "_scan", counted)
    after = recall(graph, "memo").entries
    assert len(scans) == 1
    assert after[:-1] == before
    assert after[-1]["section"] == "untrusted"
    assert all(row["labels"].count(dependencies.LABEL) == 1 for row in after)


def test_only_exact_last_completed_checks_count_and_no_new_source_read(graph, src, monkeypatch, tmp_path):
    parent = graph.capture(selected_input(
        sources=selected_input().sources + [SourceInput(ref="session:private/turn-1")]))
    write(graph, "by-session", {"ref": "session:private/turn-1"})
    write(graph, "by-id", {"record": parent.id})
    write(graph, "by-name", {"subject": selected_input().subject})
    write(graph, "by-ref", {"ref": "ops/approvals.md"})
    write(graph, "by-partial", {"ref": "approvals.md"})
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    assert not dependencies.changed_ids(graph)
    assert checking.check_all(graph).states[parent.id].state == checks.CHANGED
    expected = {"by-id", "by-name", "by-ref"}
    with monkeypatch.context() as m:
        m.setattr(reader.SourceRoot, "read", lambda *a, **kw: pytest.fail("unexpected source read"))
        assert dependencies.changed_ids(graph) == expected
        assert set(dependencies.whatif(graph, parent.id)["flagged"]) == expected | {"by-session"}
        result = recall(graph, "memo", read_budget=0)
        assert {e["id"] for e in result.entries if dependencies.LABEL in e["labels"]} == expected
        assert "Approved" not in render_result(result)
    # The queue alone cannot create a label. The identity must still match.
    cache = checks.ChecksFile(graph.root)
    cache.data["records"][parent.id]["key"]["source_root"] = "another checkout"
    cache.save()
    assert not dependencies.changed_ids(graph)
    checking.check_all(graph)
    assert dependencies.changed_ids(graph) == expected
    saved = tmp_path / "checks-copy.json"
    cache.path.rename(saved)
    cache.path.symlink_to(saved)
    assert not dependencies.changed_ids(graph)
    cache.path.unlink()
    saved.rename(cache.path)
    write_files(src, {"ops/approvals.md": REGISTER})
    checking.check_all(graph)
    assert not dependencies.changed_ids(graph)


def test_lint_names_the_owner_and_edge_position_only(graph):
    write(graph, "good-one")
    write(graph, "owner-one", {"record": "good-one"}, {"subject": "private/missing"},
          {"ref": "session:private/turn-2"}, {"record": "absent-id"})
    report = Report()
    dependencies.lint(graph, report)
    assert not report.errors and len(report.warnings) == 3
    assert set(report.warnings) <= set(graph.lint().warnings)
    for i, kind in enumerate(("subject", "ref", "record"), 1):
        assert f"owner-one.md: depends_on[{i}] ({kind})" in report.warnings[i - 1]
    assert "private" not in str(report.warnings) and "absent-id" not in str(report.warnings)
    assert not dependencies.changed_ids(graph)


def test_forecast_does_not_read_sidecars_or_disclose_text(graph, monkeypatch):
    secret = graph.capture(basic_input(sensitive=True, subject="private/payment", claim="Hidden meeting details."))
    write(graph, "memo-id", {"record": secret.id})
    write(graph, "memo-subject", {"subject": "private/payment"})
    monkeypatch.setattr(sidecar, "open_entry", lambda *a, **kw: pytest.fail("opened a sidecar"))
    result = dependencies.whatif(graph, secret.id)
    assert result["flagged"] == ["memo-id"]
    assert "private/payment" not in str(result) and "Hidden" not in str(result)
    assert not dependencies.changed_ids(graph)


def test_malformed_links_and_conflicting_ids_cannot_create_labels(graph, tmp_path):
    path = retired(graph)
    write(graph, "memo-one", {"record": "base-old"})
    assert dependencies.changed_ids(graph) == {"memo-one"}
    duplicate = graph.root / "records" / path.name
    duplicate.write_bytes(path.read_bytes())
    assert not dependencies.changed_ids(graph)
    duplicate.unlink()
    external = tmp_path / "external.md"
    path.rename(external)
    path.symlink_to(external)
    assert not dependencies.changed_ids(graph)
    path.unlink()
    path.write_text("not a record", encoding="utf-8")
    assert not dependencies.changed_ids(graph)
    for bad in ("base-old", "../external", "missing", "bad-id\n"):
        with pytest.raises(StoreError):
            dependencies.whatif(graph, bad)


def test_whatif_cli_is_read_only_and_json_matches_report(graph, capsys):
    write(graph, "root-value")
    write(graph, "child-one", derived_from=["root-value"])
    write(graph, "memo-one", {"record": "root-value"})
    before = git(graph.root, "status", "--porcelain"), git(graph.root, "rev-parse", "HEAD")
    cmd = ["--store", str(graph.root), "whatif", "root-value"]
    assert main(cmd + ["--json"]) == 0
    assert json.loads(capsys.readouterr().out) == dependencies.whatif(graph, "root-value")
    assert main(cmd) == 0
    text = capsys.readouterr().out
    assert "not evidence" in text and "child-one" in text and "memo-one" in text
    assert "Memo for" not in text
    assert main(cmd[:-1] + ["nonexistent"]) == EXIT_REFUSED
    assert (git(graph.root, "status", "--porcelain"), git(graph.root, "rev-parse", "HEAD")) == before


def test_30_rot_prioritizes_changed_assumptions_within_the_existing_budget(graph):
    graph.config_change("curation.records", "1")
    graph.capture(basic_input(id="first-item", consequence="high"))
    retired(graph)
    write(graph, "last-item", {"record": "base-old"})
    before = checks.ChecksFile(graph.root).queue
    plan = curate.plan(graph, "rot")
    entry, = plan["selection"]
    assert entry["id"] == "last-item" and entry["dependency_changed"] is True
    assert entry["reads"] == [] and not plan["reads"]
    assert plan["not_reached"] == ["first-item"]
    assert checks.ChecksFile(graph.root).queue == before
    assert not curate.plan(graph, "rot", budget_tokens=1)["selection"]
    write(graph, "last-item")
    entry, = curate.plan(graph, "rot")["selection"]
    assert entry["id"] == "first-item" and "dependency_changed" not in entry


def test_restore_interrupts_both_reports(graph, monkeypatch):
    write(graph, "root-value")
    scan = dependencies._scan

    def interrupted(store, **kwargs):
        result = scan(store, **kwargs)
        restore.bump_epoch(store.root)
        return result

    monkeypatch.setattr(dependencies, "_scan", interrupted)
    with pytest.raises(StoreError, match="restore ran"):
        dependencies.whatif(graph, "root-value")
    with pytest.raises(StoreError, match="restore ran"):
        dependencies.changed_ids(graph)
