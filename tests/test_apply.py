"""Review and a separate apply (DESIGN section 5, Review and Apply; section 4,
review dates; section 6, supersede and retract).

Tests named test_NN_* implement DESIGN section 9 conformance test NN, or the
part of it this slice reaches."""
import json
import subprocess
from datetime import timedelta

import pytest

from tendmemory import curate, person, review
from tendmemory.person import PersonRequired
from tendmemory.proposals import digest, file_digest, load_run, record_digest
from tendmemory.recall import recall
from tendmemory.store import StoreError

from conftest import ACME_ROW, REGISTER, basic_input, selected_input, store_on, write_files

APPROVED = REGISTER.replace("| Acme Hosting | Pending | 2026-10-05 |", "| Acme Hosting | Approved | 2026-11-30 |")
APPROVED_ROW = "| Acme Hosting | Approved | 2026-11-30 |"
NEW_CLAIM = "The Acme Hosting migration was approved on 2026-11-30."


@pytest.fixture
def at_terminal(monkeypatch):
    asked = {}

    def ask(prompt):
        asked["prompt"] = prompt
        return prompt.split("Type ", 1)[1].split(" to confirm", 1)[0]

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", ask)
    return asked


@pytest.fixture
def mstore(tmp_path, clock, src):
    """A minimal store (authority off) on the src repository."""
    return store_on(tmp_path, clock, src, "minimal")


def sup(store, rid, **over):
    p = {"action": "supersede", "target": rid, "base_sha256": record_digest(store, rid),
         "reasoning": "The register shows Approved.", "confidence": "high",
         "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW), "quote": APPROVED_ROW}],
         "valid_to": "2026-12-07", "successor": {"claim": NEW_CLAIM}}
    p.update(over)
    return p


def supersede_run(store, src):
    rid = store.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    run = curate.curate(store, "rot", proposals=[sup(store, rid)]).run
    return rid, run


def item_ids(store, run, action=None):
    return [i["id"] for i in load_run(store, run)["items"] if action is None or i["action"] == action]


def apply_receipts(store):
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((store.root / "receipts").glob("*-apply.json"))]


# ------------------------------------------------------------ review


def test_review_needs_a_person_and_writes_nothing_without_one(mstore, src):
    rid, run = supersede_run(mstore, src)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=mstore.root, capture_output=True, text=True).stdout
    with pytest.raises(PersonRequired):
        review.decide(mstore, run, accept=["rot-002"], confirm_as_person=True)
    with pytest.raises(PersonRequired):
        review.decide(mstore, run, accept=["rot-002"], confirm_as_person=False)
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=mstore.root, capture_output=True,
                          text=True).stdout == head
    assert not (mstore.root / "proposals" / run / "decisions").exists()


def test_review_records_each_item_as_shown_with_its_digest(mstore, src, at_terminal):
    rid, run = supersede_run(mstore, src)
    [sid] = item_ids(mstore, run, "supersede")
    out = review.decide(mstore, run, accept=[sid], confirm_as_person=True)
    data = json.loads(out["path"].read_text(encoding="utf-8"))
    assert out["review_sha256"] == file_digest(out["path"])
    [entry] = data["accepted"]
    assert entry["id"] == sid and entry["digest"] == digest(entry["item"])
    assert data["by"] == "owner"
    assert run in at_terminal["prompt"]


def test_an_item_is_decided_once(mstore, src, at_terminal):
    rid, run = supersede_run(mstore, src)
    ids = item_ids(mstore, run)
    review.decide(mstore, run, reject=ids, confirm_as_person=True)
    with pytest.raises(StoreError, match="already decided"):
        review.decide(mstore, run, accept=ids, confirm_as_person=True)


def test_a_flag_writes_nothing_and_is_acknowledged_or_resolved(mstore, src, at_terminal):
    rid, run = supersede_run(mstore, src)
    flags = item_ids(mstore, run, "flag")
    assert flags  # rot's own digest comparison
    with pytest.raises(StoreError, match="flag"):
        review.decide(mstore, run, accept=flags, confirm_as_person=True)
    review.decide(mstore, run, acknowledge=flags, confirm_as_person=True)


def test_a_rejection_is_logged_with_ids_and_digests_only(mstore, src, at_terminal):
    rid, run = supersede_run(mstore, src)
    [sid] = item_ids(mstore, run, "supersede")
    review.decide(mstore, run, reject=[sid], confirm_as_person=True)
    lines = (mstore.root / "rejections.jsonl").read_text(encoding="utf-8").splitlines()
    entry = json.loads(lines[-1])
    assert entry["target"] == rid and entry["action"] == "supersede" and entry["item"] == sid
    assert "Acme" not in lines[-1] and "approved" not in lines[-1].lower()
    # Check 7: the same proposal is not raised again without new evidence.
    again = curate.curate(mstore, "rot", proposals=[sup(mstore, rid)])
    assert not [i for i in again.items if i["action"] == "supersede"]


def test_show_renders_items_and_the_diff_without_writing(mstore, src):
    rid, run = supersede_run(mstore, src)
    text = review.show(mstore, run)
    assert "supersede" in text and rid in text
    diff = review.show(mstore, run, fmt="diff")
    assert "+claim: " + NEW_CLAIM in diff or NEW_CLAIM in diff
    assert APPROVED_ROW in diff
    data = review.show(mstore, run, fmt="json")
    assert data["run"] == run


# ------------------------------------------------------------ apply: test 4


def accepted_supersede(store, src):
    rid, run = supersede_run(store, src)
    [sid] = item_ids(store, run, "supersede")
    out = review.decide(store, run, accept=[sid], confirm_as_person=True)
    return rid, run, sid, out


def test_04_apply_with_a_wrong_digest_is_refused(mstore, src, at_terminal):
    rid, run, sid, out = accepted_supersede(mstore, src)
    with pytest.raises(StoreError, match="digest"):
        review.apply(mstore, run, "0" * 64)
    assert mstore.get(rid).id == rid


def test_04_apply_of_a_payload_that_differs_from_the_reviewed_one_is_refused(mstore, src, at_terminal):
    rid, run, sid, out = accepted_supersede(mstore, src)
    data = json.loads(out["path"].read_text(encoding="utf-8"))
    data["accepted"][0]["item"]["successor"]["claim"] = "Something else entirely."
    out["path"].write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    result = review.apply(mstore, run, file_digest(out["path"]))
    assert result.applied == [] and result.refused and "differs" in result.refused[0]["reasons"][0]
    # Recomputing the item digest too does not help: it no longer matches the run.
    data["accepted"][0]["digest"] = digest(data["accepted"][0]["item"])
    out["path"].write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    result = review.apply(mstore, run, file_digest(out["path"]))
    assert result.applied == [] and result.refused
    assert mstore.get(rid).id == rid


def test_04_apply_to_a_target_that_changed_is_refused(mstore, src, at_terminal, clock):
    rid, run, sid, out = accepted_supersede(mstore, src)
    mstore.renew_by_person(rid, "2027-06-01", confirm_as_person=True)
    result = review.apply(mstore, run, out["review_sha256"])
    assert result.applied == [] and "base_sha256" in " ".join(result.refused[0]["reasons"])


def test_04_an_evidence_span_that_changed_since_review_comes_back_stale(mstore, src, at_terminal):
    rid, run, sid, out = accepted_supersede(mstore, src)
    write_files(src, {"ops/approvals.md": APPROVED.replace("2026-11-30", "2026-12-01")})
    result = review.apply(mstore, run, out["review_sha256"])
    assert result.applied == [] and result.stale[0]["id"] == sid
    assert result.stale[0]["new_read"][0]["ref"] == "ops/approvals.md"
    assert mstore.get(rid).id == rid


def test_04_two_applies_do_not_interleave(mstore, src, at_terminal):
    rid, run, sid, out = accepted_supersede(mstore, src)
    lock = mstore.root / ".git" / "tendmem.lock"
    lock.write_text("", encoding="utf-8")
    with pytest.raises(StoreError, match="locked"):
        review.apply(mstore, run, out["review_sha256"])
    lock.unlink()
    assert review.apply(mstore, run, out["review_sha256"]).applied == [sid]
    with pytest.raises(StoreError, match="already applied"):
        review.apply(mstore, run, out["review_sha256"])


# ------------------------------------------------------------ apply: supersede


def test_01_apply_supersede_moves_the_record_and_writes_a_successor_with_new_dates(mstore, src, at_terminal, clock):
    rid, run, sid, out = accepted_supersede(mstore, src)
    old = mstore.load(rid)[1]
    clock.state["now"] += timedelta(days=2)
    result = review.apply(mstore, run, out["review_sha256"])
    assert result.applied == [sid]
    d, retired, _ = mstore.load(rid)
    assert d == "history" and retired["status"] == "superseded"
    assert retired["valid_to"] == "2026-12-07"
    assert retired["review"] == old["review"]          # the superseded record keeps its fields
    succ_id = retired["superseded_by"]
    assert succ_id != rid
    d, succ, _ = mstore.load(succ_id)
    assert d == "records" and succ["claim"] == NEW_CLAIM and succ["supersedes"] == [rid]
    assert succ["subject"] == old["subject"]
    today = clock().date()
    assert succ["recorded_at"].startswith(today.isoformat())
    assert succ["review"]["next_review"] == (today + timedelta(days=90)).isoformat()
    # Not written: no evidence item is system_of_record or principal_statement.
    assert "last_verified" not in succ["review"]
    assert succ["sources"][0]["ref"] == "ops/approvals.md" and succ["sources"][0]["authority"] == "agent_report"
    # Test 1 and 9: no default read returns the old content; get redirects.
    got = mstore.get(rid)
    assert got.id == succ_id and got.record["claim"] == NEW_CLAIM
    hits = recall(mstore, "acme hosting migration").entries
    assert [h["id"] for h in hits] == [succ_id]
    assert "pending" not in json.dumps(hits).lower()


def test_apply_receipt_and_commit_hold_ids_and_counts_only(mstore, src, at_terminal):
    rid, run, sid, out = accepted_supersede(mstore, src)
    review.apply(mstore, run, out["review_sha256"])
    [receipt] = apply_receipts(mstore)
    assert receipt["run"] == run and receipt["applied"] == [sid] and receipt["review_sha256"] == out["review_sha256"]
    text = json.dumps(receipt) + subprocess.run(["git", "log", "-2", "--format=%B"], cwd=mstore.root,
                                                capture_output=True, text=True, encoding="utf-8").stdout
    assert "approved" not in text.lower() and "pending" not in text.lower()


def test_a_review_with_nothing_accepted_still_leaves_an_apply_record(mstore, src, at_terminal):
    rid, run = supersede_run(mstore, src)
    out = review.decide(mstore, run, reject=item_ids(mstore, run), confirm_as_person=True)
    result = review.apply(mstore, run, out["review_sha256"])
    assert result.applied == [] and apply_receipts(mstore)[0]["applied"] == []


def test_with_authority_on_a_supersede_reaches_apply_only_through_a_person(sstore, src, at_terminal):
    rid = sstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    run = curate.curate(sstore, "rot", proposals=[sup(sstore, rid)]).run
    data = load_run(sstore, run)
    downgraded = [i for i in data["items"] if i.get("downgraded_from") == "supersede"]
    assert len(downgraded) == 1 and not item_ids(sstore, run, "supersede")
    fid = downgraded[0]["id"]
    out = review.decide(sstore, run, resolve={fid: "supersede"}, successors={fid: NEW_CLAIM},
                        statements={fid: "The register is right: " + NEW_CLAIM},
                        confirm_as_person=True)
    result = review.apply(sstore, run, out["review_sha256"])
    assert result.applied == [fid]
    retired = sstore.load(rid)[1]
    succ = sstore.load(retired["superseded_by"])[1]
    # A stored statement reads as agent_report at most, which never
    # qualifies for last_verified (choice 86).
    assert "last_verified" not in succ["review"]
    assert succ["authority"] == "agent_report"   # the statement is not stored as a source
    assert sstore.get(succ["id"]).record is not None


def test_a_resolution_never_inherits_cited_records_as_evidence(sstore, src, at_terminal):
    rid = sstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": REGISTER.replace("Acme Hosting", "Acme Cloud")})
    run = curate.curate(sstore, "rot").run
    [fid] = item_ids(sstore, run, "flag")
    with pytest.raises(StoreError, match="resolution is one of"):
        review.decide(sstore, run, resolve={fid: "original"}, confirm_as_person=True)
    out = review.decide(sstore, run, resolve={fid: "retract:never_true"},
                        statements={fid: "That row was never about this."}, confirm_as_person=True)
    item = json.loads(out["path"].read_text(encoding="utf-8"))["accepted"][0]["item"]
    assert "cites" not in item and item["evidence"] == []
    assert review.apply(sstore, run, out["review_sha256"]).applied == [fid]
    assert sstore.load(rid)[1]["status"] == "retracted"


# ------------------------------------------------------------ apply: confirm


def test_apply_confirm_on_a_statement_moves_next_review_and_writes_no_last_verified(sstore, src, at_terminal,
                                                                                    clock):
    rid = sstore.capture(selected_input()).id
    before = sstore.load(rid)[1]["review"]
    p = {"action": "confirm", "target": rid, "base_sha256": record_digest(sstore, rid),
         "reasoning": "The register still shows Pending.",
         "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}
    run = curate.curate(sstore, "rot", proposals=[p]).run
    [cid] = item_ids(sstore, run, "confirm")
    assert load_run(sstore, run)["items"][0]["held_for_person"] is True
    clock.state["now"] += timedelta(days=10)
    out = review.decide(sstore, run, accept=[cid], statements={cid: "Still pending; I checked."},
                        confirm_as_person=True)
    assert review.apply(sstore, run, out["review_sha256"]).applied == [cid]
    after = sstore.load(rid)[1]["review"]
    today = clock().date()
    assert after["next_review"] == (today + timedelta(days=90)).isoformat()
    # The person's check moves the date; a statement the kernel recomputes
    # as agent_report is no qualifying source (choice 86).
    assert "last_verified" not in after and before.get("last_verified") is None


def test_renew_moves_next_review_only_and_never_last_verified(sstore, clock):
    rid = sstore.capture(selected_input()).id
    clock.state["now"] += timedelta(days=30)
    sstore.renew([rid])
    assert "last_verified" not in sstore.load(rid)[1]["review"]


# ------------------------------------------------------------ apply: others


def test_apply_down_weight_keeps_the_record_active(mstore, src, at_terminal):
    rid = mstore.capture(selected_input()).id
    p = {"action": "down_weight", "target": rid, "base_sha256": record_digest(mstore, rid), "factor": 0.4,
         "reason": "Rarely needed.", "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}
    run = curate.curate(mstore, "rot", proposals=[p]).run
    [did] = item_ids(mstore, run, "down_weight")
    out = review.decide(mstore, run, accept=[did], confirm_as_person=True)
    assert review.apply(mstore, run, out["review_sha256"]).applied == [did]
    d, rec, _ = mstore.load(rid)
    assert d == "records" and rec["status"] == "active"
    assert rec["retrieval"]["down_weight"]["factor"] == 0.4 and rec["retrieval"]["down_weight"]["reason"]


def test_apply_merge_supersedes_one_record_by_the_survivor(mstore, src, at_terminal):
    a = mstore.capture(selected_input()).id
    b = mstore.capture(basic_input(id="dup-of-a", subject="x/dup")).id
    p = {"action": "merge", "target": b, "survivor": a, "base_sha256": record_digest(mstore, b),
         "survivor_sha256": record_digest(mstore, a),
         "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}
    run = curate.curate(mstore, "rot", proposals=[p]).run
    [mid] = item_ids(mstore, run, "merge")
    out = review.decide(mstore, run, accept=[mid], confirm_as_person=True)
    assert review.apply(mstore, run, out["review_sha256"]).applied == [mid]
    rec = mstore.load(b)[1]
    assert rec["status"] == "superseded" and rec["superseded_by"] == a
    assert mstore.get(b).id == a


def test_apply_amend_adds_a_source_without_touching_the_claim(mstore, src, at_terminal):
    rid = mstore.capture(basic_input()).id
    claim = mstore.load(rid)[1]["claim"]
    p = {"action": "amend", "target": rid, "base_sha256": record_digest(mstore, rid),
         "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}
    run = curate.curate(mstore, "rot", proposals=[p]).run
    [aid] = item_ids(mstore, run, "amend")
    out = review.decide(mstore, run, accept=[aid], confirm_as_person=True)
    assert review.apply(mstore, run, out["review_sha256"]).applied == [aid]
    rec = mstore.load(rid)[1]
    assert rec["claim"] == claim and [s["ref"] for s in rec["sources"]][-1] == "ops/approvals.md"


def test_04_a_changed_statement_source_is_refused_by_the_item_digest(sstore, at_terminal):
    """The reviewer's statement is added at review, so derivation from the run
    ignores it; the item digest is what binds it."""
    rid = sstore.capture(basic_input()).id
    run = curate.retract(sstore, rid, "withdrawn").run
    out = review.decide(sstore, run, accept=["retract-001"], statements={"retract-001": "Forget it."},
                        confirm_as_person=True)
    data = json.loads(out["path"].read_text(encoding="utf-8"))
    data["accepted"][0]["item"]["review_source"]["quote"] = "Something I never said."
    data["statements"]["retract-001"]["text"] = "Something I never said."
    out["path"].write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    result = review.apply(sstore, run, file_digest(out["path"]))
    assert result.applied == [] and "item digest" in result.refused[0]["reasons"][0]
    assert sstore.get(rid).id == rid


def test_04_a_stale_item_stays_decided_and_writes_nothing(mstore, src, at_terminal):
    rid, run, sid, out = accepted_supersede(mstore, src)
    write_files(src, {"ops/approvals.md": APPROVED.replace("2026-11-30", "2026-12-01")})
    assert review.apply(mstore, run, out["review_sha256"]).stale[0]["id"] == sid
    # Nothing an apply writes reopens an item (the scope cut after choice
    # 93): the way forward is a new proposal quoting the new span.
    assert review.show(mstore, run, fmt="json")["decided"][sid] == "accepted"
    with pytest.raises(StoreError, match="already decided"):
        review.decide(mstore, run, accept=[sid], confirm_as_person=True)
    assert mstore.get(rid).id == rid


def test_a_review_date_change_after_review_refuses_the_resolution_and_it_stays_decided(sstore, src, at_terminal):
    from tendmemory.proposals import open_flags

    rid = sstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    run = curate.curate(sstore, "rot", proposals=[sup(sstore, rid)]).run
    fid = [i["id"] for i in load_run(sstore, run)["items"] if i.get("downgraded_from")][0]
    out = review.decide(sstore, run, resolve={fid: "supersede"}, successors={fid: NEW_CLAIM},
                        statements={fid: NEW_CLAIM}, confirm_as_person=True)
    sstore.renew_by_person(rid, "2027-06-01", confirm_as_person=True)    # the target changes under it
    result = review.apply(sstore, run, out["review_sha256"])
    # next_review is not material (choice 87): the flag is not stale, the
    # gate refuses the item on its base digest. Nothing an apply writes
    # reopens it: the flag stays decided (the scope cut after choice 93).
    assert result.refused and result.refused[0]["id"] == fid and not result.applied
    assert fid not in [item["id"] for _, item in open_flags(sstore).get(rid, [])]
