"""Portable synthetic revision and receipt snapshots. No runtime store input."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path


FORMAT = "tendmemory-sqlite-restore/1"
REVIEWER = "fixture-reviewer"
TABLES = {"records": 3, "proposals": 5, "receipts": 3}


def encode(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8")


def checksum(raw):
    return hashlib.sha256(raw).hexdigest()


def digest(*fields):
    return checksum(encode(fields))


BASE = {"vendor": digest("pending"), "control": digest("unchanged")}


@contextmanager
def fixture():
    """Create an empty, disposable target using the proposal experiment's layout."""
    with tempfile.TemporaryDirectory(prefix="tend-restore-") as root:
        path = Path(root) / "scratch.sqlite"

        @contextmanager
        def connect():
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA foreign_keys = ON")
                yield db

        with connect() as db:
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
        yield connect


def seed(db):
    approved = ("approve", "vendor", 0, BASE["vendor"], digest("approved"))
    renewed = ("renew", "vendor", 1, approved[4], digest("renewed"))
    pending = ("alternative", "vendor", 0, BASE["vendor"], digest("declined"))
    with db:
        db.executemany("INSERT INTO records VALUES (?, ?, ?)",
                       [("control", 0, BASE["control"]), ("vendor", 2, renewed[4])])
        db.executemany("INSERT INTO proposals VALUES (?, ?, ?, ?, ?)", [approved, renewed, pending])
        db.executemany("INSERT INTO receipts VALUES (?, ?, ?)",
                       [(p[0], REVIEWER, digest("review/1", REVIEWER, *p)) for p in (approved, renewed)])


def _snapshot(db):
    return encode({"format": FORMAT, **{
        table: db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall() for table in TABLES}})


def snapshot(db):
    if db.in_transaction:
        raise ValueError("snapshot needs an idle connection")
    with db:
        db.execute("BEGIN")
        return _snapshot(db)


def _validate(bundle):
    """Reconstruct each applied revision from the fixture's original digests."""
    if not isinstance(bundle, dict) or bundle.get("format") != FORMAT or set(bundle) != {*TABLES, "format"}:
        raise ValueError("unknown snapshot format")
    for table, width in TABLES.items():
        rows = bundle[table]
        if (not isinstance(rows, list) or not all(isinstance(r, list) and len(r) == width
                                                 and isinstance(r[0], str) for r in rows)
                or len({r[0] for r in rows}) != len(rows)):
            raise ValueError("invalid or duplicate row")
    proposals = {row[0]: row for row in bundle["proposals"]}
    for _, target, revision, base, candidate in proposals.values():
        if (not isinstance(target, str) or target not in BASE or type(revision) is not int or revision < 0
                or not isinstance(candidate, str) or not re.fullmatch("[0-9a-f]{64}", candidate)):
            raise ValueError("invalid proposal")
    applied = []
    for pid, reviewer, confirmation in bundle["receipts"]:
        proposal = proposals.get(pid)
        if (not proposal or reviewer != REVIEWER
                or confirmation != digest("review/1", REVIEWER, *proposal)):
            raise ValueError("invalid receipt or reviewer")
        applied.append(proposal)
    history = {rid: [value] for rid, value in BASE.items()}
    for _, target, revision, base, candidate in sorted(applied, key=lambda row: row[2]):
        chain = history[target]
        if revision != len(chain) - 1 or base != chain[-1]:
            raise ValueError("broken revision chain")
        chain.append(candidate)
    for _, target, revision, base, _ in proposals.values():
        if revision >= len(history[target]) or history[target][revision] != base:
            raise ValueError("unknown proposal base")
    expected = [[rid, len(chain) - 1, chain[-1]] for rid, chain in sorted(history.items())]
    if encode(bundle["records"]) != encode(expected):
        raise ValueError("record versions disagree with receipts")


def restore(db, raw, expected_digest):
    if db.in_transaction:
        raise ValueError("restore needs an idle connection")
    if checksum(raw) != expected_digest:
        raise ValueError("snapshot digest mismatch")
    bundle = json.loads(raw)
    _validate(bundle)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if any(db.execute(f"SELECT 1 FROM {name} LIMIT 1").fetchone() for name in TABLES):
            raise ValueError("restore needs an empty target")
        for name, width in TABLES.items():
            placeholders = ", ".join("?" for _ in range(width))
            db.executemany(f"INSERT INTO {name} VALUES ({placeholders})", bundle[name])
        if _snapshot(db) != raw:
            raise ValueError("restored snapshot differs")


def smoke():
    with fixture() as source, source() as original:
        seed(original)
        raw = snapshot(original)
    expected = checksum(raw)
    checks = {}
    with fixture() as target, target() as observer:
        empty = snapshot(observer)
        with target() as writer:
            writer.execute("""CREATE TEMP TRIGGER interrupt BEFORE INSERT ON receipts
                              WHEN NEW.proposal = 'renew'
                              BEGIN SELECT RAISE(ABORT, 'interrupted receipt'); END""")
            try:
                restore(writer, raw, expected)
            except sqlite3.IntegrityError as exc:
                checks["rollback"] = (str(exc) == "interrupted receipt" and not writer.in_transaction
                                      and snapshot(observer) == empty)
            else:
                checks["rollback"] = False
        with target() as writer:
            restore(writer, raw, expected)
        checks["round_trip"] = snapshot(observer) == raw
        checks["reviewers"] = observer.execute(
            "SELECT proposal, reviewer FROM receipts ORDER BY proposal"
        ).fetchall() == [("approve", REVIEWER), ("renew", REVIEWER)]
        try:
            restore(observer, raw, expected)
        except ValueError:
            checks["no_overwrite"] = snapshot(observer) == raw
        else:
            checks["no_overwrite"] = False
    return {"format": FORMAT, "team_backend_tested": False, "checks": checks,
            "failures": sum(not passed for passed in checks.values())}


if __name__ == "__main__":
    report = smoke()
    print(json.dumps(report, indent=2))
    raise SystemExit(int(bool(report["failures"])))
