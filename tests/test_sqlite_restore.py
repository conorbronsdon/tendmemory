"""Check the synthetic SQLite snapshot and its atomic restore boundary."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "ci" / "sqlite_restore.py"
spec = importlib.util.spec_from_file_location("sqlite_restore", SCRIPT)
sql = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sql)


@pytest.fixture
def raw():
    with sql.fixture() as connect, connect() as db:
        sql.seed(db)
        return sql.snapshot(db)


def test_sqlite_restore_cli_checks_interrupted_receipt_and_retry(tmp_path):
    run = subprocess.run([sys.executable, str(SCRIPT)], cwd=tmp_path, text=True,
                         capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
    assert run.returncode == 0, run.stderr or run.stdout
    assert json.loads(run.stdout) == {
        "format": "tendmemory-sqlite-restore/1", "team_backend_tested": False,
        "checks": {"rollback": True, "round_trip": True, "reviewers": True, "no_overwrite": True},
        "failures": 0,
    }
    assert not list(tmp_path.iterdir())


def test_restore_requires_original_digest_and_preserves_unmerged_proposal(raw):
    with sql.fixture() as connect, connect() as db:
        empty = sql.snapshot(db)
        with pytest.raises(ValueError, match="digest"):
            sql.restore(db, raw, "0" * 64)
        assert sql.snapshot(db) == empty
        sql.restore(db, raw, sql.checksum(raw))
        assert db.execute("SELECT revision, digest FROM records WHERE id='vendor'").fetchone() == (
            2, sql.digest("renewed"))
        assert db.execute("""SELECT id FROM proposals LEFT JOIN receipts ON id = proposal
                             WHERE proposal IS NULL""").fetchall() == [("alternative",)]
        with pytest.raises(ValueError, match="empty"):
            sql.restore(db, raw, sql.checksum(raw))
        assert sql.snapshot(db) == raw


@pytest.mark.parametrize("fault", [
    "reviewer", "receipt_digest", "orphan_receipt", "missing_receipt",
    "broken_chain", "pending_base", "changed_control", "duplicate", "version",
])
def test_recomputed_outer_hash_does_not_hide_inconsistent_rows(raw, fault):
    bundle = json.loads(raw)
    pending, approved, renewed = bundle["proposals"]
    first, last = bundle["receipts"]
    if fault == "reviewer":
        first[1] = "another-reviewer"
        first[2] = sql.digest("review/1", first[1], *approved)
    elif fault == "receipt_digest":
        first[2] = last[2]
    elif fault == "orphan_receipt":
        first[0] = "unknown"
    elif fault == "missing_receipt":
        bundle["receipts"].pop()
    elif fault == "broken_chain":
        renewed[3] = sql.digest("pending")
        last[2] = sql.digest("review/1", last[1], *renewed)
    elif fault == "pending_base":
        pending[2] = 10
    elif fault == "changed_control":
        bundle["records"][0][2] = sql.digest("different")
    elif fault == "duplicate":
        bundle["receipts"].append(first)
    elif fault == "version":
        bundle["format"] = "unknown"
    changed = sql.encode(bundle)
    with sql.fixture() as connect, connect() as db:
        empty = sql.snapshot(db)
        with pytest.raises(ValueError):
            sql.restore(db, changed, sql.checksum(changed))
        assert sql.snapshot(db) == empty


def test_readback_detects_late_mutation_before_commit(raw):
    with sql.fixture() as connect, connect() as db, connect() as observer:
        empty = sql.snapshot(observer)
        db.execute("""CREATE TEMP TRIGGER drift AFTER INSERT ON receipts
                      BEGIN UPDATE records SET revision = 99 WHERE id = 'control'; END""")
        with pytest.raises(ValueError, match="differs"):
            sql.restore(db, raw, sql.checksum(raw))
        assert not db.in_transaction and sql.snapshot(observer) == empty


def test_failed_restore_leaves_existing_transaction_alone(raw):
    with sql.fixture() as connect, connect() as db:
        db.execute("INSERT INTO records VALUES ('control', 0, ?)", (sql.digest("unchanged"),))
        with pytest.raises(ValueError, match="idle"):
            sql.restore(db, raw, sql.checksum(raw))
        assert db.in_transaction and db.execute("SELECT count(*) FROM records").fetchone() == (1,)
