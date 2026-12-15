"""Offline SQLite experiment for the storage contract. No runtime backend."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tendmemory import demo, recall
from tendmemory.store import StoreError, refuses_unfinished_restore


class Row(NamedTuple):
    id: str
    subject: str | None
    mode: str
    authority: str
    labels: tuple[str, ...]
    sha256: str


class Snapshot:
    """Metadata for exact eligible IDs, without redirecting historical IDs."""

    def __init__(self, db):
        self._db = db

    def get(self, rid: str) -> Row | None:
        row = self._db.execute(
            "SELECT id, subject, mode, authority, labels, digest FROM active WHERE id = ?", (rid,)
        ).fetchone()
        if row is None:
            return None
        return Row(*row[:4], tuple(json.loads(row[4])), row[5])

    def browse(self, subject: str) -> list[str]:
        prefix = recall._subject_prefix(subject)
        if prefix is None:
            raise ValueError("a subject is required")
        # No wildcard matching. A path ends here or continues at a slash.
        rows = self._db.execute(
            """SELECT id FROM active WHERE subject = ? OR instr(subject, ?) = 1
               ORDER BY authority = 'untrusted', down_weight, cold, negative_importance, id""",
            (prefix, prefix + "/"),
        )
        return [rid for rid, in rows]


def _rows(store):
    seen = set()
    for rid, found in store.judge_record_files(include_sensitive=False):
        if found.unreadable or rid in seen:
            raise StoreError("cannot build a complete, unambiguous snapshot")
        seen.add(rid)
        if not found.eligible or found.record.get("sensitive"):
            continue
        record = found.record
        cold, negative_importance = recall.hint_key(record)
        down = bool((record.get("retrieval") or {}).get("down_weight"))
        yield (rid, record.get("subject"), record["mode"], found.authority, json.dumps(found.labels),
               found.sha256, down, cold, negative_importance)


@refuses_unfinished_restore
def _load(store, db):
    db.execute("""CREATE TABLE active (
        id TEXT PRIMARY KEY NOT NULL, subject TEXT, mode TEXT NOT NULL, authority TEXT NOT NULL,
        labels TEXT NOT NULL, digest TEXT NOT NULL, down_weight INTEGER NOT NULL,
        cold INTEGER NOT NULL, negative_importance INTEGER NOT NULL
    )""")
    db.executemany("INSERT INTO active VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", _rows(store))


@contextmanager
def snapshot(store):
    """Build once, publish only on successful commit and close on every exit."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA temp_store = MEMORY")
        with db:
            db.execute("BEGIN")
            _load(store, db)
        db.execute("PRAGMA query_only = ON")
        yield Snapshot(db)


def smoke():
    """Run the fixed vendor fixture in temporary stores. Return counts only."""
    def clock():
        return datetime(2026, 12, 7, 12, tzinfo=timezone.utc)

    checks = []
    with tempfile.TemporaryDirectory(prefix="tend-sqlite-") as root:
        fixture = demo.build(root, clock=clock)
        for store, ids in ((fixture.store, demo.VALUE_IDS), (fixture.pointer_store, (demo.POINTER_ID,))):
            with snapshot(store) as view:
                for rid in ids:
                    found = store.get(rid)
                    checks.append(found.record is not None and view.get(rid) == Row(
                        rid, found.record["subject"], found.record["mode"], found.authority,
                        tuple(found.labels), found.sha256))
                checks.append(view.get("absent-record") is None)
                for subject in ("vendor", "vendor/corvane-hosting", "vendor/corvane"):
                    result = recall.recall(store, subject=subject)
                    checks.append(not result.omitted and view.browse(subject) == [r["id"] for r in result.entries])
    return {"format": "tendmemory-sqlite-snapshot/1", "input_backend": "file",
            "team_backend_tested": False, "checks": len(checks), "failures": checks.count(False)}


if __name__ == "__main__":
    for role in ("AUTHOR", "COMMITTER"):
        os.environ[f"GIT_{role}_NAME"] = "Tend Snapshot"
        os.environ[f"GIT_{role}_EMAIL"] = "snapshot@example.invalid"
    report = smoke()
    print(json.dumps(report, indent=2))
    raise SystemExit(int(bool(report["failures"])))
