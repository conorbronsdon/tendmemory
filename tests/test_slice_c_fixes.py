"""Fixes from cross-family review of slice C: evidence bound at apply, atomic
receipts, contradiction flags and their resolution, budgets and flag-only
mode, the merge survivor, successor dates, and retraction matching."""
import json
import os
from datetime import date, timedelta
from pathlib import Path

import pytest

from tendmemory import curate, gate, person, recordfile, review
from tendmemory.gate import FLAG, REJECT, GateContext
from tendmemory.person import PersonRequired
from tendmemory.proposals import load_run, open_flags, record_digest
from tendmemory.recordfile import read_text, split_record_file
from tendmemory.store import CaptureRejected, StoreError

from conftest import ACME_ROW, REGISTER, basic_input, hand_write, selected_input, store_on, write_files

APPROVED = REGISTER.replace("| Acme Hosting | Pending | 2026-10-05 |", "| Acme Hosting | Approved | 2026-11-30 |")
APPROVED_ROW = "| Acme Hosting | Approved | 2026-11-30 |"
NEW_CLAIM = "The Acme Hosting migration was approved on 2026-11-30."
REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def at_terminal(monkeypatch):
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0])


@pytest.fixture
def mstore(tmp_path, clock, src):
    return store_on(tmp_path, clock, src, "minimal")


def sup(store, rid, evidence=None, **over):
    p = {"action": "supersede", "target": rid, "base_sha256": record_digest(store, rid),
         "reasoning": "The register shows Approved.",
         "evidence": evidence or [{"ref": "ops/approvals.md", "select": dict(ACME_ROW), "quote": APPROVED_ROW}],
         "valid_to": "2026-12-07", "successor": {"claim": NEW_CLAIM}}
    p.update(over)
    return p


def accept(store, run, action):
    [iid] = [i["id"] for i in load_run(store, run)["items"] if i["action"] == action]
    return iid, review.decide(store, run, accept=[iid], confirm_as_person=True)


def receipts(store):
    return sorted((store.root / "receipts").glob("*.json"))


# ------------------------------------------------------------ 1. evidence bound at apply


def test_1_reviewed_evidence_that_vanishes_before_apply_makes_the_item_stale(mstore, src, at_terminal):
    rid = mstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED, "ops/second.md": "Approved, per the vendor.\n"})
    p = sup(mstore, rid, evidence=[{"ref": "ops/approvals.md", "select": dict(ACME_ROW)},
                                   {"ref": "ops/second.md", "select": {"kind": "whole"}}])
    run = curate.curate(mstore, "rot", proposals=[p]).run
    sid, out = accept(mstore, run, "supersede")
    os.remove(src / "ops" / "second.md")
    result = review.apply(mstore, run, out["review_sha256"])
    assert result.applied == [] and result.stale and result.stale[0]["id"] == sid
    assert mstore.get(rid).id == rid
    # It stays decided: nothing an apply writes reopens it.
    assert review.show(mstore, run, fmt="json")["decided"][sid] == "accepted"


def test_1_evidence_unreadable_at_curate_turns_the_item_into_a_flag(mstore, src):
    rid = mstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    p = sup(mstore, rid, evidence=[{"ref": "ops/approvals.md", "select": dict(ACME_ROW)},
                                   {"ref": "ops/missing.md", "select": {"kind": "whole"}}])
    res = gate.check(mstore, p, GateContext.for_curate(mstore, "rot"))
    assert res.outcome == FLAG and res.item["downgraded_from"] == "supersede"
    assert not [i for i in curate.curate(mstore, "rot", proposals=[p]).items if i["action"] == "supersede"]


def test_1_at_apply_evidence_without_a_reviewed_digest_is_refused(mstore, src):
    rid = mstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    ctx = GateContext.for_apply(mstore, "rot", {"run": "r", "seq": 1, "by": "owner", "statements": {}})
    res = gate.check(mstore, sup(mstore, rid, evidence=[{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]),
                     ctx)
    assert res.outcome == REJECT and "reviewed digest" in " ".join(res.reasons)


def test_1_the_successor_takes_only_sources_with_a_matching_reviewed_digest(mstore, src, at_terminal):
    rid = mstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    run = curate.curate(mstore, "rot", proposals=[sup(mstore, rid)]).run
    sid, out = accept(mstore, run, "supersede")
    assert review.apply(mstore, run, out["review_sha256"]).applied == [sid]
    succ = mstore.load(mstore.load(rid)[1]["superseded_by"])[1]
    assert succ["sources"] and all(len(s.get("sha256", "")) == 64 for s in succ["sources"])


# ------------------------------------------------------------ 2. atomic receipts


def test_2_a_short_write_of_the_apply_receipt_leaves_nothing_behind(mstore, src, at_terminal, monkeypatch):
    rid = mstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    run = curate.curate(mstore, "rot", proposals=[sup(mstore, rid)]).run
    sid, out = accept(mstore, run, "supersede")
    before_receipts = receipts(mstore)
    before_files = sorted(p.relative_to(mstore.root).as_posix() for p in mstore.root.rglob("*")
                          if ".git" not in p.parts)
    real = recordfile._write_fd

    def short(fd, data):
        if bytes(data[:1]) == b"{":            # the receipt: write part of it, then fail
            os.write(fd, bytes(data[: len(data) // 2]))
            raise OSError(28, "No space left on device")
        return real(fd, data)

    monkeypatch.setattr(recordfile, "_write_fd", short)
    with pytest.raises(OSError):
        review.apply(mstore, run, out["review_sha256"])
    monkeypatch.setattr(recordfile, "_write_fd", real)
    assert receipts(mstore) == before_receipts
    after_files = sorted(p.relative_to(mstore.root).as_posix() for p in mstore.root.rglob("*")
                         if ".git" not in p.parts)
    assert after_files == before_files
    assert mstore.get(rid).id == rid
    # And the apply still works afterwards.
    assert review.apply(mstore, run, out["review_sha256"]).applied == [sid]


def test_2_replace_file_never_writes_in_place(tmp_path, monkeypatch):
    path = tmp_path / "x.json"
    path.write_bytes(b"old\n")

    def boom(fd, data):
        os.write(fd, bytes(data[:2]))
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(recordfile, "_write_fd", boom)
    with pytest.raises(OSError):
        recordfile.replace_file(path, b"new content\n")
    assert path.read_bytes() == b"old\n" and sorted(p.name for p in tmp_path.iterdir()) == ["x.json"]


# ------------------------------------------------------------ 3. contradiction flags


def two_rules(store):
    store.config_change("curators.contradiction", "on")
    a = store.capture(basic_input(id="squash-always", subject="git/merge/squash",
                                  claim="Always squash commits before merging.")).id
    b = store.capture(basic_input(id="squash-never", subject="git/history/keep",
                                  claim="Never squash commits before merging.")).id
    return a, b


def cite(store, *ids):
    return [{"id": i, "sha256": record_digest(store, i)} for i in ids]


@pytest.mark.parametrize("shape", ["none", "one", "evidence-only"])
def test_3_a_contradiction_cites_exactly_two_records(sstore, src, shape):
    a, b = two_rules(sstore)
    p = {"action": "flag", "target": a, "base_sha256": record_digest(sstore, a), "reasoning": "They conflict."}
    if shape == "one":
        p["cites"] = cite(sstore, a)
    elif shape == "evidence-only":
        p["evidence"] = [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]
    res = gate.check(sstore, p, GateContext.for_curate(sstore, "contradiction", selection={a, b}))
    assert res.outcome == REJECT and "two" in " ".join(res.reasons)


def contradiction_run(store, a, b):
    flag = {"action": "flag", "target": a, "base_sha256": record_digest(store, a),
            "reasoning": "Following one breaks the other.", "cites": cite(store, a, b)}
    result = curate.curate(store, "contradiction", proposals=[flag], model="m")
    return result.run, result.items[0]["id"]


def test_3_a_person_resolves_a_contradiction_by_retracting_the_other_record(sstore, at_terminal):
    a, b = two_rules(sstore)
    run, fid = contradiction_run(sstore, a, b)
    out = review.decide(sstore, run, resolve={fid: "retract:never_true@" + b},
                        statements={fid: "We keep history; squashing is wrong here."}, confirm_as_person=True)
    assert review.apply(sstore, run, out["review_sha256"]).applied == [fid]
    assert sstore.load(b)[1]["status"] == "retracted" and sstore.load(a)[1]["status"] == "active"
    assert fid not in [i["id"] for _, i in open_flags(sstore).get(a, [])]


def test_3_a_person_resolves_a_contradiction_by_superseding_a_cited_record(sstore, at_terminal):
    a, b = two_rules(sstore)
    run, fid = contradiction_run(sstore, a, b)
    out = review.decide(sstore, run, resolve={fid: "supersede@" + a},
                        successors={fid: "Squash only feature branches before merging."},
                        statements={fid: "Squash only feature branches before merging."}, confirm_as_person=True)
    assert review.apply(sstore, run, out["review_sha256"]).applied == [fid]
    retired = sstore.load(a)[1]
    succ = sstore.load(retired["superseded_by"])[1]
    assert succ["claim"] == "Squash only feature branches before merging."
    # Stamped as the kernel recomputes a stored statement, so no last_verified (choice 86).
    assert [s["authority"] for s in succ["sources"]] == ["agent_report"] and "last_verified" not in succ["review"]
    assert all(len(s.get("sha256", "")) == 64 for s in succ["sources"])


def test_3_a_person_resolves_a_contradiction_by_confirming_a_cited_record(sstore, at_terminal):
    a, b = two_rules(sstore)
    run, fid = contradiction_run(sstore, a, b)
    out = review.decide(sstore, run, resolve={fid: "confirm@" + b}, statements={fid: "Never squash; I checked."},
                        confirm_as_person=True)
    assert review.apply(sstore, run, out["review_sha256"]).applied == [fid]
    after = sstore.load(b)[1]["review"]
    assert after["next_review"] > "2027-01-01" and "last_verified" not in after


def test_3_a_resolution_names_only_records_the_flag_is_about(sstore, at_terminal):
    a, b = two_rules(sstore)
    other = sstore.capture(basic_input(id="unrelated-rule", subject="x/other", claim="Tabs, not spaces.")).id
    run, fid = contradiction_run(sstore, a, b)
    with pytest.raises(StoreError, match="cites"):
        review.decide(sstore, run, resolve={fid: "retract:never_true@" + other}, confirm_as_person=True)


def test_3_a_resolution_still_passes_the_full_gate_at_apply(sstore, at_terminal):
    a, b = two_rules(sstore)
    run, fid = contradiction_run(sstore, a, b)
    out = review.decide(sstore, run, resolve={fid: "retract:withdrawn@" + b},
                        statements={fid: "Drop the never-squash rule."}, confirm_as_person=True)
    sstore.renew_by_person(b, "2027-06-01", confirm_as_person=True)       # b changes after review
    result = review.apply(sstore, run, out["review_sha256"])
    # A review date is not material (choice 87); the gate refuses the item on its base digest.
    assert result.applied == [] and "base_sha256" in " ".join(result.refused[0]["reasons"])


# ------------------------------------------------------------ 4. budgets and flag-only mode


def test_4_a_pass_budget_above_the_configured_cap_needs_a_person(sstore, at_terminal, monkeypatch):
    sstore.config_change("curation.tokens", "20")
    sstore.capture(basic_input())
    with pytest.raises(PersonRequired):
        curate.plan(sstore, "rot", budget_tokens=300)
    with pytest.raises(PersonRequired):
        curate.curate(sstore, "rot", budget_tokens=300)
    assert curate.plan(sstore, "rot", budget_tokens=10)["budget"]["tokens"] == 10
    assert curate.plan(sstore, "rot", budget_tokens=300, confirm_as_person=True)["budget"]["tokens"] == 300


def three_rejected_passes(store):
    rid = store.capture(selected_input()).id
    for n in range(3):
        write_files(store.source_root().root, {"notes.md": "note %d\n" % n})
        p = {"action": "down_weight", "target": rid, "base_sha256": record_digest(store, rid), "factor": 0.5,
             "reason": "Rarely used %d." % n, "evidence": [{"ref": "notes.md", "select": {"kind": "whole"}}]}
        run = curate.curate(store, "rot", proposals=[p]).run
        review.decide(store, run, reject=["rot-001"], confirm_as_person=True)
    return rid


def test_4_flag_only_clears_only_through_a_person_reset(mstore, src, at_terminal):
    rid = three_rejected_passes(mstore)
    assert curate.measure(mstore)["flag_only"] is True
    # Acknowledging flags does not clear it...
    write_files(src, {"ops/approvals.md": APPROVED})
    run = curate.curate(mstore, "rot").run
    flags = [i["id"] for i in load_run(mstore, run)["items"] if i["action"] == "flag"]
    assert flags
    review.decide(mstore, run, acknowledge=flags, confirm_as_person=True)
    assert curate.measure(mstore)["flag_only"] is True
    # ...nor does accepting later proposals (they arrive as flags; resolving them counts for nothing).
    for n in range(3):
        write_files(src, {"notes.md": "later %d\n" % n})
        p = {"action": "down_weight", "target": rid, "base_sha256": record_digest(mstore, rid), "factor": 0.5,
             "reason": "Later %d." % n, "evidence": [{"ref": "notes.md", "select": {"kind": "whole"}}]}
        run = curate.curate(mstore, "rot", proposals=[p]).run
        [fid] = [i["id"] for i in load_run(mstore, run)["items"] if i.get("downgraded_from")]
        review.decide(mstore, run, resolve={fid: "confirm"}, statements={fid: "Rarely used."},
                      confirm_as_person=True)
    assert curate.measure(mstore)["flag_only"] is True
    curate.reset_flag_only(mstore, confirm_as_person=True)
    assert curate.measure(mstore)["flag_only"] is False
    resets = [json.loads(p.read_text(encoding="utf-8")) for p in receipts(mstore) if p.name.endswith("-reset.json")]
    assert resets and resets[-1]["kind"] == "flag-only-reset"


def test_4_flag_only_is_sticky_even_before_the_next_pass(mstore, src, at_terminal):
    """The mode is recorded when a review brings the rate under the floor, so
    nothing decided afterwards can undo it without a reset."""
    three_rejected_passes(mstore)
    on = [p for p in receipts(mstore) if p.name.endswith("-flag-only-on.json")]
    assert len(on) == 1


# ------------------------------------------------------------ 5. merge survivor


def merge_setup(store):
    a = store.capture(selected_input()).id
    b = store.capture(basic_input(id="dup-of-a", subject="x/dup")).id
    return a, b


def merge(store, a, b, **over):
    p = {"action": "merge", "target": b, "survivor": a, "base_sha256": record_digest(store, b),
         "survivor_sha256": record_digest(store, a),
         "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}
    p.update(over)
    return p


def test_5_the_survivor_is_digest_bound(mstore):
    a, b = merge_setup(mstore)
    p = merge(mstore, a, b)
    del p["survivor_sha256"]
    assert gate.check(mstore, p, GateContext.for_curate(mstore, "rot")).outcome == REJECT
    p = merge(mstore, a, b, survivor_sha256="0" * 64)
    res = gate.check(mstore, p, GateContext.for_curate(mstore, "rot"))
    assert res.outcome == REJECT and "survivor" in " ".join(res.reasons)


def test_5_the_survivor_is_inside_the_pass_selection(mstore):
    a, b = merge_setup(mstore)
    res = gate.check(mstore, merge(mstore, a, b), GateContext.for_curate(mstore, "rot", selection={b}))
    assert res.outcome == REJECT and "not selected" in " ".join(res.reasons)


def test_5_apply_rechecks_the_survivor_digest(mstore, at_terminal):
    a, b = merge_setup(mstore)
    run = curate.curate(mstore, "rot", proposals=[merge(mstore, a, b)]).run
    mid, out = accept(mstore, run, "merge")
    mstore.renew_by_person(a, "2027-06-01", confirm_as_person=True)      # the survivor changes after review
    result = review.apply(mstore, run, out["review_sha256"])
    assert result.applied == [] and "survivor" in " ".join(result.refused[0]["reasons"])
    assert mstore.load(b)[1]["status"] == "active"


# ------------------------------------------------------------ 6. successor dates


def windows_overlap(records):
    """Pairs of records of one subject and scope that are valid at one instant."""
    groups = {}
    for r in records:
        if r.get("status") not in ("active", "superseded") or not isinstance(r.get("valid_from"), str):
            continue
        key = (r.get("subject"), json.dumps(r.get("scope"), sort_keys=True))
        groups.setdefault(key, []).append(r)
    bad = []
    for rs in groups.values():
        for i, x in enumerate(rs):
            for y in rs[i + 1:]:
                x_end, y_end = x.get("valid_to") or "9999-12-31", y.get("valid_to") or "9999-12-31"
                if x["valid_from"] < y_end and y["valid_from"] < x_end:
                    bad.append((x["id"], y["id"]))
    return bad


def store_records(store):
    out = []
    for d in ("records", "history", "review"):
        for p in (store.root / d).glob("*.md"):
            out.append(split_record_file(read_text(p))[0])
    return out


def test_6_the_predecessor_ends_where_the_successor_begins(mstore, src, at_terminal, clock):
    rid = mstore.capture(selected_input()).id
    clock.state["now"] += timedelta(days=10)
    write_files(src, {"ops/approvals.md": APPROVED})
    p = sup(mstore, rid, valid_from="2026-12-10")
    del p["valid_to"]
    run = curate.curate(mstore, "rot", proposals=[p]).run
    sid, out = accept(mstore, run, "supersede")
    assert review.apply(mstore, run, out["review_sha256"]).applied == [sid]
    old = mstore.load(rid)[1]
    succ = mstore.load(old["superseded_by"])[1]
    assert old["valid_to"] == succ["valid_from"] == "2026-12-10"
    assert windows_overlap(store_records(mstore)) == []


def test_6_a_backdated_successor_is_refused(mstore, src, at_terminal, clock):
    rid = mstore.capture(selected_input()).id
    start = mstore.load(rid)[1]["valid_from"]
    clock.state["now"] += timedelta(days=10)
    write_files(src, {"ops/approvals.md": APPROVED})
    early = (date.fromisoformat(start) - timedelta(days=30)).isoformat()
    p = sup(mstore, rid, valid_from=early)
    del p["valid_to"]
    res = gate.check(mstore, p, GateContext.for_curate(mstore, "rot"))
    assert res.outcome == REJECT and "valid_from" in " ".join(res.reasons)
    # A successor that starts before the predecessor's stated end overlaps it.
    p = sup(mstore, rid, valid_from=start,
            valid_to=(date.fromisoformat(start) + timedelta(days=5)).isoformat())
    res = gate.check(mstore, p, GateContext.for_curate(mstore, "rot"))
    assert res.outcome == REJECT and "overlap" in " ".join(res.reasons)


def fixture_record_sets():
    roots = set()
    for base in (REPO / "eval" / "fixtures", REPO / "examples"):
        for p in base.rglob("*.md"):
            if p.parent.name in ("records", "history", "review"):
                roots.add(p.parent.parent)
    for root in sorted(roots):
        recs = []
        for d in ("records", "history", "review"):
            for p in (root / d).glob("*.md"):
                try:
                    recs.append(split_record_file(read_text(p))[0])
                except Exception:
                    pass
        yield root, recs


def test_6_no_supersede_chain_in_the_fixtures_overlaps():
    sets = list(fixture_record_sets())
    assert sets
    for root, recs in sets:
        assert windows_overlap(recs) == [], root


# ------------------------------------------------------------ 7. retraction matching


def retract_applied(store, rid):
    result = curate.retract(store, rid, "never_true")
    out = review.decide(store, result.run, accept=["retract-001"], statements={"retract-001": "Never true."},
                        confirm_as_person=True)
    assert review.apply(store, result.run, out["review_sha256"]).applied == ["retract-001"]


def test_7_a_decomposed_accent_matches_the_retracted_claim(mstore, at_terminal):
    rid = mstore.capture(basic_input(id="cafe-one", subject="x/cafe", claim="The café opens at nine.")).id
    retract_applied(mstore, rid)
    with pytest.raises(CaptureRejected, match="retracted"):
        mstore.capture(basic_input(id="cafe-two", subject="x/cafe2", claim="The café opens at nine."))


def test_7_a_zero_width_joiner_does_not_hide_a_retracted_claim(mstore, at_terminal):
    rid = mstore.capture(basic_input(id="zw-one", subject="x/zw", claim="Deploys need two approvals.")).id
    retract_applied(mstore, rid)
    with pytest.raises(CaptureRejected, match="retracted"):
        mstore.capture(basic_input(id="zw-two", subject="x/zw2", claim="Deploys need two app‍rovals."))
    with pytest.raises(CaptureRejected, match="retracted"):
        mstore.capture(basic_input(id="zw-three", subject="x/zw3", claim="Deploys need ‮two approvals."))


# ------------------------------------------------------------ layers below the gate


def test_1_plan_writes_never_writes_a_source_without_a_reviewed_digest(mstore, src):
    rid = mstore.capture(selected_input()).id
    item = {"action": "supersede", "target": rid, "successor": {"claim": NEW_CLAIM, "mode": "value"},
            "valid_to": "2026-12-07", "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}
    with pytest.raises(review.Refused, match="reviewed digest"):
        review.plan_writes(mstore, item, item, "run-x")


def test_6_plan_writes_refuses_overlapping_windows_on_its_own(mstore, src, clock):
    rid = mstore.capture(selected_input()).id
    start = mstore.load(rid)[1]["valid_from"]
    clock.state["now"] += timedelta(days=10)
    from tendmemory.spans import span_digest
    item = {"action": "supersede", "target": rid, "successor": {"claim": NEW_CLAIM, "mode": "value"},
            "valid_from": start, "valid_to": (date.fromisoformat(start) + timedelta(days=5)).isoformat(),
            "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW), "sha256": span_digest(APPROVED_ROW)}]}
    with pytest.raises(review.Refused, match="overlap"):
        review.plan_writes(mstore, item, item, "run-x")


def test_2_a_commit_that_fails_takes_the_receipt_back(mstore, src, at_terminal, monkeypatch):
    rid = mstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    run = curate.curate(mstore, "rot", proposals=[sup(mstore, rid)]).run
    sid, out = accept(mstore, run, "supersede")
    before = receipts(mstore)

    def fail(paths, message):
        raise StoreError("commit failed")

    monkeypatch.setattr(mstore, "_commit", fail)
    with pytest.raises(StoreError):
        review.apply(mstore, run, out["review_sha256"])
    assert receipts(mstore) == before and mstore.get(rid).id == rid


def test_3_a_tampered_resolution_target_is_refused_at_apply(sstore, at_terminal):
    from tendmemory.proposals import RunRefused, digest, file_digest

    a, b = two_rules(sstore)
    other = sstore.capture(basic_input(id="unrelated-rule", subject="x/other", claim="Tabs, not spaces.")).id
    run, fid = contradiction_run(sstore, a, b)
    out = review.decide(sstore, run, resolve={fid: "retract:withdrawn@" + b},
                        statements={fid: "Drop the never-squash rule."}, confirm_as_person=True)
    data = json.loads(out["path"].read_text(encoding="utf-8"))
    item = data["accepted"][0]["item"]
    item.update(target=other, base_sha256=record_digest(sstore, other))
    data["accepted"][0]["digest"] = digest(item)
    out["path"].write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    # Round 18: the entry's item no longer names the record its resolution
    # names, so the decision record is malformed and the run is refused whole.
    with pytest.raises(RunRefused, match="decision record 1 is malformed"):
        review.apply(sstore, run, file_digest(out["path"]))
    assert sstore.load(other)[1]["status"] == "active"


def test_4_resolving_flags_does_not_raise_the_rate(mstore, src, at_terminal):
    rid = three_rejected_passes(mstore)
    for n in range(3):
        write_files(src, {"notes.md": "later %d\n" % n})
        p = {"action": "down_weight", "target": rid, "base_sha256": record_digest(mstore, rid), "factor": 0.5,
             "reason": "Later %d." % n, "evidence": [{"ref": "notes.md", "select": {"kind": "whole"}}]}
        run = curate.curate(mstore, "rot", proposals=[p]).run
        [fid] = [i["id"] for i in load_run(mstore, run)["items"] if i.get("downgraded_from")]
        review.decide(mstore, run, resolve={fid: "confirm"}, statements={fid: "Rarely used."},
                      confirm_as_person=True)
    assert curate.measure(mstore)["rate"] == 0


def test_4_later_accepts_that_lift_the_rate_do_not_clear_flag_only(mstore, src, at_terminal):
    a = mstore.capture(selected_input()).id
    b = mstore.capture(basic_input(id="other-one", subject="x/other")).id
    runs = []
    for n in range(3):
        write_files(src, {"notes.md": "note %d\n" % n})
        ps = [{"action": "down_weight", "target": t, "base_sha256": record_digest(mstore, t), "factor": 0.5,
               "reason": "Rarely used %d." % n, "evidence": [{"ref": "notes.md", "select": {"kind": "whole"}}]}
              for t in (a, b)]
        run = curate.curate(mstore, "rot", proposals=ps).run
        review.decide(mstore, run, reject=["rot-001"], confirm_as_person=True)
        runs.append(run)
    state = curate.measure(mstore)
    assert state["rate"] == 0 and state["flag_only"] is True
    for run in runs:
        review.decide(mstore, run, accept=["rot-002"], confirm_as_person=True)
    state = curate.measure(mstore)
    assert state["rate"] == 0.5 and state["below_floor"] is False
    assert state["flag_only"] is True
