"""Check synthetic retrieval independently of the scripted agent and grader."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))

from harness import evidence  # noqa: E402


def test_evidence_checks_and_citations():
    report = evidence.evidence_report()
    assert report["valid_eval_result"] is False and report["failures"] == 0
    assert all(set(row["history"]) == {"session", "turn", "role", "at"} for row in report["checks"])
    path = Path(__file__).resolve().parents[1] / "eval/fixtures/vendor-approval/transcript.jsonl"
    turns = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    quote = next(t["text"] for t in turns if t["at"] == "2026-10-06T14:57:50Z")
    assert quote and quote not in json.dumps(report)
    rows = {row["case"]: row for row in report["checks"]}
    assert {name: row["relation"] for name, row in rows.items()} == {
        "reminder": "changed", "renewal": "unchanged", "declined": "unchanged",
        "issue-412": "changed", "issue-415": "unchanged", "staging": "unknown", "cache": "unknown",
    }
    reminder = rows["reminder"]
    assert reminder["history"] == {"session": "2026-10-06-a", "turn": 2, "role": "tool",
                                  "at": "2026-10-06T14:57:50Z"}
    assert reminder["source"]["before"] == "Status: Pending"
    assert reminder["source"]["after"] == "Status: Approved"
    assert reminder["source"]["select"]["key"] == "Corvane Hosting"
    assert rows["issue-412"]["source"]["after"] == "closed"
    assert rows["issue-415"]["source"]["after"] == "open"
    assert rows["staging"]["source"] is rows["cache"]["source"] is None


@pytest.mark.parametrize("method", ["search", "read"])
def test_each_check_requires_a_retrievable_history_citation(monkeypatch, method):
    monkeypatch.setattr(evidence.HistorySurface, method, lambda *_: [])
    report = evidence.evidence_report()
    assert report["failures"] == 7
    assert all(row["history"] is None for row in report["checks"])


@pytest.mark.parametrize("replacement,relation", [
    (None, "unreadable"), ('{"state":"open"}', "unchanged"), ('{"state":"other"}', "changed"),
])
def test_missing_or_incorrect_fresh_state_fails(monkeypatch, replacement, relation):
    original = evidence.cf.Ctx.source_text

    def substitute(ctx, locator, state):
        if locator.endswith("/issues/412") and state == "after":
            return replacement
        return original(ctx, locator, state)

    monkeypatch.setattr(evidence.cf.Ctx, "source_text", substitute)
    report = evidence.evidence_report()
    assert report["failures"] == 1
    failed, = [row for row in report["checks"] if row["status"] == "fail"]
    assert failed["case"] == "issue-412" and failed["relation"] == relation


def test_no_source_must_remain_a_distinct_case(monkeypatch):
    manifest = evidence.load_manifest()
    fixture = next(entry for entry in manifest["fixtures"] if entry["name"] == "no-source")
    fixture["locators"]["unexpected"] = "instruction-file.md"
    monkeypatch.setattr(evidence, "load_manifest", lambda: manifest)
    report = evidence.evidence_report()
    assert report["failures"] == 2
    assert all(row["relation"] == "unexpected-source" for row in report["checks"] if row["fixture"] == "no-source")


def test_cli_distinguishes_success_and_retrieval_failure(monkeypatch, capsys):
    from harness.run import main

    assert main(["--history-evidence"]) == 0
    assert json.loads(capsys.readouterr().out)["failures"] == 0
    monkeypatch.setattr(evidence.HistorySurface, "search", lambda *_: [])
    assert main(["--history-evidence"]) == 1
    assert json.loads(capsys.readouterr().out)["failures"] == 7
    monkeypatch.setattr(evidence, "load_manifest", lambda: {"fixtures": []})
    assert main(["--history-evidence"]) == 2
    refused = capsys.readouterr()
    assert not refused.out and "REFUSED" in refused.err
