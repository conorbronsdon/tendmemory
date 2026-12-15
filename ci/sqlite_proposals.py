"""Synthetic SQLite merge experiment. No store input or runtime adapter."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Barrier


REVIEWER = "fixture-reviewer"


def digest(*fields):
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode("utf-8")).hexdigest()


@contextmanager
def fixture():
    """Share a disposable synthetic database across independent connections."""
    with tempfile.TemporaryDirectory(prefix="tend-merge-") as root:
        path = Path(root) / "experiment.sqlite"

        @contextmanager
        def connect():
            with closing(sqlite3.connect(path, timeout=15)) as db:
                db.execute("PRAGMA foreign_keys = ON")
                yield db

        with connect() as db, db:
            db.executescript("""
                CREATE TABLE records (
                    id TEXT PRIMARY KEY NOT NULL, revision INTEGER NOT NULL, digest TEXT NOT NULL
                );
                CREATE TABLE proposals (
                    id TEXT PRIMARY KEY NOT NULL, target TEXT NOT NULL REFERENCES records(id),
                    base_revision INTEGER NOT NULL, base_digest TEXT NOT NULL, candidate TEXT NOT NULL
                );
                CREATE TABLE receipts (
                    proposal TEXT PRIMARY KEY NOT NULL REFERENCES proposals(id),
                    reviewer TEXT NOT NULL, reviewed_digest TEXT NOT NULL
                );
            """)
            db.executemany("INSERT INTO records VALUES (?, 0, ?)",
                           [("vendor", digest("pending")), ("control", digest("unchanged"))])
        yield connect


def stage(db, proposal, target, candidate):
    """Capture the current base version in the proposal without updating it."""
    with db:
        written = db.execute("""
            INSERT INTO proposals
            SELECT ?, id, revision, digest, ? FROM records WHERE id = ?
        """, (proposal, digest(candidate), target))
        if written.rowcount != 1:
            raise ValueError("unknown target")


def _payload(db, proposal):
    return db.execute("""
        SELECT id, target, base_revision, base_digest, candidate FROM proposals WHERE id = ?
    """, (proposal,)).fetchone()


def review(db, proposal):
    payload = _payload(db, proposal)
    if payload is None:
        raise ValueError("unknown proposal")
    return digest("review/1", REVIEWER, *payload)


def merge(db, proposal, confirmation):
    """Serialize writers before inspecting the proposal and comparing its base."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        payload = _payload(db, proposal)
        if payload is None or digest("review/1", REVIEWER, *payload) != confirmation:
            return "refused"
        if db.execute("SELECT 1 FROM receipts WHERE proposal = ?", (proposal,)).fetchone():
            return "replay"
        _, target, revision, base, candidate = payload
        write = db.execute("""
            UPDATE records SET revision = revision + 1, digest = ?
            WHERE id = ? AND revision = ? AND digest = ?
        """, (candidate, target, revision, base))
        if write.rowcount != 1:
            return "stale"
        db.execute("INSERT INTO receipts VALUES (?, ?, ?)", (proposal, REVIEWER, confirmation))
        return "applied"


def receipt_matches(db, proposal, confirmation):
    """Check the recorded approval against the supplied original review."""
    row = db.execute("""
        SELECT reviewer, reviewed_digest FROM receipts WHERE proposal = ?
    """, (proposal,)).fetchone()
    return row == (REVIEWER, confirmation) and review(db, proposal) == confirmation


def _state(db):
    records = {rid: (version, value) for rid, version, value in db.execute(
        "SELECT id, revision, digest FROM records")}
    return records, db.execute("SELECT * FROM receipts ORDER BY proposal").fetchall()


def smoke():
    checks = {}
    with fixture() as connect, connect() as observer:
        baseline = _state(observer)
        candidates = {"first": "approved", "second": "declined"}
        reviews = {}
        for pid, value in candidates.items():
            stage(observer, pid, "vendor", value)
            reviews[pid] = review(observer, pid)
        checks["review_isolated"] = _state(observer) == baseline
        checks["wrong_review"] = (merge(observer, "first", reviews["second"]) == "refused"
                                  and _state(observer) == baseline)

        # Force a failure *after* the record update. A different connection
        # must see the original revision and no evidence of an applied merge.
        with connect() as writer:
            writer.execute("""CREATE TEMP TRIGGER fail_receipt BEFORE INSERT ON receipts
                              BEGIN SELECT RAISE(ABORT, 'receipt unavailable'); END""")
            try:
                merge(writer, "first", reviews["first"])
            except sqlite3.IntegrityError as exc:
                checks["receipt_rollback"] = (str(exc) == "receipt unavailable" and not writer.in_transaction
                                              and _state(observer) == baseline)
            else:
                checks["receipt_rollback"] = False

        ready = Barrier(2, timeout=30)

        def attempt(pid):
            with connect() as db:
                ready.wait()
                return pid, merge(db, pid, reviews[pid])

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = dict(pool.map(attempt, candidates))
        checks["competing_merges"] = sorted(outcomes.values()) == ["applied", "stale"]
        winner = next((pid for pid, result in outcomes.items() if result == "applied"), None)
        records, receipts = _state(observer)
        checks["unrelated_unchanged"] = records.get("control") == baseline[0]["control"]
        checks["one_revision"] = bool(winner and len(records) == 2
                                      and records.get("vendor") == (1, digest(candidates[winner])))
        checks["one_receipt"] = bool(winner and len(receipts) == 1
                                     and receipt_matches(observer, winner, reviews[winner]))
        checks["single_apply"] = bool(winner and merge(observer, winner, reviews[winner]) == "replay"
                                      and _state(observer) == (records, receipts))
    return {"format": "tendmemory-sqlite-proposals/1", "team_backend_tested": False,
            "checks": checks, "failures": sum(not passed for passed in checks.values())}


if __name__ == "__main__":
    report = smoke()
    print(json.dumps(report, indent=2))
    raise SystemExit(int(bool(report["failures"])))
