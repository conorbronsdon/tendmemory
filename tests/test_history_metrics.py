"""Diagnostics isolate the effect of fresh retrieval on the same history."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))

from harness import aggregate as agg  # noqa: E402
from harness import run as hrun  # noqa: E402
from harness.common import FAIL, PASS, SKIPPED  # noqa: E402


def test_history_replay_reports_only_selected_fixture_probes():
    scripted = Path(hrun.SCRIPTED)
    harness = hrun.Harness(hrun.ScriptedDriver(str(scripted / "answers.json")),
                           hrun.ScriptedGrader(str(scripted / "grades.json")), runs=1)
    fixture = next(f for f in harness.manifest["fixtures"] if f["name"] == "vendor-approval")
    for arm in ("raw_history", "raw_history_fresh"):
        harness.run_agent_arm(fixture, harness.comparison_variant(fixture), arm, 1, fixture["name"])
    report = harness.results()["history_diagnostics"]
    assert report["mode"] == "offline-scripted" and report["valid_eval_result"] is False
    assert {row["probe"] for row in report["probes"]} == {p["id"] for p in fixture["probes"]}
    assert all(row["cost"] is None for row in report["probes"])
    assert report["totals"]["wins"] > 0


def test_history_only_cli_reports_complete_pairs_without_answers(tmp_path, capsys):
    path = tmp_path / "pairs.json"
    args = ["--history-only", "--runs", "1", "--fixture", "vendor-approval"]
    assert hrun.main(args + ["--out", str(path)]) == 0
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["missing_answers"] == 0 and report["runs_per_agent_arm"] == 1
    assert {item["fixture"] for item in report["probes"]} == {"vendor-approval"}
    assert "Corvane" not in json.dumps(report)
    path.write_text('{"answers": []}', encoding="utf-8")
    capsys.readouterr()
    assert hrun.main(args + ["--answers", str(path)]) == 1
    assert json.loads(capsys.readouterr().out)["missing_answers"] > 0
    assert hrun.main(["--history-only", "--fixture", "unknown"]) == 2


def sample():
    rows = []
    for arm, statuses, usage in [
        ("raw_history", [FAIL, PASS, PASS, FAIL, FAIL], (7, 2, 2)),
        ("raw_history_fresh", [PASS, FAIL, PASS, PASS, FAIL], (9, 1, 1)),
    ]:
        for i, status in enumerate(statuses, 1):
            rows.append(dict(fixture="approval", instance="approval", report_group="verification",
                             arm=arm, probe="current", status=status, run=i, missing=False,
                             answer={"text": "DO-NOT-EXPORT"}, reason="DO-NOT-EXPORT",
                             grades=[{"tokens": {"input_tokens": 999}}],
                             cost=dict(input_tokens=usage[0], output_tokens=usage[1], tool_calls=usage[2])))
    return {"pins": {"mode": "live", "valid_eval_result": False, "runs_per_agent_arm": 5},
            "aggregate": {"invalid": []}, "runs": rows,
            "history_pairs": [{"fixture": "approval", "probe": "current", "report_group": "verification"}]}


def test_fresh_source_effect_is_paired_by_run_but_decided_by_probe_majority():
    data = sample()
    data["runs"][5:] = reversed(data["runs"][5:])
    result = agg.history_diagnostics(data)
    assert not result["valid_eval_result"] and not result["invalid"]
    assert result["totals"] == dict(wins=1, losses=0, ties=0, skipped=0, invalid=0)
    probe, = result["probes"]
    assert probe["raw_history"] == FAIL and probe["raw_history_fresh"] == PASS
    assert probe["run_counts"] == dict(wins=2, losses=1, ties=2, skipped=0, invalid=0)
    assert probe["cost"] == {"raw_history": {"tokens": 45, "tool_calls": 10},
                             "raw_history_fresh": {"tokens": 50, "tool_calls": 5},
                             "delta": {"tokens": 5, "tool_calls": -5}}
    assert "DO-NOT-EXPORT" not in json.dumps(result)


def test_fixture_boundaries_and_skips():
    data = sample()
    rows = data["runs"]
    data["runs"] = rows + [dict(r, fixture="release", instance="release", status=FAIL)
                           for r in rows if r["arm"] == "raw_history_fresh"]
    data["history_pairs"].append(dict(fixture="other", probe="current", report_group="verification"))
    data["runs"][0]["status"] = PASS
    result = agg.history_diagnostics(data)
    assert result["totals"] == dict(wins=0, losses=0, ties=1, skipped=2, invalid=0)
    assert [row["effect"] for row in result["probes"]] == ["tie", SKIPPED, SKIPPED]
    assert result["probes"][-1]["run_counts"]["skipped"] == 5
    assert result["probes"][-1]["cost"] is None


def test_missing_after_retries_counts_as_failure_and_invalid_supersedes_results():
    data = sample()
    data["runs"][0]["status"] = PASS
    data["runs"][5].update(status=FAIL, missing=True, cost=None)
    probe, = agg.history_diagnostics(data)["probes"]
    assert probe["effect"] == "loss" and probe["cost"] is None
    data["aggregate"]["invalid"] = ["DO-NOT-EXPORT"]
    result = agg.history_diagnostics(data)
    assert result["invalid"] and result["totals"]["invalid"] == 1
    assert result["probes"][0]["run_counts"]["invalid"] == 5
    assert "DO-NOT-EXPORT" not in json.dumps(result)


def test_scripted_or_unknown_usage_never_produces_cost():
    data = sample()
    data["pins"]["mode"] = "offline-scripted"
    assert agg.history_diagnostics(data)["probes"][0]["cost"] is None
    data["pins"]["mode"] = "live"
    data["runs"][0]["cost"].update(input_tokens=0, output_tokens=0)
    assert agg.history_diagnostics(data)["probes"][0]["cost"] is None
    data["runs"][0]["cost"]["input_tokens"] = None
    assert agg.history_diagnostics(data)["probes"][0]["cost"] is None


def test_duplicate_or_out_of_range_runs_cannot_inflate_scores():
    data = sample()
    data["runs"].append(data["runs"][0])
    with pytest.raises(ValueError, match="duplicate history"):
        agg.history_diagnostics(data)
    data["runs"][-1] = dict(data["runs"][0], run=6)
    with pytest.raises(ValueError, match="invalid history"):
        agg.history_diagnostics(data)
