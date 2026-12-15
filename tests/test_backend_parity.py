"""Exercise the shared storage smoke scenarios against disposable file stores."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys


SCRIPT = Path(__file__).resolve().parents[1] / "ci" / "backend_parity.py"
spec = importlib.util.spec_from_file_location("backend_parity", SCRIPT)
parity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(parity)


def test_file_smoke_does_not_claim_database_coverage(tmp_path, monkeypatch):
    for role in ("AUTHOR", "COMMITTER"):
        for field in ("NAME", "EMAIL"):
            monkeypatch.delenv(f"GIT_{role}_{field}", raising=False)
    run = subprocess.run([sys.executable, str(SCRIPT)], cwd=tmp_path, capture_output=True,
                         text=True, stdin=subprocess.DEVNULL, timeout=120)
    assert run.returncode == 0, run.stderr or run.stdout
    report = json.loads(run.stdout)
    assert report["format"] == "tendmemory-backend-smoke/1"
    assert report["backend"] == "file" and report["database_tested"] is False
    assert report["failures"] == 0
    assert {row["design_test"] for row in report["checks"]} == {12, 23, 24, 25}
    assert all(row["passed"] for row in report["checks"])
    assert {"missing-row", "ambiguous-row", "current-row", "recovered-row",
            "cached-comparison-is-historical", "record-digests-unchanged"} <= {
                row["case"] for row in report["checks"]}
    assert "Corvane" not in run.stdout and str(tmp_path) not in run.stdout


def test_smoke_detects_pointer_fallback_and_mislabelled_changed_value(monkeypatch):
    original_get = parity.sdk.Memory.get
    original_recall = parity.sdk.Memory.recall

    def fallback(client, rid, **options):
        result = original_get(client, rid, **options)
        if options.get("resolve") and result.entry["resolved"]["status"] == "unreadable":
            result.entry["resolved"].update(status="read", text="stale answer")
        return result

    def stale(client, query):
        result = original_recall(client, query)
        result.entries[0]["read_state"] = "verified"
        return result

    monkeypatch.setattr(parity.sdk.Memory, "get", fallback)
    monkeypatch.setattr(parity.sdk.Memory, "recall", stale)
    report = parity.file_report()
    assert report["failures"] == 3
    assert {r["case"] for r in report["checks"] if not r["passed"]} == {
        "missing-row", "ambiguous-row", "changed-value-labelled"}
    assert "stale answer" not in json.dumps(report)
