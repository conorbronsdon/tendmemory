"""Prove the synthetic SQL merge experiment catches races and altered inputs."""
import importlib.util
import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "ci" / "sqlite_proposals.py"
spec = importlib.util.spec_from_file_location("sqlite_proposals", SCRIPT)
sql = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sql)


def test_cli_runs_competing_merges_and_rollback_in_a_disposable_database(tmp_path):
    ran = subprocess.run([sys.executable, str(SCRIPT)], cwd=tmp_path, text=True,
                         capture_output=True, timeout=90, stdin=subprocess.DEVNULL)
    assert ran.returncode == 0, ran.stderr or ran.stdout
    report = json.loads(ran.stdout)
    assert report["format"] == "tendmemory-sqlite-proposals/1"
    assert report["team_backend_tested"] is False and report["failures"] == 0
    assert set(report["checks"]) == {
        "review_isolated", "wrong_review", "receipt_rollback", "competing_merges",
        "one_revision", "one_receipt", "unrelated_unchanged", "single_apply"}
    assert all(report["checks"].values())
    assert not list(tmp_path.iterdir())


def test_replay_race_applies_once_and_receipt_matches_original_review():
    with sql.fixture() as connect, connect() as observer:
        sql.stage(observer, "trial", "vendor", "approved")
        confirmed = sql.review(observer, "trial")
        ready = Barrier(2, timeout=30)

        def attempt():
            with connect() as writer:
                ready.wait()
                return sql.merge(writer, "trial", confirmed)

        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(attempt) for _ in range(2)]
            assert sorted(task.result() for task in tasks) == ["applied", "replay"]
        assert observer.execute("SELECT revision FROM records WHERE id='vendor'").fetchone() == (1,)
        assert observer.execute("SELECT * FROM receipts").fetchall() == [
            ("trial", "fixture-reviewer", confirmed)]
        assert sql.receipt_matches(observer, "trial", confirmed)
        with observer:
            observer.execute("UPDATE receipts SET reviewer = 'other'")
        assert not sql.receipt_matches(observer, "trial", confirmed)


def test_intervening_changes_invalidate_even_a_matching_digest():
    with sql.fixture() as connect, connect() as db:
        sql.stage(db, "old", "vendor", "declined")
        old = sql.review(db, "old")
        for change in ("approved", "pending"):
            sql.stage(db, change, "vendor", change)
            assert sql.merge(db, change, sql.review(db, change)) == "applied"
        assert db.execute("SELECT revision, digest FROM records WHERE id='vendor'").fetchone() == (
            2, sql.digest("pending"))
        assert sql.merge(db, "old", old) == "stale"
        assert db.execute("SELECT count(*) FROM receipts").fetchone() == (2,)


def test_digest_mismatch_with_unchanged_revision_is_stale():
    with sql.fixture() as connect, connect() as db:
        sql.stage(db, "update", "vendor", "declined")
        confirmed = sql.review(db, "update")
        with db:
            db.execute("UPDATE records SET digest = ? WHERE id='vendor'", (sql.digest("approved"),))
        before = sql._state(db)
        assert sql.merge(db, "update", confirmed) == "stale"
        assert sql._state(db) == before


def test_modified_proposal_invalidates_review_and_replacement_is_rejected():
    with sql.fixture() as connect, connect() as db:
        sql.stage(db, "update", "vendor", "approved")
        confirmed = sql.review(db, "update")
        with pytest.raises(sqlite3.IntegrityError):
            sql.stage(db, "update", "control", "changed")
        assert sql.review(db, "update") == confirmed
        with db:
            db.execute("UPDATE proposals SET candidate = ?", (sql.digest("declined"),))
        before = sql._state(db)
        assert sql.merge(db, "update", confirmed) == "refused"
        assert sql.merge(db, "missing", confirmed) == "refused"
        assert sql._state(db) == before
