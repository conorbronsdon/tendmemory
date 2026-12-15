"""The SQLite experiment only projects the kernel's eligible metadata."""
import importlib.util
import json
import sqlite3
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from conftest import basic_input
from tendmemory.recall import recall
from tendmemory.store import Eligibility, SourceInput, StoreError


SCRIPT = Path(__file__).resolve().parents[1] / "ci" / "sqlite_snapshot.py"
spec = importlib.util.spec_from_file_location("sqlite_snapshot", SCRIPT)
sql = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sql)


def test_cli_compares_demo_stores_without_emitting_identifiers(tmp_path):
    run = subprocess.run([sys.executable, str(SCRIPT)], cwd=tmp_path, capture_output=True,
                         text=True, stdin=subprocess.DEVNULL, timeout=120)
    assert run.returncode == 0, run.stderr or run.stdout
    assert json.loads(run.stdout) == {
        "format": "tendmemory-sqlite-snapshot/1", "input_backend": "file",
        "team_backend_tested": False, "checks": 12, "failures": 0,
    }
    assert not list(tmp_path.iterdir())


def test_subject_segments_order_and_lookup_match_the_kernel(standard):
    parent = standard.capture(basic_input(id="parent", subject="ops/acme"))
    child = standard.capture(basic_input(id="hot-child", subject="ops/acme/tools", hot=True))
    standard.capture(basic_input(subject="ops/acme-shop/tools"))
    external = standard.capture(basic_input(
        id="external", subject="ops/acme/news", claim="A public update.",
        sources=[SourceInput(ref="https://forum.example.com/t/1", channel="external")]))
    expected = [r["id"] for r in recall(standard, subject="ops/acme").entries]
    assert expected == [child.id, parent.id, external.id]
    with sql.snapshot(standard) as view:
        assert view.browse("OPS/ACME/") == view.browse("ops/acme") == expected
        assert view.browse("ops/ac") == []
        assert view.get("missing'") is None
        assert view.get(external.id).authority == "untrusted"
        assert view.get(child.id).sha256 == standard.get(child.id).sha256
        with pytest.raises(ValueError):
            view.browse("ops//acme")
        assert view._db.execute("PRAGMA database_list").fetchall() == [(0, "main", "")]
        assert view._db.execute("PRAGMA temp_store").fetchone() == (2,)
        with pytest.raises(sqlite3.OperationalError):
            view._db.execute("DELETE FROM active")
    with pytest.raises(sqlite3.ProgrammingError):
        view.get(parent.id)


def test_rebuild_rechecks_eligibility_and_never_hydrates_sensitive(standard, clock, monkeypatch):
    saved = standard.capture(basic_input(subject="ops/review", volatility="fast"))
    private = standard.capture(basic_input(subject="ops/private", sensitive=True, claim="Private text."))
    assert standard.get(private.id).record
    real = standard.judge_record_files
    calls = []

    def judged(*, include_sensitive):
        calls.append(include_sensitive)
        return real(include_sensitive=include_sensitive)

    monkeypatch.setattr(standard, "judge_record_files", judged)
    with sql.snapshot(standard) as first:
        assert first.get(private.id) is None
        assert first.browse("ops") == [saved.id]
        clock.state["now"] += timedelta(days=40)
        assert first.get(saved.id) is not None
    with sql.snapshot(standard) as second:
        assert second.get(saved.id) is None and second.browse("ops") == []
    assert calls == [False, False]


@pytest.mark.parametrize("fault", ["duplicate", "unreadable", "restore"])
def test_late_failure_rolls_back_entire_projection(standard, monkeypatch, fault):
    standard.capture(basic_input(id="first"))
    rows = standard.judge_record_files(include_sensitive=False)
    if fault == "duplicate":
        rows.append(rows[0])
    elif fault == "unreadable":
        rows.append(("bad", Eligibility(None, None, ["broken"], unreadable=True)))
    else:
        def interrupted(epoch):
            raise StoreError("restore epoch changed")

        monkeypatch.setattr(standard, "_read_end", interrupted)
    monkeypatch.setattr(standard, "judge_record_files", lambda *, include_sensitive: rows)
    events = []
    connect = sqlite3.connect

    def traced(name):
        db = connect(name)
        db.set_trace_callback(lambda statement: events.append(statement.split()[0]))
        return db

    monkeypatch.setattr(sql.sqlite3, "connect", traced)
    with pytest.raises(StoreError):
        with sql.snapshot(standard):
            pytest.fail("partial snapshot escaped")
    assert "INSERT" in events and events[-1] == "ROLLBACK"
