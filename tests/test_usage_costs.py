"""Local aggregate usage derives from existing measurements and writes nothing."""
import json

import pytest

from conftest import ACME_ROW, REGISTER, basic_input, git, selected_input, write_files
from tendmemory import curate, hotset, ledger, read_receipts, review
from tendmemory.cli import main
from tendmemory.proposals import record_digest
from tendmemory.recall import recall
from test_apply import at_terminal, item_ids  # noqa: F401


def lines(store):
    text = hotset.load(store).text
    return [line for line in text.splitlines() if line.startswith("- ")]


def test_only_exact_hot_lines_contribute_to_the_local_estimate(standard, monkeypatch, capsys):
    rid = standard.capture(basic_input(hot=True)).id
    for sid in ("session-one", "session-two", "session-two"):
        monkeypatch.setenv("TENDMEM_SESSION", sid)
        line, = lines(standard)
    monkeypatch.setenv("TENDMEM_SESSION", "ordinary-only")
    assert recall(standard, "quick").entries
    logs = standard.root / ".local" / "reads"
    with (logs / "ordinary-only.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"id":"sensitive-id"}\n')  # Opaque, never counted.
    before = {p: p.read_bytes() for p in logs.iterdir()}
    monkeypatch.setattr(hotset, "load", lambda *a: pytest.fail("issued another load"))
    cost = (len(line) + 3) // 4
    report = ledger.usage(standard)
    assert report["sessions"] == {"status": "matched", "matched_sessions": 2, "matched_lines": 3,
                                  "unmatched_rows": 1, "partial": False, "estimated_input_tokens": cost * 3,
                                  "estimated_tokens_per_matched_session": cost * 1.5}
    args = ["--store", str(standard.root), "budget", "--usage"]
    assert main(args + ["--json"]) == 0
    raw = capsys.readouterr().out
    assert json.loads(raw) == report
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "2 matched sessions" in text and "3 lines" in text
    for private in (rid, line, "sensitive-id", "session-one", "session-two", "ordinary-only", str(standard.root)):
        assert private not in text + raw
    assert before == {p: p.read_bytes() for p in logs.iterdir()}


def test_no_log_or_stale_match_is_unknown(standard, monkeypatch):
    assert ledger.usage(standard)["sessions"]["status"] == "unavailable"
    assert not (standard.root / ".local" / "reads").exists()
    standard.capture(basic_input(hot=True))
    monkeypatch.setenv("TENDMEM_CAPTURE", "off")
    lines(standard)
    result = ledger.usage(standard)["sessions"]
    assert result["status"] == "no_matches" and result["estimated_input_tokens"] is None
    monkeypatch.delenv("TENDMEM_CAPTURE")
    monkeypatch.setenv("TENDMEM_SESSION", "one")
    lines(standard)
    path = standard.root / ".local" / "reads" / "one.jsonl"
    row = json.loads(path.read_bytes())
    row["digest"] = "0" * 64
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    result = ledger.usage(standard)["sessions"]
    assert result["unmatched_rows"] == 1 and result["estimated_tokens_per_matched_session"] is None
    standard.config["modules"]["read-receipts"] = False
    monkeypatch.setattr(read_receipts, "local_logs", lambda *a: pytest.fail("read disabled logs"))
    assert ledger.usage(standard)["sessions"]["status"] == "disabled"


def test_damage_and_budget_skips_are_explicit(standard, monkeypatch):
    standard.capture(basic_input(hot=True))
    monkeypatch.setenv("TENDMEM_SESSION", "one")
    lines(standard)
    path = standard.root / ".local" / "reads" / "one.jsonl"
    with path.open("ab") as f:
        f.write(b"invalid\n" + b"x" * 600 + b"\n" + b"truncated")
    result = ledger.usage(standard)["sessions"]
    assert result["partial"] and result["matched_lines"] == 1
    monkeypatch.setattr(ledger, "MAX_LOCAL_BYTES", 32)
    result = ledger.usage(standard)["sessions"]
    assert result["partial"] and result["matched_lines"] == 0 and result["estimated_input_tokens"] is None


@pytest.mark.parametrize("bad", ["tracked-index", "linked-index", "edited-index", "tracked-log", "linked-log"])
def test_session_usage_excludes_nonlocal_history(standard, monkeypatch, tmp_path, bad):
    standard.capture(basic_input(hot=True))
    monkeypatch.setenv("TENDMEM_SESSION", "one")
    line, = lines(standard)
    path = (hotset.index_path(standard) if bad.endswith("index")
            else standard.root / ".local" / "reads" / "one.jsonl")
    if bad.startswith("tracked"):
        git(standard.root, "add", "-f", path.relative_to(standard.root).as_posix())
    elif bad.startswith("linked"):
        other = tmp_path / "outside"
        path.rename(other)
        try:
            path.symlink_to(other)
        except OSError:
            pytest.skip("requires symlink support")
    else:
        path.write_text("# tendmem hot set\n" + line[:-8] + "mismatch\n", encoding="utf-8")
    result = ledger.usage(standard)["sessions"]
    assert result["status"] in ("unavailable", "no_matches") and result["estimated_input_tokens"] is None


def review_retraction(sstore, src):
    rid = sstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": REGISTER.replace("Acme Hosting", "Acme Cloud")})
    run = curate.curate(sstore, "rot").run
    fid, = item_ids(sstore, run, "flag")
    decision = review.decide(sstore, run, resolve={fid: "retract:never_true"},
                             statements={fid: "private-statement-canary"}, confirm_as_person=True)
    return rid, run, fid, decision


def test_cost_includes_work_without_a_correction_and_excludes_pending_decisions(sstore, src, at_terminal):
    sstore.capture(basic_input())
    curate.curate(sstore, "rot")
    rid, run, fid, decision = review_retraction(sstore, src)
    before = ledger.usage(sstore)
    assert before["corrections"] == {"status": "measured", "applied_corrections": 0,
                                     "estimated_tokens_per_correction": None}
    assert review.apply(sstore, run, decision["review_sha256"]).applied == [fid]
    report = ledger.usage(sstore)
    week, = report["weeks"]
    assert week["passes"] == 2 and week["estimated_input_tokens"] > 0
    assert report["corrections"] == {"status": "measured", "applied_corrections": 1,
                                     "estimated_tokens_per_correction": week["estimated_input_tokens"]}
    output = ledger.render_usage(report) + json.dumps(report)
    assert "1 applied" in output
    for field in (rid, run, fid, "private-statement-canary", decision["review_sha256"]):
        assert field not in output


def test_a_confirmation_is_separate_from_a_correction(sstore, at_terminal):
    rid = sstore.capture(selected_input()).id
    item = {"action": "confirm", "target": rid, "base_sha256": record_digest(sstore, rid),
            "reasoning": "The register still shows Pending.",
            "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}
    run = curate.curate(sstore, "rot", proposals=[item]).run
    iid, = item_ids(sstore, run, "confirm")
    decision = review.decide(sstore, run, accept=[iid], statements={iid: "Still pending."}, confirm_as_person=True)
    assert review.apply(sstore, run, decision["review_sha256"]).applied == [iid]
    result = ledger.usage(sstore)["corrections"]
    assert result["applied_corrections"] == 0 and result["estimated_tokens_per_correction"] is None


@pytest.mark.parametrize("bad", ["decision", "proposal", "link", "edited-receipt", "missing", "duplicate"])
def test_incomplete_evidence_never_yields_a_ratio(bad, sstore, src, at_terminal, monkeypatch, tmp_path):
    _, run, _, decision = review_retraction(sstore, src)
    receipt = review.apply(sstore, run, decision["review_sha256"]).receipt
    path = decision["path"]
    if bad == "link":
        other = tmp_path / "another"
        path.rename(other)
        try:
            path.symlink_to(other)
        except OSError:
            pytest.skip("requires symlink support")
    elif bad == "missing":
        path.unlink()
    elif bad == "duplicate":
        counted, problems = sstore.counted_receipts()
        counted += [(p, data) for p, data in counted if data.get("kind") == "apply"]
        monkeypatch.setattr(sstore, "counted_receipts", lambda: (counted, problems))
    else:
        if bad == "proposal":
            path = sstore.root / "proposals" / run / "proposals.json"
        elif bad == "edited-receipt":
            path = receipt
        path.write_bytes(path.read_bytes() + b" ")
    report = ledger.usage(sstore)
    assert report["corrections"] == {"status": "incomplete", "applied_corrections": None,
                                     "estimated_tokens_per_correction": None}
    assert report["weeks"] and "private-statement-canary" not in json.dumps(report)


def test_direct_and_historical_requests_are_outside_the_average(sstore, src, at_terminal, monkeypatch):
    from test_retract import retract_and_apply

    # One measured pass, with neither correction coming from it.
    direct = sstore.capture(basic_input()).id
    curate.curate(sstore, "rot")
    retract_and_apply(sstore, direct, "withdrawn")
    _, run, _, decision = review_retraction(sstore, src)
    review.apply(sstore, run, decision["review_sha256"])
    assert ledger.usage(sstore)["corrections"]["applied_corrections"] == 1
    receipts, problems = sstore.counted_receipts()
    historical, = [r for _, r in receipts if r["kind"] == "pass" and r["run"] == run]
    historical.pop("estimated_input_tokens")
    monkeypatch.setattr(sstore, "counted_receipts", lambda: (receipts, problems))
    report = ledger.usage(sstore)
    assert report["unmeasured_passes"] == 1
    assert report["corrections"]["applied_corrections"] == 0
    assert report["corrections"]["estimated_tokens_per_correction"] is None
    # The missing origin of a counted curator apply cannot be attributed.
    receipts[:] = [(p, r) for p, r in receipts if r is not historical]
    assert ledger.usage(sstore)["corrections"]["status"] == "incomplete"
