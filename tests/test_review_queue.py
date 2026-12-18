"""Cross-run triage exposes counts, never record or decision content."""
import json

import pytest

from conftest import basic_input
from tendmemory import cli, curate, reader, review, review_queue, sidecar_capture, status
from test_apply import accepted_supersede, at_terminal, mstore  # noqa: F401 - fixtures
from test_follow_up import stale
from test_slice_c_fixes3 import change_validity, contradiction, two_rules
from test_status import tree


def args(store, *flags):
    return ["--store", str(store.root), "review", "--queue", *flags]


def withdrawal(store):
    rid = store.capture(basic_input(id="private-record")).id
    run = curate.retract(store, rid, "withdrawn", reason="Project Orion is paused.").run
    return rid, run


def accept(store, run):
    return review.decide(store, run, accept=["retract-001"], statements={"retract-001": "Private statement."},
                         confirm_as_person=True)


def test_empty_and_closed_queues(mstore, at_terminal, capsys):
    assert cli.main(args(mstore)) == 0
    assert "queue is clear" in capsys.readouterr().out
    _, run = withdrawal(mstore)
    review.decide(mstore, run, reject=["retract-001"], confirm_as_person=True)
    data = review_queue.overview(mstore)
    assert not data["runs"] and not data["partial"] and not any(data["counts"].values())


def test_decision_and_apply_are_distinct_and_no_content_is_printed(mstore, at_terminal, capsys):
    rid, run = withdrawal(mstore)
    data = review_queue.overview(mstore)
    assert data["runs"] == [{"run": run, "counts": {"proposals": 1}, "commands": ["tendmem review " + run]}]
    assert status.overview(mstore)["pending"]["reviews"] == 1
    out = accept(mstore, run)
    assert cli.main(args(mstore, "--format", "json")) == 0
    output = capsys.readouterr().out
    data = json.loads(output)
    assert data["runs"][0]["counts"] == {"awaiting_apply": 1}
    summary = status.overview(mstore)
    assert not summary["pending"]["reviews"]
    assert any(row["command"] == "tendmem review --queue" for row in summary["attention"])
    assert cli.main(["--store", str(mstore.root), "status", "--fail-on-attention"]) == 1
    assert "accepted without an apply" in capsys.readouterr().out
    for content in (rid, "retract-001", "Orion", "statement", out["review_sha256"], "--confirm", "make test"):
        assert content not in output + review_queue.render(data)
    review.apply(mstore, run, out["review_sha256"])
    assert not review_queue.overview(mstore)["runs"]
    assert not status.overview(mstore)["attention"]


def test_separate_rechecks_and_escalation_without_source_or_sidecar_reads(mstore, monkeypatch, at_terminal):
    a, b = two_rules(mstore)
    run, item = contradiction(mstore, a, b)
    assert review_queue.overview(mstore)["counts"]["open_flags"] == 1
    change_validity(mstore, a)
    assert review_queue.overview(mstore)["runs"][0]["counts"] == {"needs_recheck": 1}
    for _ in range(2):
        curate.curate(mstore, "contradiction", proposals=[])
    with monkeypatch.context() as m:
        m.setattr(reader.SourceRoot, "read", lambda *a, **kw: pytest.fail("opened a source"))
        m.setattr(sidecar_capture, "hydrate", lambda *a, **kw: pytest.fail("opened a sidecar"))
        before = tree(mstore)
        data = review_queue.overview(mstore)
        assert tree(mstore) == before
        assert data["runs"][0]["counts"] == {"recheck_escalated": 1}
        assert a not in json.dumps(data) and b not in json.dumps(data)
        assert "Following one" not in review_queue.render(data)
        assert status.overview(mstore)["pending"]["reviews"] == 1
    review.decide(mstore, run, acknowledge=[item["id"]], confirm_as_person=True)
    assert not review_queue.overview(mstore)["runs"]


def test_stale_outcome_returns_to_review(mstore, src, at_terminal):
    rid, run, iid, decision = stale(mstore, src)
    data = review_queue.overview(mstore)
    assert data["runs"] == [{"run": run, "counts": {"proposals": 1, "stale": 1},
                             "commands": ["tendmem review " + run, "tendmem review " + run + " --outcomes"]}]
    assert not data["partial"] and status.overview(mstore)["pending"]["reviews"] == 1
    summary = status.overview(mstore)
    assert any(row["reason"] == "stale or refused at apply" for row in summary["attention"])
    for content in (rid, iid, "Acme", "approvals.md", decision["review_sha256"]):
        assert content not in json.dumps(data) + review_queue.render(data)


def test_refused_apply_and_open_flag_do_not_merge(mstore, src, at_terminal):
    rid, run, sid, out = accepted_supersede(mstore, src)
    mstore.renew_by_person(rid, "2027-06-01", confirm_as_person=True)
    assert review.apply(mstore, run, out["review_sha256"]).refused
    data = review_queue.overview(mstore)
    assert data["runs"][0]["counts"] == {"proposals": 1, "open_flags": 1, "refused": 1}
    assert data["runs"][0]["commands"] == ["tendmem review " + run, "tendmem review " + run + " --outcomes"]
    assert not data["partial"]


@pytest.mark.parametrize("delete", [True, False])
def test_incomplete_receipts_never_imply_safe_replay(mstore, at_terminal, delete, capsys):
    _, run = withdrawal(mstore)
    decision = accept(mstore, run)
    review.apply(mstore, run, decision["review_sha256"])
    receipt, = (mstore.root / "receipts").glob("*-apply.json")
    if delete:
        receipt.unlink()
    else:
        receipt.write_text("private material", encoding="utf-8")
    assert cli.main(args(mstore, "--format", "json")) == cli.EXIT_PARTIAL
    output = capsys.readouterr().out
    data = json.loads(output)
    assert data["partial"] and data["unverified_receipts"] == 1
    assert data["runs"][0]["counts"] == {"unknown_outcome": 1}
    assert not data["runs"][0]["commands"] and "private material" not in output
    assert "tendmem doctor" in review_queue.render(data)
    summary = status.overview(mstore)
    assert any(row["reason"] == "unknown apply outcomes" for row in summary["attention"])
    assert "private material" not in json.dumps(summary)
    assert not summary["pending"]["reviews"]


def test_missing_decision_is_not_an_undecided_proposal(mstore, at_terminal):
    _, run = withdrawal(mstore)
    accept(mstore, run)["path"].unlink()
    data = review_queue.overview(mstore)
    assert data["partial"] and data["skipped_runs"] == 1
    assert not data["runs"] and run not in json.dumps(data)
    summary = status.overview(mstore)
    assert summary["unreadable"]["runs"] == 1
    assert not summary["pending"]["reviews"] and run not in json.dumps(summary)
    assert summary["attention"]


def test_malformed_run_skipped_without_disclosing_stored_identifiers(mstore, capsys):
    _, run = withdrawal(mstore)
    good, _ = contradiction(mstore, *two_rules(mstore))
    path = mstore.root / "proposals" / run / "proposals.json"
    path.write_text("private failure", encoding="utf-8")
    assert cli.main(args(mstore)) == cli.EXIT_PARTIAL
    text = capsys.readouterr().out
    assert "Partial review queue" in text and good in text
    assert "private failure" not in text and run not in text
    assert review_queue.overview(mstore)["skipped_runs"] == 1


def test_queue_never_records_decisions_or_accepts_run_arguments(mstore, at_terminal):
    _, run = withdrawal(mstore)
    before = tree(mstore)
    for flags in [[run], ["--format", "diff"], ["--format", "html"], ["--accept", "retract-001"],
                  ["--reject", "retract-001"], ["--acknowledge", "rot-001"], ["--resolve", "flag-001=confirm"],
                  ["--confirm-as-person"], ["--outcomes"], ["--follow-up", "rot-001"]]:
        assert cli.main(args(mstore, *flags)) == cli.EXIT_REFUSED
    assert cli.main(["--store", str(mstore.root), "review"]) == cli.EXIT_REFUSED
    assert tree(mstore) == before


def test_resolution_awaits_apply_as_one_action_and_never_reopens_a_flag(mstore, at_terminal):
    a, b = two_rules(mstore)
    run, item = contradiction(mstore, a, b)
    out = review.decide(mstore, run, resolve={item["id"]: "retract:never_true@" + b},
                        statements={item["id"]: "This rule was incorrect."}, confirm_as_person=True)
    assert review_queue.overview(mstore)["runs"][0]["counts"] == {"awaiting_apply": 1}
    review.apply(mstore, run, out["review_sha256"])
    assert not review_queue.overview(mstore)["runs"]


def test_counted_but_inconsistent_apply_is_unknown_not_checked_refusal(mstore, at_terminal, monkeypatch):
    _, run = withdrawal(mstore)
    out = accept(mstore, run)
    review.apply(mstore, run, out["review_sha256"])
    counted, problems = mstore.counted_receipts()
    for _, receipt in counted:
        if receipt["kind"] == "apply":
            receipt["review_sha256"] = "0" * 64
    monkeypatch.setattr(mstore, "counted_receipts", lambda: (counted, problems))
    data = review_queue.overview(mstore)
    assert data["partial"] and data["unverified_applies"] == 1 and not data["skipped_runs"]
    assert data["runs"][0]["counts"] == {"unknown_outcome": 1}


def test_skip_linked_runs_and_unsafe_names_without_echo(mstore, tmp_path):
    _, run = withdrawal(mstore)
    base = mstore.root / "proposals"
    (base / "not-a-command").mkdir()
    migrated = base / "20261207T123456Z-migrate-abcdef"
    migrated.mkdir()
    run_dir = base / run
    outside = tmp_path / "outside"
    run_dir.rename(outside)
    try:
        run_dir.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    data = review_queue.overview(mstore)
    assert data["partial"] and data["skipped_runs"] == 2 and not data["runs"]
    assert run not in json.dumps(data) and "not-a-command" not in json.dumps(data)


def test_decisions_cannot_change_after_review_without_invalidating_queue(mstore, at_terminal):
    _, run = withdrawal(mstore)
    path = accept(mstore, run)["path"]
    path.write_bytes(path.read_bytes().replace(b"Private statement.", b"A different statement."))
    data = review_queue.overview(mstore)
    assert data["partial"] and data["skipped_runs"] == 1 and not data["runs"]
    assert "different statement" not in json.dumps(data)


def test_queue_refuses_an_unfinished_restore(mstore, monkeypatch):
    from tendmemory.store import StoreError
    monkeypatch.setattr(mstore, "_unfinished_restore", lambda: "restore in progress")
    with pytest.raises(StoreError, match="restore"):
        review_queue.overview(mstore)
