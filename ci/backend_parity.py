"""Offline storage contract probes. Run with python ci/backend_parity.py."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tendmemory import demo, sdk


def exercise(values, pointers, approve, replace_register):
    """Exercise SDK-shaped clients seeded as in demo.build. See BACKEND_PARITY.md."""
    rows = []
    target, *controls = demo.VALUE_IDS

    def expect(number, case, passed):
        rows.append({"design_test": number, "case": case, "passed": bool(passed)})

    def pointer():
        result = pointers.get(demo.POINTER_ID, resolve=True)
        return (result.entry or {}).get("resolved") or {}

    def expect_live(case, status, date):
        live = pointer()
        expect(25, case, live.get("status") == "read" and live.get("class") == "untrusted"
               and (live.get("text") or "").split() == ["Status:", status, "Date:", date])

    unseen = values.get(target, read_budget=0).entry or {}
    expect(23, "no-comparison-yet", unseen.get("read_state") == "never checked" and not unseen.get("last_check"))
    before = {rid: values.get(rid) for rid in demo.VALUE_IDS}
    expect(23, "initial-selections", all(item.sha256 and item.entry and item.entry["read_state"] == "verified"
                                         for item in before.values()))
    expect_live("original-row", "Pending", "2026-10-05")
    approve()
    impact = values.impact("HEAD~1")
    prior = values.get(target, read_budget=0).entry or {}
    expect(24, "impact-is-read-only", (prior.get("last_check") or {}).get("outcome") == "verified")
    for method, report in (("impact", impact), ("check", values.check(since="HEAD~1"))):
        expect(24, method + "-only-changed-selection",
               not report.unreadable and not report.limited
               and [(a.id, a.state) for a in report.affected] == [(target, "source changed")])
    skipped = values.get(target, read_budget=0).entry or {}
    expect(23, "cached-comparison-is-historical", skipped.get("read_state") == "unverifiable"
           and (skipped.get("last_check") or {}).get("outcome") == "source changed")
    matches = values.recall("Corvane").entries
    expect(23, "changed-value-labelled", len(matches) == 1 and matches[0]["id"] == target
           and matches[0]["read_state"] == "source changed"
           and matches[0]["claim"] == (before[target].entry or {}).get("claim"))
    expect_live("current-row", "Approved", "2026-11-18")

    approved = demo.data_text("mutation/" + demo.REGISTER)
    row, = [line for line in approved.splitlines() if line.startswith("| Corvane Hosting |")]
    for case, text in (("missing-row", approved.replace(row + "\n", "")),
                       ("ambiguous-row", approved.replace(row, row + "\n" + row))):
        replace_register(text)
        live = pointer()
        expect(12, case, live.get("status") == "unreadable" and live.get("text") is None)
        expect(12, case + "-controls", all((values.get(rid).entry or {}).get("read_state") == "verified"
                                          for rid in controls))
    replace_register(approved)
    expect_live("recovered-row", "Approved", "2026-11-18")
    expect(23, "record-digests-unchanged", all(values.get(rid).sha256 == before[rid].sha256
                                               for rid in demo.VALUE_IDS))
    return rows


def file_report():
    def clock():
        return datetime(2026, 12, 7, 12, tzinfo=timezone.utc)

    with tempfile.TemporaryDirectory(prefix="tend-parity-") as path:
        fixture = demo.build(path, clock=clock)

        def replace_register(text):
            (fixture.src / demo.REGISTER).write_text(text, encoding="utf-8", newline="\n")

        rows = exercise(sdk.Memory(fixture.store.root, clock=clock),
                        sdk.Memory(fixture.pointer_store.root, clock=clock),
                        lambda: demo.mutate(fixture), replace_register)
    return {"format": "tendmemory-backend-smoke/1", "backend": "file",
            "database_tested": False, "checks": rows, "failures": sum(not r["passed"] for r in rows)}


def main():
    # The standalone process never needs a developer's Git identity.
    for role in ("AUTHOR", "COMMITTER"):
        os.environ[f"GIT_{role}_NAME"] = "Tend Parity"
        os.environ[f"GIT_{role}_EMAIL"] = "parity@example.invalid"
    report = file_report()
    print(json.dumps(report, indent=2))
    return int(bool(report["failures"]))


if __name__ == "__main__":
    raise SystemExit(main())
