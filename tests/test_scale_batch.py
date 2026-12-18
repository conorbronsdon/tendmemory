"""The CLI comparison must catch incorrect answers independently of timings."""
import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "ci" / "scale_batch.py"


@pytest.mark.parametrize("error", ["order", "authority", "source", "eligibility", "omitted"])
def test_wrong_result_fails_the_timing_run(monkeypatch, error):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    benchmark = importlib.import_module("scale_batch")
    queries, pairs = benchmark.workload(1000)
    assert len(queries) == 8 and len(set(sum(pairs, []))) == 16
    results = [
        {"query": q, "omitted": 0, "results": [
            {"id": rid, "class": "agent_report", "section": "main",
             "read_state": "source changed" if rid == "service00000" else "verified"} for rid in pair
        ]} for q, pair in zip(queries, pairs)
    ]
    benchmark.validate(results, 1000)
    if error == "order":
        results[0]["results"].reverse()
    elif error == "authority":
        results[0]["results"][0]["class"] = "untrusted"
    elif error == "source":
        results[0]["results"][0]["read_state"] = "verified"
    elif error == "eligibility":
        results[-1]["results"][1]["id"] = "service00999"
    else:
        results[-1]["omitted"] = 1
    with pytest.raises(ValueError):
        benchmark.validate(results, 1000)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux peak child RSS units")
def test_batch_smoke_profile_uses_two_modes(tmp_path):
    run = subprocess.run([sys.executable, str(SCRIPT), "--records", "17"],
                         capture_output=True, text=True, cwd=tmp_path, timeout=120)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result["records"] == 17 and result["rank_and_eligibility"] == "passed"
    assert result["reads"] == 16 and result["tokens"] == 6400
    assert len(result["queries"]) == 8
    assert set(result["timings"]) == {"hybrid_on", "hybrid_off"}
    for arm in result["timings"].values():
        assert set(arm) == {"independent", "batch"}
        for measurement in arm.values():
            assert measurement["wall_ms"] > 0 and measurement["peak_child_kib"] > 0
    assert not list(tmp_path.iterdir())
