"""The optional pattern curator: recurring friction proposes one `add`, which
goes through the same gate, review and separate apply as every proposal."""
import json
from pathlib import Path

import pytest

from conftest import basic_input, commit_files, git
from tendmemory import curate, gate, pattern, review
from tendmemory import proposals as proposals_module
from tendmemory.cli import main
from tendmemory.proposals import ProposalError, load_run, record_digest, rejections
from tendmemory.store import StoreError
from test_curate import records_snapshot
from test_apply import at_terminal  # noqa: F401 - fixture

CASES = json.loads((Path(__file__).parents[1] / "eval/pattern-cases.json").read_text(encoding="utf-8"))["cases"]
NOTES = CASES[0]["notes"]
SUBJECT = "project/infra/tests/pre-commit-suite"
CLAIM = "Run make test-fast before each commit, not the full suite."


@pytest.fixture
def pstore(sstore, src, at_terminal):
    sstore.config_change("curators.pattern", "on")
    commit_files(src, NOTES)
    return sstore


def heading(ref, name="Correction"):
    return {"ref": ref, "select": {"kind": "heading", "heading": name}}


def add(subject=SUBJECT, claim=CLAIM, evidence=None, **extra):
    return {"action": "add", "record": {"subject": subject, "claim": claim},
            "reasoning": "The same correction appears in two separate sessions.",
            "evidence": evidence if evidence is not None else [heading("notes/session-a.md"),
                                                               heading("notes/session-b.md")], **extra}


def accept_and_apply(store, run, iid="pattern-001"):
    decision = review.decide(store, run, accept=[iid], confirm_as_person=True)
    return review.apply(store, run, decision["review_sha256"])


# ------------------------------------------------------------ toggles and plan


def test_off_by_default_and_toggled_apart_from_the_other_curators(sstore):
    with pytest.raises(StoreError, match="curators.pattern"):
        curate.plan(sstore, "pattern")
    sstore.config_change("curators.lineage", "on")
    with pytest.raises(StoreError, match="curators.pattern"):
        curate.curate(sstore, "pattern", proposals=[])
    sstore.config_change("curators.pattern", "on")
    assert sstore.config["curators"] == {"contradiction": False, "pattern": True, "lineage": True}


def test_plan_lists_known_subjects_and_claims_and_nothing_else(pstore, capsys):
    pstore.capture(basic_input(id="known", body="not-for-the-pass"))
    head = records_snapshot(pstore)
    assert main(["--store", str(pstore.root), "curate", "pattern", "--plan"]) == 0
    text = capsys.readouterr().out
    plan = json.loads(text)
    assert plan["curator"] == "pattern" and plan["reads"] == 0
    assert [e["record"] for e in plan["selection"]] == [{
        "id": "known", "subject": "project/infra/tests/fast-command", "type": "semantic",
        "claim": "Run the quick test suite with make test-fast."}]
    for field in ("not-for-the-pass", "session:", "invalidated_if"):
        assert field not in text
    assert records_snapshot(pstore) == head


def test_plan_stays_inside_the_record_and_token_caps(pstore):
    for n in range(3):
        pstore.capture(basic_input(id="known-%d" % n, subject="project/known/%d" % n))
    pstore.config_change("curation.records", "2")
    plan = curate.plan(pstore, "pattern")
    assert len(plan["selection"]) == 2 and len(plan["not_reached"]) == 1
    assert not curate.plan(pstore, "pattern", budget_tokens=0)["selection"]


# ------------------------------------------------------------ the eval cases


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_scripted_pattern_eval(sstore, src, case):
    sstore.config_change("curators.pattern", "on")
    commit_files(src, case["notes"])
    before = records_snapshot(sstore)
    run = curate.curate(sstore, "pattern", proposals=case["scripted_response"], model="scripted")
    saved = load_run(sstore, run.run)
    # A control's scripted add must be refused by the gate, not kept.
    assert len(saved["rejected"]) == len(case["scripted_response"]) - len(case["expected"])
    # ...and refused for the reason the control exists to test.
    reason = {"no-friction": "different files"}.get(case["name"])
    assert all(reason in " ".join(r["reasons"]) for r in saved["rejected"]) if reason else not saved["rejected"]
    assert [item["action"] for item in saved["items"]] == case["expected"]
    assert records_snapshot(sstore) == before


@pytest.mark.parametrize("typed", [False, True])
def test_an_accepted_add_is_written_by_apply_from_verified_spans_only(pstore, capsys, typed):
    proposal = add(confidence="high")
    if typed:
        proposal["record"]["type"] = "semantic"
    run = curate.curate(pstore, "pattern", proposals=[proposal], model="scripted")
    [item] = run.items
    assert item["id"] == "pattern-001" and item["review_tier"] == 2 and item["origin"] == "runtime"
    assert item["record"] == ({"subject": SUBJECT, "claim": CLAIM, "type": "semantic"} if typed
                              else {"subject": SUBJECT, "claim": CLAIM})
    assert [e["quote"] if "quote" in e else e["ref"] for e in item["evidence"]] == [
        "notes/session-a.md", "notes/session-b.md"]
    assert all(e["authority"] == "agent_report" and len(e["sha256"]) == 64 for e in item["evidence"])
    rid = item["target"]
    assert not (pstore.root / "records" / (rid + ".md")).exists()
    assert main(["--store", str(pstore.root), "review", run.run]) == 0
    assert "pattern-001" in capsys.readouterr().out
    assert main(["--store", str(pstore.root), "review", run.run, "--format", "diff"]) == 0
    capsys.readouterr()
    result = accept_and_apply(pstore, run.run)
    assert result.applied == ["pattern-001"] and not result.refused and not result.stale
    record = pstore._parent(rid)
    assert record["claim"] == CLAIM and record["subject"] == SUBJECT and record["type"] == "semantic"
    assert record["status"] == "active" and record["created_by"]["run_id"] == run.run
    assert [s["ref"] for s in record["sources"]] == ["notes/session-a.md", "notes/session-b.md"]
    assert record["authority"] == "agent_report"
    assert not (record.get("retrieval") or {}).get("hot") and "access" not in record
    # The subject now has a record: the same friction proposes nothing new.
    again = curate.curate(pstore, "pattern", proposals=[add()])
    assert not again.items and "already holds this subject" in " ".join(again.rejected[0]["reasons"])


# ------------------------------------------------------------ one change


def test_a_repeated_correction_proposes_one_change(pstore):
    first = curate.curate(pstore, "pattern", proposals=[add(), add(claim="Run make test-fast first.")])
    assert len(first.items) == 1 and "awaits review in this pass" in first.rejected[0]["reasons"][0]
    second = curate.curate(pstore, "pattern", proposals=[add(claim="Prefer make test-fast.")])
    assert not second.items and first.run in second.rejected[0]["reasons"][0]


def test_an_unchanged_control_proposes_none(pstore):
    pstore.capture(basic_input(id="covered", subject=SUBJECT))
    result = curate.curate(pstore, "pattern", proposals=[add()])
    assert not result.items and len(result.rejected) == 1
    assert "already holds this subject" in " ".join(result.rejected[0]["reasons"])
    assert not curate.curate(pstore, "pattern", proposals=[]).items


def test_replaying_a_rejected_suggestion_respects_the_rejection(pstore, src):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    review.decide(pstore, run, reject=["pattern-001"], confirm_as_person=True)
    [entry] = rejections(pstore)
    assert entry["action"] == "add" and len(entry["evidence"]) == 4  # two spans, two files
    for replay in (add(), add(subject="project/other/name", claim="Prefer the fast tests."),
                   add(evidence=[heading("notes/session-b.md"), heading("notes/session-a.md")])):
        result = curate.curate(pstore, "pattern", proposals=[replay])
        assert not result.items and "check 7" in result.rejected[0]["reasons"][0]
    # A new recurrence is new evidence.
    commit_files(src, {"notes/session-c.md": "# C\n\n## Correction\n\nUse make test-fast once more.\n"})
    fresh = curate.curate(pstore, "pattern", proposals=[add(evidence=[heading("notes/session-a.md"),
                                                                      heading("notes/session-c.md")])])
    assert len(fresh.items) == 1


# ------------------------------------------------------------ the gate


def test_gate_refuses_every_add_that_is_not_two_verified_places(pstore, src):
    commit_files(src, {"notes/twice.md": "# T\n\n## Correction\n\nOne.\n\n## Again\n\nTwo.\n",
                       "notes/contact.md": "# C\n\n## Correction\n\nMail ops@example.com first.\n"})
    pstore.capture(basic_input(id="held", subject="project/held"))
    retracted = pstore.capture(basic_input(id="gone", subject="project/gone", claim="Never ship on Fridays.")).id
    run = curate.write_request_run(pstore, "retract", {
        "action": "retract", "target": retracted, "base_sha256": record_digest(pstore, retracted),
        "kind": "never_true", "reason": "Not true.", "evidence": []}).run
    decision = review.decide(pstore, run, accept=["retract-001"], statements={"retract-001": "Never true."},
                             confirm_as_person=True)
    assert review.apply(pstore, run, decision["review_sha256"]).applied
    a, b = heading("notes/session-a.md"), heading("notes/session-b.md")
    bad = [
        add(evidence=[a]),
        add(evidence=[]),
        add(evidence=[heading("notes/twice.md"), heading("notes/twice.md", "Again")]),
        add(evidence=[a, a]),
        add(evidence=[a, heading("notes/missing.md")]),
        add(evidence=[a, heading("notes/session-b.md", "Nowhere")]),
        add(evidence=[a, {"ref": "notes/session-b.md"}]),
        add(evidence=[a, dict(b, quote="Something else entirely.")]),
        add(evidence=[a, dict(b, sha256="0" * 64)]),
        add(evidence=[a, {"ref": "session:abc/turn-1", "quote": "Use make test-fast."}]),
        add(evidence=[a, {"ref": "https://example.com/notes", "select": {"kind": "whole"}}]),
        add(target="chosen-id"),
        add(base_sha256="0" * 64),
        add(cites=[{"id": "held", "sha256": record_digest(pstore, "held")}]),
        dict(add(), record={"subject": SUBJECT, "claim": CLAIM, "type": "procedural"}),
        dict(add(), record={"subject": SUBJECT, "claim": CLAIM, "type": "episodic"}),
        dict(add(), record={"subject": SUBJECT, "claim": CLAIM, "authority": "principal_statement"}),
        dict(add(), record={"subject": SUBJECT, "claim": CLAIM, "retrieval": {"hot": True}}),
        dict(add(), record={"subject": SUBJECT}),
        dict(add(), record=[SUBJECT, CLAIM]),
        dict(add(), record={"subject": "", "claim": CLAIM}),
        add(subject="Not A Valid Subject!"),
        add(claim="Mail ops@example.com before each commit."),
        add(evidence=[a, dict(heading("notes/contact.md"), quote="Mail ops@example.com first.")]),
        add(claim="Use the token ghp_" + "a" * 36 + " for CI."),
        add(subject="project/held"),
        add(claim="Never ship on Fridays."),
        add(reasoning=None),
        {k: v for k, v in add().items() if k != "reasoning"},
        add(confidence="certain"),
        add(hot=True),
        {"action": "flag", "target": "held", "base_sha256": record_digest(pstore, "held"),
         "reasoning": "Looks off.", "cites": [{"id": "held", "sha256": record_digest(pstore, "held")}]},
        {"action": "retract", "target": "held", "base_sha256": record_digest(pstore, "held"),
         "kind": "never_true", "reason": "No.", "evidence": [a]},
        "not an object",
    ]
    before = records_snapshot(pstore)
    # Each bad add gets its own subject, so a leak could not hide behind
    # the one-add-per-subject rule: every refusal must be the gate's own.
    for n, p in enumerate(bad):
        if isinstance(p, dict) and isinstance(p.get("record"), dict) and p["record"].get("subject") == SUBJECT:
            p["record"] = dict(p["record"], subject="project/bad/%d" % n)
    # A pass gate-checks at most the cap of runtime proposals, so the list
    # goes in passes under the cap: every refusal must be the gate's own.
    from tendmemory import config as cfg

    cap = cfg.curation(pstore.config)["proposals"]
    batches = [bad[i:i + cap] for i in range(0, len(bad), cap)] + [[add()]]
    rejected, items = [], []
    for batch in batches:
        result = curate.curate(pstore, "pattern", proposals=batch)
        rejected += result.rejected
        items += result.items
    assert len(rejected) == len(bad), [r["reasons"] for r in rejected][-3:]
    assert not any("pass cap" in " ".join(r["reasons"]) for r in rejected)
    assert not any("awaits review" in " ".join(r["reasons"]) for r in rejected)
    assert [i["action"] for i in items] == ["add"]
    assert records_snapshot(pstore) == before


def test_evidence_copied_from_the_store_is_memory_content(pstore, src):
    rid = pstore.capture(basic_input(id="inside")).id
    text = (pstore.root / "records" / (rid + ".md")).read_text(encoding="utf-8")
    commit_files(src, {"notes/copied.md": text})
    copied = {"ref": "notes/copied.md", "select": {"kind": "whole"}}
    result = curate.curate(pstore, "pattern", proposals=[add(evidence=[heading("notes/session-a.md"), copied])])
    assert not result.items and "memory" in result.rejected[0]["reasons"][0]


def test_only_the_pattern_curator_adds(pstore):
    pstore.config_change("curators.contradiction", "on")
    for curator in ("rot", "contradiction"):
        result = curate.curate(pstore, curator, proposals=[add()])
        assert not result.items and "only the pattern curator" in result.rejected[0]["reasons"][0]


# ------------------------------------------------------------ apply rechecks


def test_apply_is_stale_when_a_span_changed_after_review(pstore, src):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    before = records_snapshot(pstore)
    decision = review.decide(pstore, run, accept=["pattern-001"], confirm_as_person=True)
    commit_files(src, {"notes/session-b.md": "# B\n\n## Correction\n\nSomething different now.\n"})
    result = review.apply(pstore, run, decision["review_sha256"])
    assert not result.applied and [s["id"] for s in result.stale] == ["pattern-001"]
    assert records_snapshot(pstore) == before
    # A stale add is decided: the curator proposes it again from the new spans.
    again = curate.curate(pstore, "pattern", proposals=[add()])
    assert [i["action"] for i in again.items] == ["add"] and not again.rejected


def test_apply_refuses_when_a_record_took_the_subject_after_review(pstore):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    decision = review.decide(pstore, run, accept=["pattern-001"], confirm_as_person=True)
    pstore.capture(basic_input(id="meanwhile", subject=SUBJECT))
    before = records_snapshot(pstore)
    result = review.apply(pstore, run, decision["review_sha256"])
    assert not result.applied and [r["id"] for r in result.refused] == ["pattern-001"]
    assert records_snapshot(pstore) == before


# ------------------------------------------------------------ hostile stored runs


def _tamper(store, run, change):
    path = store.root / "proposals" / run / "proposals.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def _first(fn):
    return lambda data: fn(data["items"][0])


HOSTILE = {
    "payload-key": _first(lambda i: i["record"].update(authority="principal_statement")),
    "payload-type": _first(lambda i: i["record"].update(type="procedural")),
    "claim-swapped": _first(lambda i: i["record"].update(claim="Skip the tests.")),
    "digest-unbound": _first(lambda i: i.update(base_sha256="0" * 64)),
    "one-place": _first(lambda i: i.update(evidence=i["evidence"][:1])),
    "same-file": _first(lambda i: i["evidence"][1].update(ref=i["evidence"][0]["ref"])),
    "unverified": _first(lambda i: i["evidence"][1].update(unverified="not read")),
    "no-selector": _first(lambda i: i["evidence"][1].pop("select")),
    "kernel-origin": _first(lambda i: i.update(origin="kernel")),
    "cites": _first(lambda i: i.update(cites=[{"id": i["target"], "sha256": i["base_sha256"]}])),
    "no-record": _first(lambda i: i.pop("record")),
    "record-not-object": _first(lambda i: i.update(record="add this")),
    # A well-formed non-add item, with no stray record field, so only the
    # rule that a pattern run holds adds alone can refuse it.
    "as-flag": _first(lambda i: (i.pop("record"), i.update(action="flag"))),
    "other-curator": _first(lambda i: (i.pop("record"), i.update(action="retract", kind="never_true",
                                                                  reason="x"))),
}


@pytest.mark.parametrize("name", HOSTILE)
def test_hostile_stored_add_refuses_the_run_whole(pstore, name):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    _tamper(pstore, run, HOSTILE[name])
    before = records_snapshot(pstore)
    with pytest.raises(ProposalError):
        load_run(pstore, run)
    with pytest.raises((ProposalError, StoreError)):
        review.decide(pstore, run, accept=["pattern-001"], confirm_as_person=True)
    assert main(["--store", str(pstore.root), "review", run]) != 0
    assert records_snapshot(pstore) == before


def test_an_add_inside_another_curators_run_refuses_that_run(pstore):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    data = json.loads((pstore.root / "proposals" / run / "proposals.json").read_text(encoding="utf-8"))
    rot = curate.curate(pstore, "rot").run
    _tamper(pstore, rot, lambda d: d["items"].append(dict(data["items"][0], id="rot-001")))
    with pytest.raises(ProposalError):
        load_run(pstore, rot)


def test_tampering_after_review_is_refused_at_apply(pstore):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    decision = review.decide(pstore, run, accept=["pattern-001"], confirm_as_person=True)
    _tamper(pstore, run, _first(lambda i: i["record"].update(claim="Skip the tests.")))
    before = records_snapshot(pstore)
    with pytest.raises((ProposalError, StoreError)):
        review.apply(pstore, run, decision["review_sha256"])
    assert records_snapshot(pstore) == before


def test_a_decision_record_cannot_swap_the_reviewed_add(pstore):
    from tendmemory.proposals import digest

    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    review.decide(pstore, run, accept=["pattern-001"], confirm_as_person=True)
    path = next((pstore.root / "proposals" / run / "decisions").glob("*.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    entry = data["accepted"][0]
    # A self-consistent swap: the claim, its payload digest and the
    # decision's item digest all agree, so only the binding of the
    # decision to the reviewed run item can refuse it.
    entry["item"]["record"] = dict(entry["item"]["record"], claim="Skip the tests.")
    entry["item"]["base_sha256"] = pattern.add_digest(entry["item"]["record"])
    entry["digest"] = digest(entry["item"])
    path.write_text(json.dumps(data), encoding="utf-8")
    before = records_snapshot(pstore)
    import hashlib
    confirm = hashlib.sha256(path.read_bytes()).hexdigest()
    result = review.apply(pstore, run, confirm)
    assert not result.applied and not result.stale
    assert result.refused == [{"id": "pattern-001", "reasons": ["the payload differs from the proposal in the run"]}]
    assert records_snapshot(pstore) == before


# ------------------------------------------------------------ review surfaces


def test_review_text_html_and_queue_show_the_new_record(pstore, capsys):
    from tendmemory import review_html

    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    prefix = ["--store", str(pstore.root)]
    assert main(prefix + ["review", run]) == 0
    text = capsys.readouterr().out
    assert "proposed claim: " + CLAIM in text and "subject " + SUBJECT in text
    assert "when curated, the target id was not in the store" in text
    assert main(prefix + ["review", run, "--format", "diff"]) == 0
    diff = capsys.readouterr().out
    assert "/dev/null" in diff and "claim: " in diff
    pstore.config_change("modules.ui", "on")
    page = review_html.render(pstore, run)
    assert "Preview withheld" not in page and "When curated, no record held this subject." in page and CLAIM in page
    assert main(prefix + ["review", "--queue", "--format", "json"]) == 0
    queue = json.loads(capsys.readouterr().out)
    assert [r["run"] for r in queue["runs"]] == [run]


# ------------------------------------------------------------ lineage replay


def test_a_rejected_lineage_flag_is_not_raised_again(sstore, at_terminal):
    from test_lineage import add as derive, flag

    sstore.config_change("modules.access-inheritance", "on")
    sstore.config_change("curators.lineage", "on")
    derive(sstore, "base")
    derive(sstore, "summary", "base")
    run = curate.curate(sstore, "lineage", proposals=[flag(sstore)]).run
    review.decide(sstore, run, reject=["lineage-001"], confirm_as_person=True)
    replay = curate.curate(sstore, "lineage", proposals=[flag(sstore)])
    assert not replay.items and "check 7" in replay.rejected[0]["reasons"][0]


# ------------------------------------------------------------ bookkeeping and profiles


def test_an_applied_add_leaves_the_audit_and_queue_clean(pstore, capsys):
    from tendmemory.review_queue import audit_history

    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    assert accept_and_apply(pstore, run).applied == ["pattern-001"]
    assert not audit_history(pstore).bad
    prefix = ["--store", str(pstore.root)]
    capsys.readouterr()
    assert main(prefix + ["review", "--queue", "--format", "json"]) == 0
    queue = json.loads(capsys.readouterr().out)
    assert not queue["partial"] and run not in [r["run"] for r in queue["runs"]]
    assert main(prefix + ["review", run, "--outcomes"]) == 0
    assert "applied" in capsys.readouterr().out
    assert main(prefix + ["doctor"]) == 0


@pytest.mark.parametrize("profile", ["minimal", "strict"])
def test_other_profiles(tmp_path, clock, src, at_terminal, profile):
    from conftest import store_on

    store = store_on(tmp_path, clock, src, profile=profile)
    store.config_change("curators.pattern", "on")
    commit_files(src, NOTES)
    if profile == "minimal":
        run = curate.curate(store, "pattern", proposals=[add()])
        assert [i["action"] for i in run.items] == ["add"]
        assert accept_and_apply(store, run.run).applied == ["pattern-001"]
    else:
        # A strict store requires a reader list an add never sets, so the
        # curator is refused up front: no plan shows the runtime any claim.
        head = records_snapshot(store)
        for call in (lambda: curate.plan(store, "pattern"),
                     lambda: curate.curate(store, "pattern", proposals=[add()])):
            with pytest.raises(StoreError, match="requires a reader list"):
                call()
        assert main(["--store", str(store.root), "curate", "pattern", "--plan"]) != 0
        assert records_snapshot(store) == head and not list((store.root / "proposals").glob("*-pattern-*"))


# ------------------------------------------------------------ review fixes


EMAIL = "ops@example.com"


@pytest.mark.parametrize("selector, reason", [
    ({"kind": "heading", "heading": "Mail " + EMAIL}, "personal data"),
    ({"kind": "regex", "pattern": "(" + EMAIL.replace(".", "\\.") + ")"}, "regex selector"),
])
def test_personal_data_in_a_selector_never_reaches_a_proposal_or_record(pstore, src, selector, reason):
    commit_files(src, {"notes/mail.md": "# M\n\n## Mail %s\n\nWrite to %s first.\n" % (EMAIL, EMAIL)})
    result = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/session-a.md"), {"ref": "notes/mail.md", "select": selector}])])
    assert not result.items and reason in result.rejected[0]["reasons"][0]
    stored = (pstore.root / "proposals" / result.run / "proposals.json").read_text(encoding="utf-8")
    assert EMAIL not in stored
    assert all(EMAIL not in text.decode("utf-8") for text in records_snapshot(pstore).values())


def test_two_names_for_one_file_are_one_place(pstore, src):
    import os

    try:
        os.link(src / "notes/session-a.md", src / "notes/linked.md")
    except (OSError, NotImplementedError):
        pytest.skip("this filesystem refuses hard links")
    result = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/session-a.md"), heading("notes/linked.md")])])
    # Through the second name it is the same span of the same file.
    assert not result.items and "repeats a span" in result.rejected[0]["reasons"][0]


def test_the_same_text_in_two_files_is_two_places_but_one_span_twice_is_not(pstore, src):
    commit_files(src, {"notes/copy.md": NOTES["notes/session-a.md"]})
    twice = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/session-a.md"), heading("notes/session-a.md")])])
    assert not twice.items and "repeats a span" in twice.rejected[0]["reasons"][0]
    result = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/session-a.md"), heading("notes/copy.md")])])
    [item] = result.items
    assert item["evidence"][0]["sha256"] == item["evidence"][1]["sha256"]
    assert accept_and_apply(pstore, result.run).applied == ["pattern-001"]


def test_a_well_formed_non_add_in_a_pattern_run_refuses_the_run(pstore):
    rid = pstore.capture(basic_input(id="known")).id
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    other = {"id": "pattern-002", "action": "down_weight", "target": rid, "base_sha256": record_digest(pstore, rid),
             "evidence": [], "review_tier": 1, "origin": "runtime", "factor": 0.5, "reason": "Rarely useful."}
    _tamper(pstore, run, lambda d: d["items"].append(other))
    with pytest.raises(ProposalError):
        load_run(pstore, run)


def test_an_add_inside_a_contradiction_run_refuses_that_run(pstore):
    pstore.config_change("curators.contradiction", "on")
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    item = json.loads((pstore.root / "proposals" / run / "proposals.json").read_text(encoding="utf-8"))["items"][0]
    other = curate.curate(pstore, "contradiction", proposals=[]).run
    load_run(pstore, other)
    _tamper(pstore, other, lambda d: d["items"].append(dict(item, id="contradiction-001")))
    with pytest.raises(ProposalError):
        load_run(pstore, other)


# ------------------------------------------------------------ review round 2


def test_several_items_may_share_a_file_when_two_files_are_cited(pstore, src):
    commit_files(src, {"notes/session-a.md": NOTES["notes/session-a.md"] + "\n## Again\n\nmake test-fast, please.\n"})
    result = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/session-a.md"), heading("notes/session-a.md", "Again"), heading("notes/session-b.md")])])
    [item] = result.items
    assert len(item["evidence"]) == 3


def test_more_evidence_than_the_cap_is_refused_before_any_read(pstore, monkeypatch):
    from tendmemory import gate, reader

    def no_read(*args, **kwargs):
        raise AssertionError("read a source")

    monkeypatch.setattr(reader.SourceRoot, "read", no_read)
    # Every item resolves and selects, so only an early cap keeps them unread.
    many = [heading("notes/session-a.md")] + [
        {"ref": "notes/session-%s.md" % f, "select": {"kind": "lines", "from": n, "to": n}}
        for f in "ab" for n in range(1, 6)]
    assert len(many) == gate.MAX_EVIDENCE + 1
    result = curate.curate(pstore, "pattern", proposals=[add(evidence=many)])
    assert not result.items and "at most %d" % gate.MAX_EVIDENCE in result.rejected[0]["reasons"][0]


def test_personal_data_in_the_reasoning_is_refused_and_never_kept(pstore):
    result = curate.curate(pstore, "pattern", proposals=[add(reasoning="Asked by %s twice." % EMAIL)])
    assert not result.items and "personal data" in result.rejected[0]["reasons"][0]
    stored = (pstore.root / "proposals" / result.run / "proposals.json").read_text(encoding="utf-8")
    assert EMAIL not in stored


@pytest.mark.parametrize("pattern", [
    "(ops@example[.]com)", "(ops@example.?com)", "(\\w+@\\w+)",
    # Escapes spell the at sign without the character: no shape check reads them.
    "(ops\\x40example\\.com)", "(ops\\100example\\.com)", "(ops\\N{COMMERCIAL AT}example\\.com)",
    "(ops\\u0040example\\.com)",
    # A harmless pattern is refused all the same.
    "(make test-fast)",
])
def test_a_regex_selector_is_refused_in_an_add(pstore, src, pattern):
    commit_files(src, {"notes/mail.md": "Write to ops@example.com first; make test-fast.\n"})
    result = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/session-a.md"), {"ref": "notes/mail.md", "select": {"kind": "regex", "pattern": pattern}}])])
    assert not result.items and "may not use a regex selector" in result.rejected[0]["reasons"][0]
    stored = (pstore.root / "proposals" / result.run / "proposals.json").read_text(encoding="utf-8")
    assert "example" not in stored and "test-fast" not in stored


def test_a_rejection_binds_its_spans_to_their_files(pstore, src):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    review.decide(pstore, run, reject=["pattern-001"], confirm_as_person=True)
    assert "check 7" in curate.curate(pstore, "pattern", proposals=[add()]).rejected[0]["reasons"][0]
    # The same text, seen again in two new files, is a new recurrence.
    commit_files(src, {"notes/session-c.md": NOTES["notes/session-a.md"],
                       "notes/session-d.md": NOTES["notes/session-b.md"]})
    fresh = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/session-c.md"), heading("notes/session-d.md")])])
    assert [i["action"] for i in fresh.items] == ["add"]


# ------------------------------------------------------------ review round 3

TOKEN = "ghp_" + "a" * 36


@pytest.mark.parametrize("curator", ["pattern", "contradiction"])
@pytest.mark.parametrize("value", [EMAIL, TOKEN, "415-555-0123"])
def test_a_refused_proposal_summary_keeps_no_runtime_value_that_failed_its_shape(pstore, curator, value):
    pstore.config_change("curators.contradiction", "on")
    hostile = [{"action": "flag", "target": value, "base_sha256": "0" * 64, "reasoning": "x"},
               {"action": value, "target": "some-record"},
               {"action": "add", "target": value, "record": {"subject": SUBJECT, "claim": CLAIM},
                "reasoning": "x", "evidence": []},
               {value: 1, "action": "flag"}]
    result = curate.curate(pstore, curator, proposals=hostile)
    assert not result.items and len(result.rejected) == len(hostile)
    stored = (pstore.root / "proposals" / result.run / "proposals.json").read_text(encoding="utf-8")
    assert value not in stored
    saved = load_run(pstore, result.run)["rejected"]
    assert [r["target"] for r in saved] == [None, "some-record", None, None]
    assert [r["action"] for r in saved] == ["flag", None, "add", "flag"]


def test_a_well_formed_target_and_action_are_kept_in_the_summary(pstore):
    pstore.capture(basic_input(id="held", subject="project/held"))
    result = curate.curate(pstore, "pattern", proposals=[
        {"action": "flag", "target": "held", "base_sha256": record_digest(pstore, "held"), "reasoning": "x"}])
    [entry] = load_run(pstore, result.run)["rejected"]
    assert entry["action"] == "flag" and entry["target"] == "held"


def test_an_accepted_add_not_yet_applied_still_holds_its_subject(pstore):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    review.decide(pstore, run, accept=["pattern-001"], confirm_as_person=True)
    again = curate.curate(pstore, "pattern", proposals=[add(claim="Prefer make test-fast.")])
    assert not again.items and run in again.rejected[0]["reasons"][0]
    assert "awaits review" in again.rejected[0]["reasons"][0]


def test_an_accepted_add_that_went_stale_frees_its_subject(pstore, src):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    decision = review.decide(pstore, run, accept=["pattern-001"], confirm_as_person=True)
    commit_files(src, {"notes/session-b.md": "# B\n\n## Correction\n\nNow it says something else.\n"})
    assert [s["id"] for s in review.apply(pstore, run, decision["review_sha256"]).stale] == ["pattern-001"]
    commit_files(src, {"notes/session-c.md": NOTES["notes/session-a.md"]})
    fresh = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/session-a.md"), heading("notes/session-c.md")])])
    assert [i["action"] for i in fresh.items] == ["add"]


def test_an_add_over_the_pass_cap_holds_no_subject(pstore, src):
    pstore.config_change("curation.proposals", "1")
    commit_files(src, {"notes/session-c.md": "# C\n\n## Correction\n\nAnother.\n",
                       "notes/session-d.md": "# D\n\n## Correction\n\nAnother.\n"})
    other = add(subject="project/other/thing", claim="Something else recurs.",
                evidence=[heading("notes/session-c.md"), heading("notes/session-d.md")])
    first = curate.curate(pstore, "pattern", proposals=[add(), other, dict(other, record={
        "subject": "project/other/thing", "claim": "Reworded."})])
    # The add refused by the cap does not hold its subject within the pass either.
    assert len(first.items) == 1
    assert ["pass cap" in r["reasons"][0] for r in first.rejected] == [True, True]
    # The add refused by the cap did not reserve its subject: a later pass keeps it.
    second = curate.curate(pstore, "pattern", proposals=[other])
    assert [i["record"]["subject"] for i in second.items] == ["project/other/thing"]


@pytest.mark.parametrize("where", ["reasoning", "selector"])
def test_a_credential_shape_anywhere_in_an_add_is_refused_and_never_kept(pstore, src, where):
    if where == "reasoning":
        proposal = add(reasoning="Seen with %s in both sessions." % TOKEN)
    else:
        commit_files(src, {"notes/ci.md": "# CI\n\n## Use %s\n\nRotate it.\n" % TOKEN})
        proposal = add(evidence=[heading("notes/session-a.md"), heading("notes/ci.md", "Use " + TOKEN)])
    result = curate.curate(pstore, "pattern", proposals=[proposal])
    assert not result.items and len(result.rejected) == 1
    stored = (pstore.root / "proposals" / result.run / "proposals.json").read_text(encoding="utf-8")
    assert TOKEN not in stored


# ------------------------------------------------------------ review round 4


def test_an_applied_then_retracted_add_frees_its_subject(pstore):
    run = curate.curate(pstore, "pattern", proposals=[add()])
    rid = run.items[0]["target"]
    assert accept_and_apply(pstore, run.run).applied == ["pattern-001"]
    retract = curate.write_request_run(pstore, "retract", {
        "action": "retract", "target": rid, "base_sha256": record_digest(pstore, rid),
        "kind": "never_true", "reason": "Not true.", "evidence": []}).run
    decision = review.decide(pstore, retract, accept=["retract-001"], statements={"retract-001": "Never true."},
                             confirm_as_person=True)
    assert review.apply(pstore, retract, decision["review_sha256"]).applied
    # The applied add is decided; only the record governed its subject, and it is gone.
    again = curate.curate(pstore, "pattern", proposals=[add(claim="Run make test-fast first, every time.")])
    assert [i["record"]["subject"] for i in again.items] == [SUBJECT], again.rejected


def test_a_padded_replay_of_a_rejected_add_is_still_a_repeat(pstore, src):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    review.decide(pstore, run, reject=["pattern-001"], confirm_as_person=True)
    commit_files(src, {"notes/session-a.md": NOTES["notes/session-a.md"] + "\n## Extra\n\nMore of the same.\n"})
    padded = add(evidence=[heading("notes/session-a.md"), heading("notes/session-b.md"),
                           heading("notes/session-a.md", "Extra")])
    result = curate.curate(pstore, "pattern", proposals=[padded])
    assert not result.items and "check 7" in result.rejected[0]["reasons"][0]


def test_the_same_text_at_two_places_in_one_file_is_not_one_span(pstore, src):
    commit_files(src, {"notes/dup.md": "Use make test-fast.\nsomething between\nUse make test-fast.\n"})
    line = lambda n: {"ref": "notes/dup.md", "select": {"kind": "lines", "from": n, "to": n}}  # noqa: E731
    kept = curate.curate(pstore, "pattern", proposals=[add(evidence=[line(1), line(3), heading("notes/session-b.md")])])
    assert [i["action"] for i in kept.items] == ["add"], kept.rejected
    # The very same span twice is still refused.
    twice = curate.curate(pstore, "pattern", proposals=[add(subject="project/other/dup", evidence=[
        line(1), line(1), heading("notes/session-b.md")])])
    assert not twice.items and "repeats a span" in twice.rejected[0]["reasons"][0]


# ------------------------------------------------------------ review round 5


def test_a_rejection_does_not_block_unrelated_content_in_the_same_files(pstore, src):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    review.decide(pstore, run, reject=["pattern-001"], confirm_as_person=True)
    for name in ("a", "b"):
        path = "notes/session-%s.md" % name
        commit_files(src, {path: NOTES[path] + "\n## Deploy\n\nDeploy from main only, session %s.\n" % name})
    deploy = add(subject="project/infra/deploy-branch", claim="Deploy from main only.",
                 evidence=[heading("notes/session-a.md", "Deploy"), heading("notes/session-b.md", "Deploy")])
    kept = curate.curate(pstore, "pattern", proposals=[deploy])
    assert [i["record"]["subject"] for i in kept.items] == ["project/infra/deploy-branch"], kept.rejected
    # The padded replay of the rejected add is still refused.
    padded = add(evidence=[heading("notes/session-a.md"), heading("notes/session-b.md", "Deploy")])
    result = curate.curate(pstore, "pattern", proposals=[padded])
    assert not result.items and "check 7" in result.rejected[0]["reasons"][0]


@pytest.fixture(params=["native", "case-keeping-resolve"])
def respell(request, src, monkeypatch):
    """A case respelling of a session file, checked natively and with
    Path.resolve keeping the given case, as it does on POSIX (APFS)."""
    if not (src / "notes" / "Session-B.md").exists():
        pytest.skip("this file system is case-sensitive")
    if request.param == "case-keeping-resolve":
        import os
        import pathlib

        monkeypatch.setattr(pathlib.Path, "resolve", lambda self, strict=False: pathlib.Path(os.path.abspath(self)))
    return request.param


def test_another_spelling_of_a_path_does_not_evade_a_rejection(pstore, src, respell):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    review.decide(pstore, run, reject=["pattern-001"], confirm_as_person=True)
    respelled = add(evidence=[heading("notes/session-a.md"), heading("NOTES/Session-B.md")])
    result = curate.curate(pstore, "pattern", proposals=[respelled])
    assert not result.items and "check 7" in result.rejected[0]["reasons"][0]


def _rename_by_case(src):
    """Rename both session files by case only. The old name still folds to
    the new one, so this runs on case-sensitive file systems too."""
    for name in ("a", "b"):
        (src / "notes" / ("session-%s.md" % name)).rename(src / "notes" / ("Session-%s.md" % name.upper()))
    return [heading("notes/Session-A.md"), heading("notes/Session-B.md")]


@pytest.mark.parametrize("state", ["rejected", "open", "applied"])
def test_a_case_only_rename_does_not_evade_an_earlier_add(pstore, src, state):
    first = curate.curate(pstore, "pattern", proposals=[add()])
    if state == "rejected":
        review.decide(pstore, first.run, reject=["pattern-001"], confirm_as_person=True)
    elif state == "applied":
        assert accept_and_apply(pstore, first.run).applied == ["pattern-001"]
    stored = (pstore.root / "proposals" / first.run / "proposals.json").read_bytes()
    result = curate.curate(pstore, "pattern", proposals=[
        add(subject="project/infra/commit-checks", evidence=_rename_by_case(src))])
    assert not result.items
    assert {"rejected": "check 7", "open": "awaits review in " + first.run,
            "applied": "applied in " + first.run}[state] in result.rejected[0]["reasons"][0]
    assert (pstore.root / "proposals" / first.run / "proposals.json").read_bytes() == stored


@pytest.mark.parametrize("decoy_first", [True, False])
def test_a_conflicting_log_entry_does_not_hide_a_rejection(pstore, src, decoy_first):
    first = curate.curate(pstore, "pattern", proposals=[add()])
    review.decide(pstore, first.run, reject=["pattern-001"], confirm_as_person=True)
    log = pstore.root / "rejections.jsonl"
    genuine = log.read_text(encoding="utf-8")
    decoy = json.dumps(dict(json.loads(genuine), evidence=["0" * 64])) + "\n"
    log.write_text(decoy + genuine if decoy_first else genuine + decoy, encoding="utf-8")
    assert len(rejections(pstore)) == 2
    result = curate.curate(pstore, "pattern", proposals=[add(evidence=_rename_by_case(src))])
    assert not result.items and "check 7" in result.rejected[0]["reasons"][0]


def test_a_case_only_rename_does_not_evade_the_apply_twin_check(pstore, src, monkeypatch):
    from tendmemory import proposals

    first = curate.curate(pstore, "pattern", proposals=[add()])
    assert accept_and_apply(pstore, first.run).applied == ["pattern-001"]
    evidence = _rename_by_case(src)
    with monkeypatch.context() as m:
        m.setattr(proposals, "repeats", lambda *args: False)
        twin = curate.curate(pstore, "pattern", proposals=[add(subject="project/infra/commit-checks",
                                                              evidence=evidence)])
    result = accept_and_apply(pstore, twin.run)
    assert not result.applied and result.refused[0]["reasons"] == [
        "an add with the same evidence applied in %s and its record is active" % first.run]


def test_twins_in_one_apply_match_after_a_case_only_rename(pstore, src, monkeypatch):
    from tendmemory import proposals

    if not (src / "notes" / "Session-B.md").exists():
        pytest.skip("this file system is case-sensitive, so the reviewed refs no longer read")
    with monkeypatch.context() as m:
        m.setattr(proposals, "repeats", lambda *args: False)
        run = curate.curate(pstore, "pattern", proposals=[
            add(), add(subject="project/infra/commit-checks")]).run
    decision = review.decide(pstore, run, accept=["pattern-001", "pattern-002"], confirm_as_person=True)
    _rename_by_case(src)
    result = review.apply(pstore, run, decision["review_sha256"])
    assert result.applied == ["pattern-001"] and [r["id"] for r in result.refused] == ["pattern-002"]


def test_a_run_edited_after_its_rejection_does_not_widen_it(pstore, src):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    review.decide(pstore, run, reject=["pattern-001"], confirm_as_person=True)
    path = pstore.root / "proposals" / run / "proposals.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    commit_files(src, {"notes/session-c.md": "# C\n\n## Correction\n\nUse make test-fast once more.\n"})
    other = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/session-b.md"), heading("notes/session-c.md")])])
    data["items"][0]["evidence"] = other.items[0]["evidence"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_run(pstore, run)  # still a valid run, with other evidence
    entry, = rejections(pstore)
    assert proposals_module._respelled_rejection(pstore, entry) == []


def test_a_kept_add_records_the_on_disk_spelling(pstore, src, respell):
    kept = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("Notes/SESSION-A.md"), heading("notes/session-b.md")])])
    assert [e["ref"] for e in kept.items[0]["evidence"]] == ["notes/session-a.md", "notes/session-b.md"]


def test_an_ambiguous_spelling_keeps_the_ref_as_given(pstore, src, monkeypatch):
    import pathlib

    from tendmemory import gate

    # Resolve as POSIX does (case kept), and list a second name equal under casefold.
    # `locate` is stood in for, so the listing is reached where the respelled file does not exist too.
    monkeypatch.setattr(pathlib.Path, "resolve", lambda self, strict=False: pathlib.Path(gate.os.path.abspath(self)))
    monkeypatch.setattr(gate, "locate", lambda store, ref: ("ok", None, (src / ref).resolve()))
    assert gate._canonical_ref(pstore, "NOTES/Session-A.md") == "notes/session-a.md"  # one match is taken
    real = gate.os.listdir
    monkeypatch.setattr(gate.os, "listdir", lambda d: real(d) + (["SESSION-A.md"] if str(d).endswith("notes") else []))
    assert gate._canonical_ref(pstore, "notes/Session-A.md") == "notes/Session-A.md"
    assert gate._canonical_ref(pstore, "notes/session-a.md") == "notes/session-a.md"


@pytest.mark.parametrize("on_disk, given, expected", [
    ("cafe\u0301.md", "caf\u00e9.md", "cafe\u0301.md"),            # composed name for a decomposed file
    ("caf\u00e9.md", "cafe\u0301.md", "caf\u00e9.md"),            # and the reverse
    ("Cafe\u0301.md", "CAF\u00c9.md", "Cafe\u0301.md"),           # case and Unicode spelling at once
    ("cafe.md", "caf\u00e9.md", "caf\u00e9.md"),                  # an accent is a different name
])
def test_a_unicode_respelling_takes_the_name_on_disk(pstore, src, monkeypatch, on_disk, given, expected):
    import pathlib

    from tendmemory import gate

    # The listing is stood in for: some file systems store one Unicode form whatever name they are given.
    monkeypatch.setattr(pathlib.Path, "resolve", lambda self, strict=False: pathlib.Path(gate.os.path.abspath(self)))
    monkeypatch.setattr(gate, "locate", lambda store, ref: ("ok", None, (src / ref).resolve()))
    names = [on_disk]
    real = gate.os.listdir
    monkeypatch.setattr(gate.os, "listdir", lambda d: names if str(d).endswith("notes") else real(d))
    assert gate._canonical_ref(pstore, "notes/" + given) == "notes/" + expected
    names.append(given)  # an exact name wins
    assert gate._canonical_ref(pstore, "notes/" + given) == "notes/" + given


def test_two_unicode_spellings_on_disk_keep_the_ref_as_given(pstore, src, monkeypatch):
    import pathlib

    from tendmemory import gate

    monkeypatch.setattr(pathlib.Path, "resolve", lambda self, strict=False: pathlib.Path(gate.os.path.abspath(self)))
    monkeypatch.setattr(gate, "locate", lambda store, ref: ("ok", None, (src / ref).resolve()))
    real = gate.os.listdir
    monkeypatch.setattr(gate.os, "listdir", lambda d: ["caf\u00e9.md", "cafe\u0301.md"]
                        if str(d).endswith("notes") else real(d))
    assert gate._canonical_ref(pstore, "notes/CAF\u00c9.md") == "notes/CAF\u00c9.md"


@pytest.mark.parametrize("before, after", [("caf\u00e9", "cafe\u0301"), ("cafe\u0301", "caf\u00e9")])
def test_a_unicode_only_rename_does_not_evade_a_rejection(pstore, src, before, after):
    commit_files(src, {"notes/%s-%s.md" % (before, n): NOTES["notes/session-%s.md" % n] for n in "ab"})
    run = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/%s-%s.md" % (before, n)) for n in "ab"])]).run
    review.decide(pstore, run, reject=["pattern-001"], confirm_as_person=True)
    for n in "ab":
        (src / "notes" / ("%s-%s.md" % (before, n))).rename(src / "notes" / ("%s-%s.md" % (after, n)))
    result = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/%s-%s.md" % (after, n)) for n in "ab"])])
    assert not result.items and "check 7" in result.rejected[0]["reasons"][0]


def test_an_accent_is_stored_as_git_lists_it(pstore, src):
    # On disk a letter and a mark. macOS opens the file by either spelling
    # and Git lists the composed one; elsewhere those are two names.
    split, composed = "notes/cafe\u0301-%s.md", "notes/caf\u00e9-%s.md"
    commit_files(src, {split % n: NOTES["notes/session-%s.md" % n] for n in "ab"})
    mac = (src / (composed % "a")).exists()
    run = curate.curate(pstore, "pattern", proposals=[add(evidence=[heading((composed if mac else split) % n)
                                                                    for n in "ab"])])
    stored = [e["ref"] for e in run.items[0]["evidence"]]
    assert stored == [(composed if mac else split) % n for n in "ab"]
    listed = git(src, "-c", "core.quotepath=off", "ls-files", "-z", "notes").split("\0")
    assert set(stored) <= set(listed)


def test_a_composed_name_is_used_only_for_the_same_file(pstore, src, monkeypatch):
    from tendmemory import gate

    ref = "notes/cafe\u0301.md"
    commit_files(src, {ref: "x"})
    monkeypatch.setattr(gate, "_same_file", lambda a, b: True)    # as on macOS
    assert gate._canonical_ref(pstore, ref) == "notes/caf\u00e9.md"
    monkeypatch.setattr(gate, "_same_file", lambda a, b: False)   # two files, as Linux allows
    assert gate._canonical_ref(pstore, ref) == ref


def test_subjects_that_slug_alike_get_distinct_ids(pstore):
    # Each add cites its own spans: the same spans under another subject
    # would be one change (#76).
    def lines(n):
        return [{"ref": "notes/session-%s.md" % s, "select": {"kind": "lines", "from": n, "to": n}} for s in "ab"]

    one = curate.curate(pstore, "pattern", proposals=[
        add(subject="project/a-b", claim="First claim.", evidence=lines(1)),
        add(subject="project/a/b", claim="Second claim.", evidence=lines(3))])
    targets = [i["target"] for i in one.items]
    assert len(targets) == 2 and len(set(targets)) == 2, one.rejected
    # An open add in an earlier run holds its id as well.
    later = curate.curate(pstore, "pattern", proposals=[add(subject="project/a--b", claim="Third claim.",
                                                            evidence=lines(5))])
    assert later.items[0]["target"] not in targets


def test_an_id_taken_between_accept_and_apply_does_not_free_the_subject(pstore):
    run = curate.curate(pstore, "pattern", proposals=[add()])
    rid = run.items[0]["target"]
    review.decide(pstore, run.run, accept=["pattern-001"], confirm_as_person=True)
    pstore.capture(basic_input(id=rid, subject="project/elsewhere"))
    again = curate.curate(pstore, "pattern", proposals=[add(claim="Prefer make test-fast.")])
    assert not again.items and "awaits review" in again.rejected[0]["reasons"][0]


@pytest.mark.parametrize("as_diff", [False, True])
def test_terminal_review_shows_each_add_span_and_its_selector(pstore, capsys, as_diff):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    args = ["--store", str(pstore.root), "review", run] + (["--format", "diff"] if as_diff else [])
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "selector: " in out and "Correction" in out
    assert "Use make test-fast, not the full suite, before each commit." in out
    assert "Again: run make test-fast before committing, never the full suite." in out


def test_terminal_review_reports_a_changed_span_instead_of_its_text(pstore, src, capsys):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    commit_files(src, {"notes/session-b.md": "# B\n\n## Correction\n\nSomething else now.\n"})
    assert main(["--store", str(pstore.root), "review", run]) == 0
    out = capsys.readouterr().out
    assert "source changed since the gate read it" in out and "Something else now." not in out


def test_terminal_review_truncates_a_long_span(pstore, src, capsys):
    from tendmemory.review import TERMINAL_SPAN_CHARS

    body = "Use make test-fast. " * 75
    for name in ("c", "d"):
        commit_files(src, {"notes/long-%s.md" % name: "# L\n\n## Correction\n\n%s\n" % body})
    run = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/long-c.md"), heading("notes/long-d.md")])]).run
    assert main(["--store", str(pstore.root), "review", run]) == 0
    out = capsys.readouterr().out
    assert "[truncated at %d of" % TERMINAL_SPAN_CHARS in out


# ------------------------------------------------------------ review round 6


@pytest.mark.parametrize("readers", [["agent:other"], []])
def test_the_plan_leaves_out_records_restricted_to_readers(pstore, capsys, readers):
    from conftest import hand_write

    pstore.capture(basic_input(id="open"))
    pstore.capture(basic_input(id="kept-private", subject="project/private/thing", claim="A restricted claim."))
    hand_write(pstore, "records", dict(pstore._parent("kept-private"), access={"readers": readers}), commit=True)
    assert main(["--store", str(pstore.root), "curate", "pattern", "--plan"]) == 0
    text = capsys.readouterr().out
    assert [e["id"] for e in json.loads(text)["selection"]] == ["open"]
    assert "A restricted claim." not in text and "kept-private" not in text


def test_the_same_text_elsewhere_in_a_rejected_file_is_the_same_passage(pstore, src):
    commit_files(src, {"notes/twin-a.md": "Use make test-fast.\nbetween\nUse make test-fast.\n",
                       "notes/twin-b.md": "Run make test-fast first.\nDeploy from main.\n"})
    line = lambda ref, n: {"ref": ref, "select": {"kind": "lines", "from": n, "to": n}}  # noqa: E731
    run = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        line("notes/twin-a.md", 1), line("notes/twin-b.md", 1)])]).run
    review.decide(pstore, run, reject=["pattern-001"], confirm_as_person=True)
    # A rejection binds text to its file, not a position: the identical text
    # at line 3 is the same passage (an accepted limit, DESIGN 51), as are a
    # true replay and one padded from the same files.
    for evidence in ([line("notes/twin-a.md", 3), line("notes/twin-b.md", 2)],
                     [line("notes/twin-a.md", 1), line("notes/twin-b.md", 1)],
                     [line("notes/twin-a.md", 1), line("notes/twin-b.md", 2)]):
        replay = curate.curate(pstore, "pattern", proposals=[add(subject="project/other/twin", evidence=evidence)])
        assert not replay.items and "check 7" in replay.rejected[0]["reasons"][0]


def test_terminal_review_escapes_control_and_bidi_characters_in_a_span(pstore, src, capsys):
    hostile = "Use make test-fast\x1b[2K and \u202e reversed."
    for name in ("e", "f"):
        commit_files(src, {"notes/ctl-%s.md" % name: "# C\n\n## Correction\n\n%s\n" % hostile})
    run = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/ctl-e.md"), heading("notes/ctl-f.md")])]).run
    assert main(["--store", str(pstore.root), "review", run]) == 0
    out = capsys.readouterr().out
    assert "span (re-read now" in out and "reversed." in out
    assert "\x1b" not in out and "\u202e" not in out


# ------------------------------------------------------------ review round 7


def test_a_replay_through_another_selector_over_the_same_text_is_refused(pstore):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    review.decide(pstore, run, reject=["pattern-001"], confirm_as_person=True)
    # Line 5 of each file is exactly the text the Correction heading selects.
    by_lines = [{"ref": "notes/session-%s.md" % f, "select": {"kind": "lines", "from": 5, "to": 5}} for f in "ab"]
    result = curate.curate(pstore, "pattern", proposals=[add(subject="project/other/lines", evidence=by_lines)])
    assert not result.items and "check 7" in result.rejected[0]["reasons"][0]


# ------------------------------------------------------------ review round 8


def test_the_plan_leaves_out_a_record_that_inherits_a_reader_list(pstore, capsys):
    from conftest import hand_write

    pstore.config_change("modules.access-inheritance", "on")
    pstore.capture(basic_input(id="open"))
    parent = pstore.capture(basic_input(id="guarded", subject="project/guarded/base", readers=["agent:x"])).id
    child = dict(pstore._parent(parent), id="derived-claim", subject="project/guarded/derived",
                 claim="A claim derived from a guarded record.", derived_from=[parent])
    child.pop("access", None)
    hand_write(pstore, "records", child, commit=True)
    assert "access" not in pstore._parent("derived-claim")
    assert main(["--store", str(pstore.root), "curate", "pattern", "--plan"]) == 0
    text = capsys.readouterr().out
    assert [e["id"] for e in json.loads(text)["selection"]] == ["open"]
    assert "derived from a guarded" not in text


def test_a_canonical_name_with_personal_data_is_never_stored(pstore, monkeypatch):
    from tendmemory import gate

    real = gate._canonical_ref
    monkeypatch.setattr(gate, "_canonical_ref", lambda store, ref: "notes/mail-%s.md" % EMAIL
                        if ref.endswith("session-b.md") else real(store, ref))
    result = curate.curate(pstore, "pattern", proposals=[add()])
    assert [e["ref"] for e in result.items[0]["evidence"]] == ["notes/session-a.md", "notes/session-b.md"]
    stored = (pstore.root / "proposals" / result.run / "proposals.json").read_text(encoding="utf-8")
    assert EMAIL not in stored


def test_an_add_over_the_cap_is_refused_before_its_spans_are_read(pstore, src, monkeypatch):
    from tendmemory import reader

    pstore.config_change("curation.proposals", "1")
    commit_files(src, {"notes/session-c.md": "# C\n\n## Correction\n\nAnother.\n",
                       "notes/session-d.md": "# D\n\n## Correction\n\nAnother.\n"})
    real, read = reader.SourceRoot.read, []

    def counting(self, ref, *args, **kwargs):
        read.append(ref)
        return real(self, ref, *args, **kwargs)

    monkeypatch.setattr(reader.SourceRoot, "read", counting)
    other = add(subject="project/other/thing", claim="Something else recurs.",
                evidence=[heading("notes/session-c.md"), heading("notes/session-d.md")])
    result = curate.curate(pstore, "pattern", proposals=[add(), other])
    assert len(result.items) == 1 and "pass cap" in result.rejected[0]["reasons"][0]
    assert not any("session-c" in r or "session-d" in r for r in read)


# ------------------------------------------------------------ review round 9


@pytest.mark.parametrize("path", [
    '$.contacts["ops\\u0040example\\u002ecom"]',
    '$.contacts["ops\\u0040example.com"]',
    '$.contacts["plain\\u0020key"]',
])
def test_a_backslash_in_an_add_selector_is_refused(pstore, src, path):
    commit_files(src, {"notes/contacts.json": json.dumps({"contacts": {EMAIL: "Use make test-fast.",
                                                                       "plain key": "Use make test-fast."}})})
    result = curate.curate(pstore, "pattern", proposals=[add(evidence=[
        heading("notes/session-a.md"), {"ref": "notes/contacts.json", "select": {"kind": "json_path", "path": path}}])])
    assert not result.items and "may not contain a backslash" in result.rejected[0]["reasons"][0]
    stored = (pstore.root / "proposals" / result.run / "proposals.json").read_text(encoding="utf-8")
    assert EMAIL not in stored and "u0040" not in stored and "contacts" not in stored


def test_a_follow_up_on_a_refused_add_never_flags_the_record_that_took_its_id(pstore):
    from tendmemory import follow_up

    run = curate.curate(pstore, "pattern", proposals=[add()])
    rid = run.items[0]["target"]
    decision = review.decide(pstore, run.run, accept=["pattern-001"], confirm_as_person=True)
    pstore.capture(basic_input(id=rid, subject="project/elsewhere"))
    assert review.apply(pstore, run.run, decision["review_sha256"]).refused
    with pytest.raises(StoreError, match="cannot take a follow-up flag"):
        follow_up.request(pstore, run.run, "pattern-001", confirm_as_person=True)
    from tendmemory.proposals import open_flags

    assert not open_flags(pstore).get(rid)


# ------------------------------------------------------------ review round 10


def test_refused_adds_count_against_the_cap_so_a_pass_reads_a_bounded_number(pstore, src, monkeypatch):
    from tendmemory import reader

    pstore.config_change("curation.proposals", "1")
    commit_files(src, {"notes/session-%s.md" % f: "# %s\n\n## Correction\n\nAnother.\n" % f.upper() for f in "cdef"})
    real, read = reader.SourceRoot.read, []

    def counting(self, ref, *args, **kwargs):
        read.append(ref)
        return real(self, ref, *args, **kwargs)

    monkeypatch.setattr(reader.SourceRoot, "read", counting)
    refused = add(evidence=[heading("notes/session-a.md")])  # one place: the gate refuses it
    later = [add(subject="project/other/%s" % p, claim="Something else recurs.",
                 evidence=[heading("notes/session-%s.md" % p[0]), heading("notes/session-%s.md" % p[1])])
             for p in ("cd", "ef")]
    result = curate.curate(pstore, "pattern", proposals=[refused] + later)
    assert not result.items
    assert [("pass cap" in r["reasons"][0]) for r in result.rejected] == [False, True, True]
    assert not any(f in r for r in read for f in ("session-c", "session-d", "session-e", "session-f"))


# ------------------------------------------------------------ review round 12


def test_a_subject_that_spells_a_phone_id_is_refused_and_never_stored(pstore):
    result = curate.curate(pstore, "pattern", proposals=[add(subject="415/555/0123")])
    assert not result.items and "record id generated from the subject" in result.rejected[0]["reasons"][0]
    stored = (pstore.root / "proposals" / result.run / "proposals.json").read_text(encoding="utf-8")
    assert "415-555-0123" not in stored and "415/555/0123" not in stored
    log = pstore.root / "rejections.jsonl"
    assert not log.exists() or "415-555-0123" not in log.read_text(encoding="utf-8")


@pytest.fixture
def registered(pstore):
    from test_source_registry import REGISTRY

    (pstore.root / "sources.yaml").write_text(REGISTRY, encoding="utf-8", newline="\n")
    pending = pstore.registry_approve()
    pstore.config_confirm(pending["request_id"], confirm_as_person=True)
    return pstore


@pytest.mark.parametrize("spelled", ["ops/approvals.md", "OPS/Approvals.md"])
def test_evidence_authority_is_classified_on_the_stored_spelling(registered, src, spelled):
    from conftest import ACME_ROW

    if not (src / spelled).exists():
        pytest.skip("this file system is case-sensitive")
    row = {"ref": spelled, "select": dict(ACME_ROW), "quote": "| Acme Hosting | Pending | 2026-10-05 |"}
    # The claim lies in a structured field of the registered row.
    result = curate.curate(registered, "pattern", proposals=[add(
        subject="vendor/acme-hosting/approval-status", claim="Pending",
        evidence=[row, heading("notes/session-b.md")])])
    [item] = result.items
    assert [(e["ref"], e["authority"]) for e in item["evidence"]] == [
        ("ops/approvals.md", "system_of_record"), ("notes/session-b.md", "agent_report")]


# ------------------------------------------------------------ review round 13


@pytest.mark.parametrize("bad_ref", [["x"], {"ref": "notes/session-a.md"}])
def test_a_non_string_stored_ref_refuses_that_run_and_later_passes_still_run(pstore, bad_ref):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    _tamper(pstore, run, _first(lambda i: i["evidence"][1].update(ref=bad_ref)))
    with pytest.raises(ProposalError):
        load_run(pstore, run)
    later = curate.curate(pstore, "pattern", proposals=[add(subject="project/other/after", claim="Another one.")])
    assert [i["action"] for i in later.items] == ["add"]


def test_outcomes_for_a_refused_add_point_to_the_curator_not_a_follow_up(pstore):
    from tendmemory import follow_up

    run = curate.curate(pstore, "pattern", proposals=[add()])
    decision = review.decide(pstore, run.run, accept=["pattern-001"], confirm_as_person=True)
    pstore.capture(basic_input(id=run.items[0]["target"], subject="project/elsewhere"))
    assert review.apply(pstore, run.run, decision["review_sha256"]).refused
    text = follow_up.render(follow_up.outcomes(pstore, run.run))
    assert "run the pattern curator again" in text and "--follow-up ITEM" not in text


@pytest.mark.parametrize("bad_ref", [["x"], {"ref": "notes/session-a.md"}])
def test_the_add_shape_check_refuses_a_non_string_ref_without_raising(pstore, bad_ref):
    from tendmemory.pattern import add_shape_ok

    item = curate.curate(pstore, "pattern", proposals=[add()]).items[0]
    item["evidence"][1]["ref"] = bad_ref
    assert add_shape_ok(item) is False


# ------------------------------------------------------------ one change, any subject (#76)

OTHER = "project/infra/commit-checks"


def test_a_reworded_subject_is_one_change_in_the_same_pass(pstore):
    result = curate.curate(pstore, "pattern", proposals=[add(), add(subject=OTHER)])
    assert [i["record"]["subject"] for i in result.items] == [SUBJECT]
    assert "same evidence awaits review in this pass" in result.rejected[0]["reasons"][0]


def test_a_reworded_subject_is_one_change_while_the_first_is_undecided(pstore):
    first = curate.curate(pstore, "pattern", proposals=[add()])
    for decide in (False, True):
        if decide:
            # Accepted and not yet applied is still open.
            review.decide(pstore, first.run, accept=["pattern-001"], confirm_as_person=True)
        again = curate.curate(pstore, "pattern", proposals=[add(subject=OTHER)])
        assert not again.items
        assert again.rejected[0]["reasons"] == ["an add with the same evidence awaits review in %s" % first.run]


def test_a_reworded_subject_is_one_change_after_the_first_applied(pstore):
    first = curate.curate(pstore, "pattern", proposals=[add()])
    assert accept_and_apply(pstore, first.run).applied == ["pattern-001"]
    again = curate.curate(pstore, "pattern", proposals=[add(subject=OTHER)])
    assert not again.items
    assert again.rejected[0]["reasons"] == [
        "an add with the same evidence applied in %s and its record is active" % first.run]


def _twin(store, monkeypatch, subject=OTHER):
    """A twin curated before the span rule existed: with it off for one
    pass, the same spans are kept under another subject."""
    from tendmemory import proposals

    with monkeypatch.context() as m:
        m.setattr(proposals, "repeats", lambda *args: False, raising=False)
        twin = curate.curate(store, "pattern", proposals=[add(subject=subject)])
    assert [i["record"]["subject"] for i in twin.items] == [subject], twin.rejected
    return twin


def test_two_accepted_twins_write_one_record(pstore, monkeypatch):
    first = curate.curate(pstore, "pattern", proposals=[add()])
    twin = _twin(pstore, monkeypatch)
    one = review.decide(pstore, first.run, accept=["pattern-001"], confirm_as_person=True)
    two = review.decide(pstore, twin.run, accept=["pattern-001"], confirm_as_person=True)
    assert review.apply(pstore, first.run, one["review_sha256"]).applied == ["pattern-001"]
    result = review.apply(pstore, twin.run, two["review_sha256"])
    assert not result.applied and result.refused[0]["reasons"] == [
        "an add with the same evidence applied in %s and its record is active" % first.run]


def test_rejecting_a_wider_twin_does_not_stop_the_accepted_add(pstore, src):
    commit_files(src, {"notes/session-c.md": "# C\n\n## Correction\n\nUse make test-fast once more.\n"})
    first = curate.curate(pstore, "pattern", proposals=[add()])
    wider = curate.curate(pstore, "pattern", proposals=[add(subject=OTHER, evidence=[
        heading("notes/session-a.md"), heading("notes/session-b.md"), heading("notes/session-c.md")])])
    # Kept: it cites a file the open add does not.
    assert [i["record"]["subject"] for i in wider.items] == [OTHER], wider.rejected
    decision = review.decide(pstore, first.run, accept=["pattern-001"], confirm_as_person=True)
    review.decide(pstore, wider.run, reject=["pattern-001"], confirm_as_person=True)
    assert review.apply(pstore, first.run, decision["review_sha256"]).applied == ["pattern-001"]


def test_rejecting_a_stale_add_does_not_stop_its_fresh_replacement(pstore, src):
    stale = curate.curate(pstore, "pattern", proposals=[add()])
    decision = review.decide(pstore, stale.run, accept=["pattern-001"], confirm_as_person=True)
    commit_files(src, {"notes/session-b.md": "# B\n\n## Correction\n\nStill make test-fast, now said again.\n"})
    assert [s["id"] for s in review.apply(pstore, stale.run, decision["review_sha256"]).stale] == ["pattern-001"]
    # A fresh span in one file, the first add's unchanged span in the other.
    fresh = curate.curate(pstore, "pattern", proposals=[add(subject=OTHER)])
    assert [i["record"]["subject"] for i in fresh.items] == [OTHER], fresh.rejected
    review.decide(pstore, stale.run, reject=["pattern-001"], confirm_as_person=True)
    accepted = review.decide(pstore, fresh.run, accept=["pattern-001"], confirm_as_person=True)
    assert review.apply(pstore, fresh.run, accepted["review_sha256"]).applied == ["pattern-001"]


def test_a_reopened_add_and_its_replacement_write_one_record(pstore, monkeypatch):
    first = curate.curate(pstore, "pattern", proposals=[add()])
    decision = review.decide(pstore, first.run, accept=["pattern-001"], confirm_as_person=True)
    holder = pstore.capture(basic_input(id="holder", subject=SUBJECT)).id
    assert review.apply(pstore, first.run, decision["review_sha256"]).refused
    twin = _twin(pstore, monkeypatch)
    retract = curate.write_request_run(pstore, "retract", {
        "action": "retract", "target": holder, "base_sha256": record_digest(pstore, holder),
        "kind": "never_true", "reason": "Not true.", "evidence": []}).run
    done = review.decide(pstore, retract, accept=["retract-001"], statements={"retract-001": "Never true."},
                         confirm_as_person=True)
    assert review.apply(pstore, retract, done["review_sha256"]).applied
    # The failed add is open to a new decision; both are accepted now.
    again = review.decide(pstore, first.run, accept=["pattern-001"], confirm_as_person=True)
    other = review.decide(pstore, twin.run, accept=["pattern-001"], confirm_as_person=True)
    applied = [review.apply(pstore, first.run, again["review_sha256"]).applied,
               review.apply(pstore, twin.run, other["review_sha256"]).applied]
    assert applied == [["pattern-001"], []]


def _narrow_and_wide(store, src):
    commit_files(src, {"notes/session-c.md": "# C\n\n## Correction\n\nUse make test-fast once more.\n"})
    narrow = curate.curate(store, "pattern", proposals=[add()])
    wide = curate.curate(store, "pattern", proposals=[add(subject=OTHER, evidence=[
        heading("notes/session-a.md"), heading("notes/session-b.md"), heading("notes/session-c.md")])])
    # Kept at curate: it cites a file the open add does not.
    assert [i["record"]["subject"] for i in wide.items] == [OTHER], wide.rejected
    reviews = {run.run: review.decide(store, run.run, accept=["pattern-001"], confirm_as_person=True)
               for run in (narrow, wide)}
    return narrow.run, wide.run, reviews


@pytest.mark.parametrize("wide_first", [False, True])
def test_a_wider_twin_and_its_narrower_one_write_one_record_in_either_order(pstore, src, wide_first):
    narrow, wide, reviews = _narrow_and_wide(pstore, src)
    first, second = (wide, narrow) if wide_first else (narrow, wide)
    assert review.apply(pstore, first, reviews[first]["review_sha256"]).applied == ["pattern-001"]
    result = review.apply(pstore, second, reviews[second]["review_sha256"])
    assert not result.applied and result.refused[0]["reasons"] == [
        "an add with the same evidence applied in %s and its record is active" % first]


@pytest.mark.parametrize("evidence", [
    [heading("notes/session-a.md"), heading("notes/session-b.md"), heading("notes/session-c.md")],
    # Shares one span, cites every file the applied add does and one more.
    [heading("notes/session-a.md"), {"ref": "notes/session-b.md", "select": {"kind": "lines", "from": 1, "to": 1}},
     heading("notes/session-c.md")],
], ids=["covers-every-span", "shares-one-span"])
def test_curate_refuses_a_wider_add_apply_would_refuse(pstore, src, evidence):
    commit_files(src, {"notes/session-c.md": "# C\n\n## Correction\n\nUse make test-fast once more.\n"})
    first = curate.curate(pstore, "pattern", proposals=[add()])
    record = accept_and_apply(pstore, first.run)
    assert record.applied == ["pattern-001"]
    wider = add(subject=OTHER, evidence=evidence)
    result = curate.curate(pstore, "pattern", proposals=[wider])
    assert not result.items and result.rejected[0]["reasons"] == [
        "an add with the same evidence applied in %s and its record is active" % first.run]
    # Retracting the record frees the evidence, as it does at apply.
    target = first.items[0]["target"]
    run = curate.write_request_run(pstore, "retract", {
        "action": "retract", "target": target, "base_sha256": record_digest(pstore, target),
        "kind": "never_true", "reason": "Not true.", "evidence": []}).run
    done = review.decide(pstore, run, accept=["retract-001"], statements={"retract-001": "Never true."},
                         confirm_as_person=True)
    assert review.apply(pstore, run, done["review_sha256"]).applied
    again = curate.curate(pstore, "pattern", proposals=[dict(wider, record={
        "subject": OTHER, "claim": "Run make test-fast first."})])
    assert [i["record"]["subject"] for i in again.items] == [OTHER], again.rejected


def test_twins_accepted_in_one_review_write_one_record(pstore, monkeypatch):
    from tendmemory import proposals

    with monkeypatch.context() as m:
        m.setattr(proposals, "repeats", lambda *args: False, raising=False)
        both = curate.curate(pstore, "pattern", proposals=[add(), add(subject=OTHER)])
    assert [i["record"]["subject"] for i in both.items] == [SUBJECT, OTHER], both.rejected
    decision = review.decide(pstore, both.run, accept=["pattern-001", "pattern-002"], confirm_as_person=True)
    result = review.apply(pstore, both.run, decision["review_sha256"])
    assert result.applied == ["pattern-001"]
    assert [r["id"] for r in result.refused] == ["pattern-002"] and result.refused[0]["reasons"] == [
        "an add with the same evidence applied in %s and its record is active" % both.run]


B2 = {"ref": "notes/session-b.md", "select": {"kind": "lines", "from": 1, "to": 1}}


def _accept_both(store, first, second):
    return {run: review.decide(store, run, accept=["pattern-001"], confirm_as_person=True)
            for run in (first, second)}


def _apply_in_order(store, runs, reviews):
    return [review.apply(store, run, reviews[run]["review_sha256"]) for run in runs]


@pytest.mark.parametrize("b_first", [False, True])
def test_an_add_sharing_a_span_with_one_citing_a_new_file_writes_one_record(pstore, src, b_first):
    # A cites a1, b1; B (reworded) cites a1, b2 and c1. Curate keeps B for
    # its new file; apply writes one of them whichever applies first.
    commit_files(src, {"notes/session-c.md": "# C\n\n## Correction\n\nUse make test-fast once more.\n"})
    a = curate.curate(pstore, "pattern", proposals=[add()])
    b = curate.curate(pstore, "pattern", proposals=[add(subject=OTHER, evidence=[
        heading("notes/session-a.md"), B2, heading("notes/session-c.md")])])
    assert [i["record"]["subject"] for i in b.items] == [OTHER], b.rejected
    order = [b.run, a.run] if b_first else [a.run, b.run]
    first, second = _apply_in_order(pstore, order, _accept_both(pstore, a.run, b.run))
    assert first.applied == ["pattern-001"] and not second.applied
    assert second.refused[0]["reasons"] == [
        "an add with the same evidence applied in %s and its record is active" % order[0]]


@pytest.mark.parametrize("b_first", [False, True])
def test_adds_sharing_a_span_in_the_same_files_write_one_record(pstore, monkeypatch, b_first):
    from tendmemory import proposals

    a = curate.curate(pstore, "pattern", proposals=[add()])
    with monkeypatch.context() as m:
        # Curate would refuse B against the open A; made as a pre-existing twin.
        m.setattr(proposals, "repeats", lambda *args: False, raising=False)
        b = curate.curate(pstore, "pattern", proposals=[add(subject=OTHER, evidence=[
            heading("notes/session-a.md"), B2])])
    assert [i["record"]["subject"] for i in b.items] == [OTHER], b.rejected
    order = [b.run, a.run] if b_first else [a.run, b.run]
    first, second = _apply_in_order(pstore, order, _accept_both(pstore, a.run, b.run))
    assert first.applied == ["pattern-001"] and not second.applied
    assert "applied in %s" % order[0] in second.refused[0]["reasons"][0]


@pytest.mark.parametrize("state", ["this pass", "open", "applied"])
def test_other_evidence_under_any_subject_is_still_its_own_change(pstore, src, state):
    commit_files(src, {"notes/session-c.md": "# C\n\n## Correction\n\nUse make test-fast once more.\n",
                       "notes/session-d.md": "# D\n\n## Deploy\n\nDeploy from main only.\n",
                       "notes/session-e.md": "# E\n\n## Deploy\n\nDeploy from main only, again.\n"})
    other = add(subject=OTHER, claim="Deploy from main only.",
                evidence=[heading("notes/session-d.md", "Deploy"), heading("notes/session-e.md", "Deploy")])
    # Shares a span with the first add, but cites a file it did not.
    new_file = add(subject="project/infra/fast-tests", evidence=[heading("notes/session-a.md"),
                                                                 heading("notes/session-c.md")])
    if state == "this pass":
        result = curate.curate(pstore, "pattern", proposals=[add(), other, new_file])
        assert [i["record"]["subject"] for i in result.items] == [SUBJECT, OTHER, "project/infra/fast-tests"]
        return
    first = curate.curate(pstore, "pattern", proposals=[add()])
    if state == "applied":
        assert accept_and_apply(pstore, first.run).applied == ["pattern-001"]
    result = curate.curate(pstore, "pattern", proposals=[other, new_file])
    assert [i["record"]["subject"] for i in result.items] == [OTHER, "project/infra/fast-tests"], result.rejected


def test_a_stored_ref_the_file_system_cannot_encode_keeps_its_spelling(pstore, monkeypatch):
    """An edited old run must not stop a later pattern pass."""
    import pathlib

    resolve = pathlib.Path.resolve

    def unencodable(self, strict=False):
        if "\ud800" in str(self):
            raise UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed")
        return resolve(self, strict)

    item = add(evidence=[heading("notes/\ud800.md"), heading("NOTES/session-b.md")])
    monkeypatch.setattr(pathlib.Path, "resolve", unencodable)
    assert [e["ref"] for e in gate.respell(pstore, item)["evidence"]] == ["notes/\ud800.md", "notes/session-b.md"]


def test_an_edited_unencodable_ref_does_not_refuse_an_unrelated_add(pstore, src):
    run = curate.curate(pstore, "pattern", proposals=[add()]).run
    review.decide(pstore, run, reject=["pattern-001"], confirm_as_person=True)
    path = pstore.root / "proposals" / run / "proposals.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["items"][0]["evidence"][0]["ref"] = "notes/\ud800.md"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_run(pstore, run)  # still passes the stored shape checks
    entry, = rejections(pstore)
    assert proposals_module._respelled_rejection(pstore, entry) == []
    for name in ("c", "d"):
        commit_files(src, {"notes/session-%s.md" % name: "# %s\n\n## Correction\n\nUse tabs in %s.\n" % (name, name)})
    other = curate.curate(pstore, "pattern", proposals=[add(subject="project/style/tabs", evidence=[
        heading("notes/session-c.md"), heading("notes/session-d.md")])])
    assert len(other.items) == 1, other.rejected


def test_a_name_that_now_leads_to_another_file_is_not_a_case_rename(pstore, monkeypatch):
    monkeypatch.setattr(gate, "_stored_ref", lambda store, ref: {
        "notes/session-a.md": "notes/other.md", "notes/session-b.md": "Notes/Session-B.md"}[ref])
    item = add(evidence=[heading("notes/session-a.md"), heading("notes/session-b.md")])
    assert [e["ref"] for e in gate.respell(pstore, item)["evidence"]] == ["notes/session-a.md", "Notes/Session-B.md"]


def test_an_add_that_needs_more_reads_than_the_budget_is_refused_unread(pstore, monkeypatch):
    from tendmemory.reader import SourceRoot

    pstore.config_change("curation.source_reads", "1")
    calls, real = [], SourceRoot.read
    monkeypatch.setattr(SourceRoot, "read",
                        lambda self, ref, subject=None: calls.append(ref) or real(self, ref, subject))
    result = curate.curate(pstore, "pattern", proposals=[add()])
    assert not result.items and "curation.source_reads" in result.rejected[0]["reasons"][0]
    assert calls == []


# ------------------------------------------------------------ what a refusal tells the runtime (issue 74)


def _covered(store, how):
    if how == "sensitive":
        from test_store_sensitive import sensitive_input

        store.capture(sensitive_input(subject=SUBJECT))
    elif how == "readers":
        store.capture(basic_input(id="held", subject=SUBJECT, readers=["agent:ops"]))
    elif how == "retracted-readers":
        _retracted(store, readers=["agent:ops"])
    else:
        from test_store_sensitive import sensitive_input

        rid = store.capture(sensitive_input(claim=CLAIM)).id
        store.erase(rid, block_recapture=True, confirm_as_person=True)


def _retracted(store, id="held", **extra):
    rid = store.capture(basic_input(id=id, claim=CLAIM, **extra)).id
    run = curate.retract(store, rid, "withdrawn")
    item = run.items[0]["id"]
    out = review.decide(store, run.run, accept=[item], statements={item: "I no longer want this."},
                        confirm_as_person=True)
    assert review.apply(store, run.run, out["review_sha256"]).applied == [item]


@pytest.mark.parametrize("how", ["sensitive", "readers", "retracted-readers", "erased"])
def test_a_refusal_does_not_say_which_hidden_thing_covers_an_add(pstore, how):
    _covered(pstore, how)
    result = curate.curate(pstore, "pattern", proposals=[add()])
    assert not result.items and result.rejected[0]["reasons"] == [pattern.COVERED]
    # A person applying one is told which it is.
    assert pattern.holder_problem(pstore, add()["record"]) not in (None, pattern.COVERED)


@pytest.mark.parametrize("how", [None, "sensitive", "readers"])
def test_a_reason_the_runtime_may_read_hides_that_something_else_covers_the_add(pstore, how):
    _retracted(pstore, **({} if how is None else {"subject": "other/place"}))
    if how:
        pstore.capture(_hidden_holder(how))
    result = curate.curate(pstore, "pattern", proposals=[add()])
    assert result.rejected[0]["reasons"] == ["a retracted record held this claim; it is not added again"]


@pytest.mark.parametrize("hidden", ["a-hidden", "z-hidden"])
def test_a_hidden_retraction_does_not_change_the_reason_a_readable_one_gives(pstore, hidden):
    from tendmemory.recordfile import render_record_file, split_record_file

    _retracted(pstore)
    path = pstore.root / "history" / "held.md"
    record, body = split_record_file(path.read_text(encoding="utf-8"))
    record.update(id=hidden, subject="other/place", access={"readers": ["agent:ops"]})
    (path.parent / (hidden + ".md")).write_text(render_record_file(record, body), encoding="utf-8", newline="\n")
    assert sorted(rid for rid, _ in pstore.retracted_claims(CLAIM)) == sorted(["held", hidden])
    assert pattern.holder_problem(pstore, add()["record"], for_runtime=True).startswith("a retracted record held")


def test_a_readable_file_with_the_same_id_does_not_vouch_for_a_hidden_retraction(pstore):
    _covered(pstore, "retracted-readers")
    from conftest import hand_write

    hand_write(pstore, "records", dict(pstore.load(pstore.capture(basic_input(id="plain", subject="x/plain")).id)[1],
                                       id="held", subject="x/held"))
    assert pattern.holder_problem(pstore, add()["record"], for_runtime=True) == pattern.COVERED


def _hidden_holder(how):
    from test_store_sensitive import sensitive_input

    return sensitive_input(subject=SUBJECT) if how == "sensitive" else basic_input(
        id="holder", subject=SUBJECT, readers=["agent:ops"])


def test_a_refusal_still_names_a_record_the_runtime_can_read(pstore):
    _retracted(pstore)
    result = curate.curate(pstore, "pattern", proposals=[add()])
    assert "a retracted record held this claim" in result.rejected[0]["reasons"][0]


def test_an_applied_add_names_the_runtime_that_proposed_it(pstore):
    run = curate.curate(pstore, "pattern", proposals=[add()])
    applier = type(pstore)(pstore.root, clock=pstore.clock, runtime="person-cli")
    assert accept_and_apply(applier, run.run).applied == ["pattern-001"]
    record = applier._parent(run.items[0]["target"])
    assert record["created_by"]["runtime"] == "test-runtime" and record["created_by"]["run_id"] == run.run
