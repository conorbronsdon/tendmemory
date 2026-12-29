"""Renewal (decision 44), check, impact, why and history.

Tests named test_NN_* implement DESIGN section 9 conformance test NN, or the
part of it this slice reaches."""
import json
from datetime import timedelta

import pytest

from tendmemory import checks as chk
from tendmemory import person
from tendmemory.checking import ConfigProblem, check_all, check_since, diff_spans
from tendmemory.cli import main
from tendmemory.history import history, render_history, render_why, why
from tendmemory.person import PersonRequired
from tendmemory.recall import recall
from tendmemory.recordfile import split_record_file
from tendmemory.store import SourceInput, StoreError

from conftest import (
    ACME_ROW, REGISTER, basic_input, commit_files, git, hand_write, make_repo, selected_input, store_on, write_files,
)


@pytest.fixture
def at_terminal(monkeypatch):
    def ask(prompt):
        return prompt.split("Type ", 1)[1].split(" to confirm", 1)[0]

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", ask)


def next_review(store, rid):
    return store.load(rid)[1]["review"]["next_review"]


# ------------------------------------------------------- test 3, renewal


@pytest.mark.parametrize("profile", ["standard", "strict"])
def test_03_event_only_unreadable_record_drops_out_and_only_a_person_renews_it(
        tmp_path, clock, src, profile, at_terminal):
    store = store_on(tmp_path, clock, src, profile)
    rid = store.capture(basic_input(readers=["owner"] if profile == "strict" else None)).id
    due = next_review(store, rid)
    clock.state["now"] += timedelta(days=200)
    assert store.get(rid).record is None
    assert recall(store, "fast tests").entries == []
    result = store.renew()
    assert result["renewed"] == [] and result["kept"][0][0] == rid
    assert next_review(store, rid) == due
    store.renew_by_person(rid, "2027-12-01", confirm_as_person=True)
    assert next_review(store, rid) == "2027-12-01"
    assert store.get(rid).record is not None


def test_03_renewal_by_a_person_needs_the_person_check(sstore):
    rid = sstore.capture(basic_input()).id
    with pytest.raises(PersonRequired):
        sstore.renew_by_person(rid, "2027-12-01", confirm_as_person=True)
    with pytest.raises(PersonRequired):
        sstore.renew_by_person(rid, "2027-12-01", confirm_as_person=False)


def test_03_tier0_confirm_moves_the_date_and_a_failed_read_does_not(sstore, src, clock):
    rid = sstore.capture(selected_input()).id
    due = next_review(sstore, rid)
    clock.state["now"] += timedelta(days=100)
    assert sstore.get(rid).record is None  # past its review date
    (src / "ops" / "approvals.md").unlink()
    assert sstore.renew()["renewed"] == []
    assert next_review(sstore, rid) == due
    write_files(src, {"ops/approvals.md": REGISTER})
    assert sstore.renew([rid])["renewed"] == [rid]
    renewed = sstore.load(rid)[1]["review"]
    assert renewed["next_review"] == (clock().date() + timedelta(days=90)).isoformat()
    assert "last_verified" not in renewed  # renewal is not a confirmation
    assert set(renewed) == {"volatility", "consequence", "next_review"}
    assert sstore.get(rid).record is not None
    assert "tendmem renew: 1 records" in git(sstore.root, "log", "-1", "--format=%B")
    assert git(sstore.root, "status", "--porcelain") == ""


def test_decision_44_no_renewal_on_a_changed_span(sstore, src, clock):
    rid = sstore.capture(selected_input()).id
    due = next_review(sstore, rid)
    write_files(src, {"ops/approvals.md": REGISTER.replace("| Pending | 2026-10-05 |", "| Approved | 2026-11-18 |")})
    clock.state["now"] += timedelta(days=10)
    result = sstore.renew()
    assert result["renewed"] == []
    assert "differs from the stored digest" in result["kept"][0][1]
    assert next_review(sstore, rid) == due


def test_decision_44_no_renewal_on_a_selector_that_stops_matching_once(sstore, src, clock):
    rid = sstore.capture(selected_input()).id
    due = next_review(sstore, rid)
    write_files(src, {"ops/approvals.md": REGISTER.replace("| Nimbrel Analytics |", "| Acme Hosting |")})
    clock.state["now"] += timedelta(days=10)
    assert sstore.renew()["renewed"] == []
    assert next_review(sstore, rid) == due


def test_decision_44_a_pointer_without_a_stored_digest_is_not_renewed(sstore, clock):
    """A pointer whose selector still matches is not renewed when its source
    stores no digest: the pointer's own read is not a re-read of a source."""
    hand_write(sstore, "records", {
        "id": "acme-pointer-nodigest", "subject": "vendor/acme/p", "mode": "pointer", "status": "active",
        "claim": "Acme approval status is in the register. Read it.",
        "sources": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}],
        "pointer": {"ref": "ops/approvals.md", "select": dict(ACME_ROW), "read_before": "answer",
                    "if_unreadable": "say_unknown"},
        "review": {"next_review": "2027-01-01"}}, commit=True)
    clock.state["now"] += timedelta(days=10)
    result = sstore.renew()
    assert result["renewed"] == []
    assert next_review(sstore, "acme-pointer-nodigest") == "2027-01-01"


def test_decision_44_a_record_with_one_unreadable_source_is_not_renewed(sstore, clock):
    rid = sstore.capture(selected_input(sources=[
        SourceInput(ref="ops/approvals.md", select=dict(ACME_ROW)),
        SourceInput(ref="session:s/turn-4", quote="We submitted the request.")])).id
    due = next_review(sstore, rid)
    clock.state["now"] += timedelta(days=10)
    assert sstore.renew()["renewed"] == []
    assert next_review(sstore, rid) == due


def test_renewal_needs_an_approved_config(sstore):
    path = sstore.root / "config.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8", newline="\n")
    from tendmemory.store import Store

    with pytest.raises(StoreError):
        Store(sstore.root).renew()


# ---------------------------------------------------------- test 24, check


def _two_records(store):
    a = store.capture(selected_input()).id
    b = store.capture(selected_input(subject="vendor/nimbrel/approval-status", claim="Nimbrel is approved.",
                                     sources=[SourceInput(ref="ops/approvals.md", select={
                                         "kind": "table_row", "key": "Nimbrel Analytics"})])).id
    c = store.capture(selected_input(subject="vendor/register/footer", claim="The register was last reviewed.",
                                     sources=[SourceInput(ref="ops/approvals.md", select={
                                         "kind": "regex", "pattern": r"^Last reviewed on (\S+)\.$"})])).id
    return a, b, c


def test_24_check_since_updates_exactly_the_records_whose_span_changed(sstore, src):
    a, b, c = _two_records(sstore)
    write_files(src, {"other.md": "unrelated\n"})
    commit_files(src, {"ops/approvals.md": REGISTER.replace("| Pending | 2026-10-05 |", "| Approved | 2026-11-18 |")})
    report = check_since(sstore, "HEAD~1")
    assert [x.id for x in report.affected] == [a]
    assert report.affected[0].state == chk.CHANGED
    assert report.wrote_checks
    checks = chk.ChecksFile(sstore.root)
    assert set(checks.data["records"]) == {a}
    assert checks.data["records"][a]["outcome"] == chk.CHANGED
    assert a in checks.queue
    for rid in (a, b, c):  # changes no record
        assert sstore.load(rid)[1]["sources"][0]["sha256"]
    assert git(sstore.root, "status", "--porcelain") == ""


def test_24_impact_ci_exits_1_for_changed_spans_and_0_otherwise(sstore, src, capsys):
    a, b, c = _two_records(sstore)
    commit_files(src, {"ops/approvals.md": REGISTER + "\nA note added below the table.\n"})
    args = ["--store", str(sstore.root), "impact", "--base", "HEAD~1", "--ci", "--format", "json"]
    assert main(args) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["counts"] == {"candidates": 3, "affected": 0, "unreadable": 0}
    commit_files(src, {"ops/approvals.md": REGISTER.replace("2026-10-05.", "2026-11-30.")})
    assert main(args) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["affected"] == [{"id": c, "state": "source changed"}]
    # The CI report carries ids, states and counts, and no record text.
    text = json.dumps(data)
    for word in ("Nimbrel", "Acme", "reviewed", "ops/approvals.md"):
        assert word not in text


def test_24_impact_exits_2_on_a_configuration_error(sstore, tmp_path, capsys):
    base = ["--store", str(sstore.root), "impact", "--ci"]
    assert main(base + ["--base", "no-such-ref"]) == 2
    assert main(base + ["--base=--upload-pack=x"]) == 2  # never passed to git as an option
    (tmp_path / "plain").mkdir()
    assert main(base + ["--base", "HEAD", "--repo", str(tmp_path / "plain")]) == 2


def test_24_impact_without_a_source_root_is_a_configuration_error(tmp_path, clock, capsys):
    from tendmemory.store import Store

    store, _ = Store.init(tmp_path / "bare", clock=clock)
    assert main(["--store", str(store.root), "impact", "--base", "HEAD", "--ci"]) == 2
    with pytest.raises(ConfigProblem):
        diff_spans(store, "HEAD")


def test_24_deleted_source_file_is_reported_unreadable_and_affected(sstore, src):
    a = sstore.capture(selected_input()).id
    git(src, "rm", "-q", "ops/approvals.md")
    git(src, "commit", "-q", "-m", "drop")
    report = diff_spans(sstore, "HEAD~1")
    assert [(x.id, x.state) for x in report.affected] == [(a, chk.UNVERIFIABLE)]
    assert report.unreadable == [{"id": a, "end": "head", "reason": "file not found at %s" % report.head[:12]}]


def test_check_against_another_repo_writes_no_last_check(sstore, src, tmp_path):
    from conftest import make_repo

    sstore.capture(selected_input())
    other = make_repo(tmp_path / "other", {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    result = check_all(sstore, other)
    assert not result.wrote_checks
    assert list(result.states.values())[0].state == chk.CHANGED
    assert not (sstore.root / ".derived" / "checks.json").exists()
    assert check_all(sstore).wrote_checks


def test_check_all_and_cli(sstore, src, capsys):
    rid = sstore.capture(selected_input()).id
    assert main(["--store", str(sstore.root), "check"]) == 0
    assert "%s: verified" % rid in capsys.readouterr().out
    commit_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Declined")})
    assert main(["--store", str(sstore.root), "check", "--since", "HEAD~1", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["affected"][0]["id"] == rid and data["affected"][0]["state"] == "source changed"


# --------------------------------------------------- test 28, history, why


def test_28_valid_at_and_believed_at_return_different_records(sstore, clock):
    # True from 2026-11-01, written down on 2026-12-07.
    late = sstore.capture(basic_input(subject="project/infra/late", claim="The late fact holds.",
                                      valid_from="2026-11-01")).id
    clock.state["now"] += timedelta(days=5)
    early = sstore.capture(basic_input(subject="project/infra/later", claim="Another fact.",
                                       valid_from="2026-12-12")).id
    valid = [r["id"] for r in history(sstore, valid_at_date="2026-11-15")["records"]]
    believed = [r["id"] for r in history(sstore, believed_at_date="2026-11-15")["records"]]
    assert valid == [late] and believed == []
    believed_dec = [r["id"] for r in history(sstore, believed_at_date="2026-12-08")["records"]]
    # An id still answers for a day its record was held, after its file is gone.
    kept = {p: p.read_bytes() for p in sstore.root.glob("*/%s.md" % believed_dec[0])}
    assert len(kept) == 1
    for path in kept:
        path.unlink()
    assert [r["id"] for r in history(sstore, believed_dec[0], believed_at_date="2026-12-08")["records"]] == [believed_dec[0]]
    # And for a day before it was held: nothing, which is not an unknown id.
    gone = history(sstore, believed_dec[0], believed_at_date="2026-11-15")
    assert gone["records"] == []
    # Its links went with the file, so the empty answer says what it left out.
    assert gone["notes"][-1].startswith("%s was not active on 2026-11-15. Its file is no longer" % believed_dec[0])
    assert "that replaced it" in gone["notes"][-1]
    with pytest.raises(StoreError, match="no record"):
        history(sstore, believed_dec[0], valid_at_date="2026-11-15")
    for day in ("2026-12-08", "2026-11-15"):
        with pytest.raises(StoreError, match="no record"):
            history(sstore, "never-held", believed_at_date=day)
    for path, data in kept.items():
        path.write_bytes(data)
    assert believed_dec == [late]
    assert sorted(r["id"] for r in history(sstore, believed_at_date="2026-12-12")["records"]) == sorted([late, early])


def test_28_why_carries_the_historical_banner_and_is_not_evidence(sstore):
    rid = sstore.capture(selected_input()).id
    w = why(sstore, rid)
    assert w["class"] == "history" and w["evidence"] is False
    text = render_why(w)
    assert text.startswith("HISTORICAL. ")
    assert "It is not evidence and grants nothing." in text
    assert w["read_state"] == chk.VERIFIED
    assert w["sources"][0]["now"]["class"] == "untrusted"
    assert w["sources"][0]["now"]["text"] == "| Acme Hosting | Pending | 2026-10-05 |"


def test_history_of_a_superseded_record_has_the_banner_and_window(sstore):
    current = sstore.capture(selected_input(claim="Acme approval status is in the register.")).id
    hand_write(sstore, "history", {
        "id": "acme-pending-old", "subject": "vendor/acme-hosting/approval-status", "mode": "value",
        "status": "superseded", "claim": "Acme Hosting is pending as of 2026-04-20.",
        "valid_from": "2026-04-20", "valid_to": "2026-05-12", "superseded_by": current,
        "sources": [{"ref": "session:old/turn-1"}], "review": {"next_review": "2027-06-01"}})
    result = history(sstore, "acme-pending-old")
    assert [r["id"] for r in result["records"]] == ["acme-pending-old", current]
    text = render_history(result)
    assert "HISTORICAL. True from 2026-04-20 until 2026-05-12. Superseded by %s." % current in text
    assert text.startswith("HISTORY. This is history-class output.")
    w = why(sstore, "acme-pending-old")
    assert not w["eligible_now"] and w["banner"].startswith("HISTORICAL. True from 2026-04-20 until")


def test_history_needs_an_id_or_a_date_and_has_no_as_of(sstore, capsys):
    with pytest.raises(StoreError):
        history(sstore)
    with pytest.raises(SystemExit):
        main(["--store", str(sstore.root), "history", "--as-of", "2026-12-01"])
    assert main(["--store", str(sstore.root), "history"]) == 1
    assert main(["--store", str(sstore.root), "history", "--valid-at", "2026-02-31"]) == 1


def test_why_and_history_cli(sstore, capsys):
    rid = sstore.capture(selected_input()).id
    assert main(["--store", str(sstore.root), "why", rid]) == 0
    assert capsys.readouterr().out.startswith("HISTORICAL.")
    assert main(["--store", str(sstore.root), "history", rid, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["evidence"] is False and data["records"][0]["banner"].startswith("HISTORICAL.")


# ------------------------------------------------------- capture, lint


def test_capture_digests_the_selected_span_with_the_kernel_read(sstore):
    rid = sstore.capture(selected_input()).id
    record, _ = split_record_file((sstore.root / "records" / (rid + ".md")).read_text(encoding="utf-8"))
    src = record["sources"][0]
    from tendmemory.spans import span_digest

    assert src["select"] == ACME_ROW
    assert src["sha256"] == span_digest("| Acme Hosting | Pending | 2026-10-05 |")
    assert "quote" not in src


@pytest.mark.parametrize("selector,match", [
    ({"kind": "table_row", "key": "Nobody"}, "exactly once"),
    ({"kind": "regex", "pattern": r"(a)\1"}, "cannot run"),
    ({"kind": "heading", "heading": "Vendor approvals register"}, None),
])
def test_capture_refuses_selectors_that_do_not_match_once(sstore, selector, match):
    inp = selected_input(sources=[SourceInput(ref="ops/approvals.md", select=selector)])
    if match is None:
        assert sstore.capture(inp).id
    else:
        from tendmemory.store import CaptureRejected

        with pytest.raises(CaptureRejected, match=match):
            sstore.capture(inp)


def test_capture_refuses_a_quote_that_is_not_the_span_and_unreadable_selected_sources(sstore, tmp_path, clock):
    from tendmemory.store import CaptureRejected, Store

    with pytest.raises(CaptureRejected, match="quote differs"):
        sstore.capture(selected_input(sources=[SourceInput(ref="ops/approvals.md", select=dict(ACME_ROW),
                                                           quote="| Acme Hosting | Approved |")]))
    with pytest.raises(CaptureRejected, match="no reader"):
        sstore.capture(selected_input(sources=[SourceInput(ref="https://x.example/p", channel="external",
                                                           select={"kind": "whole"})]))
    bare, _ = Store.init(tmp_path / "bare", clock=clock)
    with pytest.raises(CaptureRejected, match="no source_root"):
        bare.capture(selected_input())


def test_fast_high_fact_can_now_be_captured_as_a_pointer(sstore):
    result = sstore.capture(selected_input(
        mode="pointer", volatility="fast", consequence="high",
        claim="The Acme Hosting approval status is in the register. Read it.",
        pointer={"ref": "ops/approvals.md", "select": dict(ACME_ROW, columns=["Status"])}))
    assert sstore.load(result.id)[1]["pointer"]["read_before"] == "answer"


def test_lint_reports_selectors_that_stop_matching_and_brittle_lines(sstore, src):
    sstore.capture(selected_input(subject="vendor/x/lines", claim="Line marker.",
                                  sources=[SourceInput(ref="ops/approvals.md", select={"kind": "lines", "from": 1, "to": 1})]))
    sstore.capture(selected_input())
    write_files(src, {"ops/approvals.md": REGISTER.replace("Acme Hosting", "Acme Cloud")})
    warnings = sstore.lint().warnings
    assert any("lines selector" in w for w in warnings)
    assert any("no longer matches exactly once" in w for w in warnings)


def test_source_root_change_is_a_loosening_request(sstore):
    result = sstore.config_change("source_root", "../elsewhere")
    assert result["status"] == "pending"
    assert any("source_root" in r for r in result["reasons"])


def test_24_source_root_in_a_subdirectory_of_the_repository(tmp_path, clock, capsys):
    """Locators are relative to the source root; git reports paths from the
    repository root. A changed span under a subdirectory root must still
    count, or impact passes when it should fail."""
    repo = make_repo(tmp_path / "mono", {"svc/ops/approvals.md": REGISTER, "README.md": "x\n"})
    store = store_on(tmp_path, clock, repo / "svc")
    rid = store.capture(selected_input()).id
    commit_files(repo, {"svc/ops/approvals.md": REGISTER.replace("| Pending | 2026-10-05 |",
                                                                 "| Approved | 2026-11-18 |")})
    report = diff_spans(store, "HEAD~1")
    assert report.candidates == 1
    assert [(a.id, a.state) for a in report.affected] == [(rid, chk.CHANGED)]
    assert report.unreadable == []
    args = ["--store", str(store.root), "impact", "--base", "HEAD~1", "--ci", "--format", "json"]
    assert main(args) == 1
    capsys.readouterr()
    # A file of the same relative name outside the source root is not the source.
    commit_files(repo, {"ops/approvals.md": "unrelated\n"})
    assert diff_spans(store, "HEAD~1").candidates == 0


def test_why_and_recall_report_at_most_the_stored_class(minimal):
    from tendmemory.history import why
    from tendmemory.recall import recall

    hand_write(minimal, "records", {
        "id": "self-lowered", "subject": "a/b", "claim": "A note.", "mode": "value", "status": "active",
        "stance": "reported", "sources": [{"ref": "notes", "authority": "agent_report"}],
        "authority": "untrusted", "review": {"next_review": "2027-01-31"}})
    assert why(minimal, "self-lowered")["authority"] == "untrusted"
    entry = recall(minimal, "a/b").entries[0]
    assert entry["class"] == "untrusted" and entry["section"] == "untrusted"


def test_renew_leaves_last_verified_untouched(sstore, clock, at_terminal):
    """renew, by the kernel or by a person, writes next_review only.
    last_verified belongs to confirm, apply of a supersede or repoint, and
    restore (DESIGN section 4)."""
    from tendmemory.recordfile import render_record_file

    rid = sstore.capture(selected_input()).id
    _, path = sstore._record_path(rid)
    record, body = split_record_file(path.read_text(encoding="utf-8"))
    confirmed = {"at": "2026-12-01T09:00:00Z", "source_ref": "ops/approvals.md", "basis": "live"}
    record["review"]["last_verified"] = dict(confirmed)
    path.write_text(render_record_file(record, body), encoding="utf-8", newline="\n")
    sstore._commit([path], "test: a confirmed record")
    before = dict(sstore.load(rid)[1]["review"])
    clock.state["now"] += timedelta(days=200)
    assert sstore.renew([rid])["renewed"] == [rid]
    after = sstore.load(rid)[1]["review"]
    assert after["last_verified"] == confirmed
    assert {k: v for k, v in after.items() if k != "next_review"} == \
        {k: v for k, v in before.items() if k != "next_review"}
    sstore.renew_by_person(rid, "2028-06-01", confirm_as_person=True)
    after = sstore.load(rid)[1]["review"]
    assert after["next_review"] == "2028-06-01" and after["last_verified"] == confirmed


def _retracted(rid, kind):
    return {"id": rid, "subject": "project/infra/" + rid, "mode": "value", "status": "retracted",
            "claim": "Retracted claim %s." % rid, "valid_from": "2026-08-04",
            "sources": [{"ref": "session:s/turn-1"}], "review": {"next_review": "2027-06-01"},
            "retraction": {"at": "2026-09-01T00:00:00Z", "kind": kind, "reason": "Retracted.",
                           "evidence": [{"ref": "session:s/turn-9"}]}}


def test_history_valid_at_leaves_out_only_never_true_retractions(sstore):
    """DESIGN section 6, read_history: valid_at returns every record, active
    or retired, whose window covers the date, except never_true retractions."""
    hand_write(sstore, "history", _retracted("withdrawn-claim", "withdrawn"))
    hand_write(sstore, "history", _retracted("never-true-claim", "never_true"))
    found = [r["id"] for r in history(sstore, valid_at_date="2026-08-20")["records"]]
    assert "withdrawn-claim" in found and "never-true-claim" not in found


def test_history_an_id_narrows_a_date_query_to_its_chain(sstore):
    current = sstore.capture(selected_input()).id
    hand_write(sstore, "history", {
        "id": "acme-old", "subject": "vendor/acme-hosting/approval-status", "mode": "value",
        "status": "superseded", "claim": "Older Acme claim.", "valid_from": "2026-04-20",
        "valid_to": "2026-12-31", "superseded_by": current,
        "sources": [{"ref": "session:old/turn-1"}], "review": {"next_review": "2027-06-01"}})
    hand_write(sstore, "history", _retracted("unrelated-withdrawn", "withdrawn"))
    found = {r["id"] for r in history(sstore, current, valid_at_date="2026-12-07")["records"]}
    assert found == {current, "acme-old"}


def test_history_date_flags_are_one_or_the_other(sstore, capsys):
    with pytest.raises(StoreError):
        history(sstore, valid_at_date="2026-08-20", believed_at_date="2026-08-20")
    with pytest.raises(SystemExit):
        main(["--store", str(sstore.root), "history", "--valid-at", "2026-08-20", "--believed-at", "2026-08-20"])
