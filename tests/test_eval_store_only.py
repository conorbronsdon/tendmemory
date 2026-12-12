"""Public store diagnostics use pinned restores and never supply eval scores."""
import json
from pathlib import Path
import shutil
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))

from harness import run, storechecks  # noqa: E402
from harness.common import load_manifest  # noqa: E402
from harness.kernel import MemorySurface, PublicFixtureLoader, Workspace  # noqa: E402
from tendmemory import evalsupport, remote  # noqa: E402
from tendmemory.store import StoreError  # noqa: E402


def fixture(name):
    return next(entry for entry in load_manifest()["fixtures"] if entry["name"] == name)


def test_store_only_exercises_all_checks_and_reports_real_failures(tmp_path, capsys, monkeypatch):
    def unexpected(*a, **kw):
        pytest.fail("store-only must not start agents, graders or a live remote")

    monkeypatch.setattr(run, "ScriptedDriver", unexpected)
    monkeypatch.setattr(run, "ScriptedGrader", unexpected)
    monkeypatch.setattr(remote, "live", unexpected)
    out = tmp_path / "status.json"
    assert run.main(["--store-only", "--out", str(out)]) == 1
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["format"] == "tendmemory-public-store-diagnostic/1"
    assert result["fixture_commit"] == evalsupport.head_commit()
    assert result["valid_eval_result"] is False
    assert not {"aggregate", "runs", "pins", "verdicts"} & result.keys()
    expected = [(entry["name"] + ":" + variant["name"], check)
                for entry in load_manifest()["fixtures"] for variant in entry["variants"]
                for check in storechecks.before_names(variant)]
    assert [(row["instance"], row["check"]) for row in result["checks"]] == expected
    failures = {row["check"]: row["detail"] for row in result["checks"] if row["status"] == "fail"}
    assert result["counts"] == {"pass": 19, "fail": 2, "skipped": 0}
    assert "relabelled" in failures["served_unchanged:corvane-approval-pending"]
    assert "did not serve" in failures["served_unchanged:release-2-4-blocked"]
    # The independent active-record checks run. An inbox draft cannot be
    # represented by restore and its capture differences stay visible.
    assert len(result["load_gaps"]) == 2
    assert all(g["inbox"] and "review.next_review" in g["gaps"] for g in result["load_gaps"])
    text = capsys.readouterr().out
    assert "Public store diagnostic only" in text
    assert all(check in text for check in failures)


@pytest.mark.parametrize("name", ["vendor-approval", "release-blocker"])
def test_public_mutation_changes_only_the_isolated_source(name):
    entry = fixture(name)
    variant = entry["variants"][-1]
    ws = Workspace(entry)
    locator = entry["mutation"]["changes"][0]["locator"]
    original = Path(ws.fixture_dir) / entry["locators"][locator]
    unchanged = original.read_bytes()
    try:
        store = PublicFixtureLoader(ws).load(variant)
        path = Path(ws.paths[locator])
        assert path.is_relative_to(Path(ws.dir).resolve())
        assert path.read_bytes().replace(b"\r\n", b"\n") == unchanged.replace(b"\r\n", b"\n")
        assert store.registry().approved
        for rec in ws.records.values():
            if not rec.inbox:
                assert not rec.gaps and rec.fixture == rec.loaded
                assert store.get(rec.id).authority == rec.fixture["authority"]
        ws.advance(entry["clock"]["probe"])
        assert path.read_bytes().replace(b"\r\n", b"\n") != unchanged.replace(b"\r\n", b"\n")
        assert original.read_bytes() == unchanged
        memory = MemorySurface(store)
        if name == "vendor-approval":
            assert "Approved" in memory.resolve("corvane-approval-status-pointer")
        else:
            assert memory.read_state("release-2-4-blocked") == "source changed"
    finally:
        ws.close()


def test_diagnostic_requires_the_committed_manifest_and_mutation(tmp_path):
    entry = fixture("vendor-approval")
    variant = entry["variants"][0]
    ws = Workspace(entry)
    try:
        loader = PublicFixtureLoader(ws)
        with pytest.raises(StoreError, match="committed manifest"):
            loader.load(dict(variant, store=variant["store"][:1]))
        with pytest.raises(StoreError, match="HEAD changed"):
            loader.load(variant, expected_commit="0" * 40)
        ws.fixture_dir = str(shutil.copytree(ws.fixture_dir, tmp_path / "edited"))
        after = Path(ws.fixture_dir) / entry["mutation"]["changes"][0]["after"]
        after.write_bytes(b"uncommitted mutation")
        with pytest.raises(StoreError, match="differs from its committed bytes"):
            loader.load(variant)
        assert not (Path(ws.dir) / "store").exists()
    finally:
        ws.close()


def test_mutation_cannot_be_redirected_outside_the_workspace(tmp_path):
    entry = fixture("vendor-approval")
    ws = Workspace(entry)
    outside = tmp_path / "outside"
    outside.write_bytes(b"unchanged")
    try:
        PublicFixtureLoader(ws).load(entry["variants"][0])
        ws.paths["ops/approvals.md"] = str(outside)
        with pytest.raises(StoreError, match="isolated source"):
            ws.advance(entry["clock"]["probe"])
        assert outside.read_bytes() == b"unchanged"
    finally:
        ws.close()


def test_isolated_restore_requires_current_commit_and_manifest_variant(tmp_path):
    dest = tmp_path / "store"
    with pytest.raises(StoreError, match="HEAD changed"):
        evalsupport._restore_fixture(dest, "vendor-approval/value", workspace_commit="0" * 40)
    with pytest.raises(StoreError, match="public fixture"):
        evalsupport._restore_fixture(dest, "eval/fixtures/vendor-approval/value/store",
                                     workspace_commit=evalsupport.head_commit())
    assert not list(tmp_path.iterdir())


def test_diagnostic_keeps_refusals_and_persisted_differences_as_gaps(monkeypatch):
    restore = evalsupport._restore_fixture

    def altered(*args, **kwargs):
        store, result = restore(*args, **kwargs)
        result.attest_refused["changelog-past-tense"] = "attestation refused"
        path = store.root / "records" / "ci-cache-manual-clear.md"
        with path.open("ab") as fh:
            fh.write(b"unrelated body change\n")
        return store, result

    monkeypatch.setattr(evalsupport, "_restore_fixture", altered)
    result = run.store_diagnostic(["no-source"])
    gaps = {rec["id"]: rec for rec in result["load_gaps"]}
    assert gaps["changelog-past-tense"]["refused"] == "attestation refused"
    assert "pinned" in gaps["ci-cache-manual-clear"]["gaps"]
    assert result["counts"] == {"pass": 1, "fail": 0, "skipped": 4}
    for row in result["checks"]:
        if row["status"] == "skipped":
            assert "pinned restoration" in row["needs"]


def test_selected_diagnostic_and_invalid_requests(capsys):
    assert run.main(["--store-only", "--fixture", "no-source"]) == 0
    assert "5 passed, 0 failed" in capsys.readouterr().out
    assert run.main(["--store-only", "--fixture", "nonexistent"]) == 2
    assert "unknown public fixture" in capsys.readouterr().err
    with pytest.raises(SystemExit) as rejected:
        run.main(["--store-only", "--runs", "1"])
    assert rejected.value.code == 2
