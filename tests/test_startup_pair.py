"""Check the startup cue rehearsal and its negative controls."""
import json
import os
import subprocess
import sys

import pytest

from tendmemory import rehearse as pair


def test_startup_pair_reports_only_checks(tmp_path, monkeypatch):
    monkeypatch.setenv("TENDMEM_SESSION_CHECK", "off")
    for role in ("AUTHOR", "COMMITTER"):
        for field in ("NAME", "EMAIL"):
            monkeypatch.delenv(f"GIT_{role}_{field}", raising=False)
    run = subprocess.run([sys.executable, "-m", "tendmemory.rehearse"], cwd=tmp_path, capture_output=True,
                         text=True, stdin=subprocess.DEVNULL, timeout=120)
    assert run.returncode == 0, run.stderr or run.stdout
    result = json.loads(run.stdout)
    assert result["format"] == "tendmemory-startup-pair/1"
    assert result["valid_eval_result"] is False and result["failures"] == 0
    assert all(row["passed"] and set(row) == {"case", "passed"} for row in result["checks"])
    assert {row["case"] for row in result["checks"]} == {
        "value-baseline", "value-unchanged", "pointer-baseline", "pointer-unchanged",
        "original-values", "original-pointer", "verified-before-change", "withheld-after-change",
        "withheld-while-unavailable", "recovered-pointer", "no-stale-revival", "changed-value-only", "unchanged-pointer-evidence",
        "changed-row-and-controls", "live-pointer-after-change", "value-missing-source",
        "pointer-missing-source", "missing-values", "no-pointer-fallback",
    }
    assert "Corvane" not in run.stdout and str(tmp_path) not in run.stdout and not run.stderr


@pytest.mark.parametrize("outputs", [
    ("record", "record", "record"),  # no cue
    ("record", "record\n[source check | changed]", "record\n[source check | changed]"),  # repeated
    ("record", "other\n[source check | changed]", "record"),  # altered hot set
    ("record", "record\n[source check | changed]\nprivate", "record"),  # extra output
])
def test_pair_rejects_broken_adapters(monkeypatch, outputs, capsys):
    iterator = iter(outputs)
    seen = []

    def broken(store, session_id):
        seen.append(os.environ["TENDMEM_SESSION_CHECK"])
        print(next(iterator))
        return 0

    monkeypatch.setenv("TENDMEM_SESSION_CHECK", "original")
    monkeypatch.setattr(pair.adapters, "session_start", broken)
    assert not pair._pair(None, "record", "changed")
    assert seen == ["off", "on", "on"] and os.environ["TENDMEM_SESSION_CHECK"] == "original"
    assert capsys.readouterr().out == ""


def test_unavailable_rehearsal_fails_without_printing_exception(monkeypatch, capsys):
    def unavailable(*args, **kwargs):
        raise OSError("private path")

    monkeypatch.setattr(pair.demo, "build", unavailable)
    assert pair.main() == 1
    out = capsys.readouterr()
    assert json.loads(out.out)["failures"] == 1
    assert "private path" not in out.out and not out.err
