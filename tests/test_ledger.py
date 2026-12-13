import json

import pytest

from conftest import selected_input
from tendmemory import curate, ledger
from tendmemory.cli import main
from tendmemory.store import StoreError


def test_usage(sstore, capsys):
    sstore.capture(selected_input())
    result = curate.curate(sstore, "rot")
    inputs = json.loads((sstore.root / "proposals" / result.run / "inputs.json").read_text())
    curate.curate(sstore, "lint")
    report = ledger.usage(sstore)
    row, = report["weeks"]
    assert row["passes"] == 2 and row["estimated_input_tokens"] == inputs["tokens"] > 0
    assert sum(row["by_mode"].values()) == inputs["tokens"]
    assert report["unmeasured_passes"] == report["uncounted_receipts"] == 0
    args = ["--store", str(sstore.root), "budget", "--usage"]
    capsys.readouterr()
    assert main(args + ["--json"]) == 0
    assert json.loads(capsys.readouterr().out) == report
    assert main(args) == 0
    assert row["week"] in capsys.readouterr().out


def test_missing_and_bad_usage(sstore, monkeypatch):
    data = {"kind": "pass", "at": "2025-12-29T00:00:00Z",
            "counts": dict.fromkeys(["selected", "reads", "kept", "rejected"], 0)}
    rows = [(None, data), (None, dict(data, estimated_input_tokens={"value": True, "other": 0, "pointer": 0}))]
    monkeypatch.setattr(sstore, "counted_receipts", lambda: (rows, {"ignored": "edited"}))
    report = ledger.usage(sstore)
    assert report["weeks"] == [] and report["unmeasured_passes"] == 2 and report["uncounted_receipts"] == 1
    assert report["corrections"]["estimated_tokens_per_correction"] is None


def test_feature_off(minimal):
    with pytest.raises(StoreError, match="cost-ledger"):
        ledger.usage(minimal)
