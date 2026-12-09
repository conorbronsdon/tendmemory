"""Round ten review fixes: the flag-only-on scope binds the run in the
commit subject, rechecks reuse the pass's snapshot, a receipt name already
taken is never rolled back, an applied system_of_record successor is
witnessed, and the flag-only reader counts only audited receipts."""

import json

import pytest

from conftest import ACME_ROW, REGISTER, commit_files
from test_slice_c_fixes import three_rejected_passes
from test_slice_c_fixes3 import at_terminal, change_validity, contradiction, mstore, two_rules  # noqa: F401
from test_slice_c_fixes6 import person_at_terminal, reg  # noqa: F401
from test_source_registry import changed_register, pending_claim
from test_stage2_review import forge
from tendmemory import curate, proposals, review
from tendmemory.proposals import record_digest
from tendmemory.store import StoreError

APPROVED_ROW = "| Acme Hosting | Approved | 2026-11-18 |"


# --------------------------------------------- 1. the run in the subject


def test_1_a_flag_only_on_receipt_for_another_run_counts_for_nothing(mstore):
    target = mstore.root / "proposals" / "Q" / "decisions" / "1.json"
    target.parent.mkdir(parents=True)
    target.write_text("{}\n", encoding="utf-8")
    forged = forge(mstore, "flag-only-on", {"run": "Q"}, commit_message="tendmem review: run R decision 1",
                   extra=["proposals/Q/decisions/1.json"])
    _, problems = mstore.kernel_receipts()
    assert forged.name in problems and "outside its scope" in problems[forged.name]


# ------------------------------------------------- 2. one read per record


def test_2_rechecks_reuse_the_records_the_pass_already_read(mstore, monkeypatch):
    a, b = two_rules(mstore)
    contradiction(mstore, a, b)
    change_validity(mstore, a)
    opened = []
    real = proposals.read_text

    def spy(path, *args, **kw):
        if str(path).endswith(".md"):
            opened.append(path.stem)
        return real(path, *args, **kw)

    monkeypatch.setattr(proposals, "read_text", spy)
    plan = curate.plan(mstore, "contradiction")
    assert a in {e["id"] for e in plan["selection"] if e.get("recheck")}
    assert a not in opened and b not in opened


# --------------------------------------------- 3. a receipt name in use


def test_3_a_file_at_the_next_receipt_name_is_never_rolled_back(mstore):
    seq = mstore._parsed_receipt_count() + 1
    stamp = mstore.clock().strftime("%Y%m%dT%H%M%SZ")
    squatter = mstore.root / "receipts" / ("%06d-%s-apply.json" % (seq, stamp))
    squatter.write_text("not a receipt\n", encoding="utf-8")
    created = []
    with pytest.raises(Exception):
        mstore._write_receipt({"kind": "apply"}, created=created)
    assert created == [] and squatter.read_text(encoding="utf-8") == "not a receipt\n"


def test_3_a_failed_apply_leaves_a_file_at_the_receipt_name_alone(reg, src):
    rid = reg.capture(pending_claim()).id
    changed_register(src)
    p = {"action": "supersede", "target": rid, "base_sha256": record_digest(reg, rid),
         "reasoning": "The register now shows Approved.", "confidence": "high",
         "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW), "quote": APPROVED_ROW}],
         "valid_to": "2026-12-07", "successor": {"claim": "Approved"}}
    result = curate.curate(reg, "rot", proposals=[p])
    run, [iid] = result.run, [i["id"] for i in result.items if i["action"] == "supersede"]
    out = review.decide(reg, run, accept=[iid], confirm_as_person=True)
    seq = reg._parsed_receipt_count() + 1
    stamp = reg.clock().strftime("%Y%m%dT%H%M%SZ")
    squatter = reg.root / "receipts" / ("%06d-%s-apply.json" % (seq, stamp))
    squatter.write_text("not a receipt\n", encoding="utf-8")
    with pytest.raises(Exception):
        review.apply(reg, run, out["review_sha256"])
    assert squatter.read_text(encoding="utf-8") == "not a receipt\n"
    assert (reg.root / "records" / (rid + ".md")).exists()


# ------------------------------------- 4. a witnessed successor (test 23)


def test_4_an_applied_system_of_record_successor_is_served_labelled_after_its_source_changes(reg, src):
    rid = reg.capture(pending_claim()).id
    changed_register(src)
    p = {"action": "supersede", "target": rid, "base_sha256": record_digest(reg, rid),
         "reasoning": "The register now shows Approved.", "confidence": "high",
         "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW), "quote": APPROVED_ROW}],
         "valid_to": "2026-12-07", "successor": {"claim": "Approved"}}
    result = curate.curate(reg, "rot", proposals=[p])
    run, [iid] = result.run, [i["id"] for i in result.items if i["action"] == "supersede"]
    out = review.decide(reg, run, accept=[iid], confirm_as_person=True)
    res = review.apply(reg, run, out["review_sha256"])
    assert res.applied == [iid]
    [succ] = [f.stem for f in (reg.root / "records").glob("*.md") if f.stem != rid]
    assert reg.get(succ).authority == "system_of_record"
    assert reg.kernel_receipts()[1] == {}
    commit_files(src, {"ops/approvals.md": REGISTER.replace("| Acme Hosting | Pending | 2026-10-05 |",
                                                            "| Acme Hosting | Rejected | 2026-12-01 |")})
    got = reg.get(succ)
    assert got.record is not None and got.authority == "agent_report"
    assert "stored system_of_record; source changed" in got.labels


# ----------------------------------------- 5. audited flag-only receipts


@pytest.mark.parametrize("subject", [None, "test: a hand commit", "tendmem budget: reset flag-only mode"])
def test_5_a_reset_receipt_the_audit_rejects_leaves_flag_only_on(mstore, at_terminal, subject):
    three_rejected_passes(mstore)
    assert curate.measure(mstore)["flag_only"] is True
    extra = None
    if subject and subject.startswith("tendmem"):
        # A kernel subject, but the commit also changes a file outside the
        # reset receipt's scope.
        (mstore.root / "notes.txt").write_text("x\n", encoding="utf-8")
        extra = ["notes.txt"]
    forge(mstore, "flag-only-reset", {"by": "someone"}, commit_message=subject, extra=extra)
    assert curate.measure(mstore)["flag_only"] is True
    curate.reset_flag_only(mstore, confirm_as_person=True)
    assert curate.measure(mstore)["flag_only"] is False


# ------------------------- round 11: flag-only receipts bound to their subject


def test_r11_a_receipt_only_flag_only_on_commit_for_another_run_counts_for_nothing(mstore, tmp_path):
    from conftest import git
    from tendmemory.store import Store

    forged = forge(mstore, "flag-only-on", {"run": "Q", "rate": 0.0, "floor": 0.5},
                   commit_message="tendmem review: run R decision 1")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(mstore.root), str(clone))
    for store in (mstore, Store(clone, clock=mstore.clock)):
        _, problems = store.kernel_receipts()
        assert forged.name in problems and "not the operation that writes it" in problems[forged.name]


@pytest.mark.parametrize("subject", ["tendmem capture: x", "tendmem review: run R decision 1",
                                     "tendmem budget: reset flag-only mode, and more"])
def test_r11_a_reset_under_another_kernel_subject_leaves_flag_only_on(mstore, at_terminal, subject):
    three_rejected_passes(mstore)
    forged = forge(mstore, "flag-only-reset", {"by": "someone"}, commit_message=subject)
    assert forged.name in mstore.kernel_receipts()[1]
    assert curate.measure(mstore)["flag_only"] is True


# ------------------------------- round 12: curators never select sensitive records


@pytest.mark.parametrize("curator", ["contradiction", "rot", "lint"])
def test_r12_a_sensitive_record_is_in_no_plan_and_no_inputs(standard, curator):
    from conftest import basic_input
    from test_sidecar import sensitive_input

    if curator == "contradiction":
        req = standard.config_change("curators.contradiction", "on")
        assert req["status"] == "applied", req
    standard.capture(basic_input(id="ordinary-rule", subject="git/merge/squash",
                                 claim="Always squash commits before merging."))
    rid = standard.capture(sensitive_input()).id
    hidden = [rid]
    if curator == "contradiction":
        # A stale flag that binds one ordinary record and one that is now a
        # sensitive stub: the recheck stays in the plan, naming only the
        # ordinary record.
        from conftest import hand_write

        other = standard.capture(basic_input(id="squash-never", subject="git/history/keep",
                                             claim="Never squash commits before merging.")).id
        contradiction(standard, "ordinary-rule", other)
        hand_write(standard, "records", {"schema_version": 1, "id": other, "type": "semantic", "mode": "value",
                                         "subject": "x/secret", "claim": "[sensitive]", "status": "active",
                                         "sensitive": True, "sources": [{"ref": "session:a"}]}, commit=True)
        hidden.append(other)
    stubs = [record_digest(standard, h) for h in hidden]
    secret = "555-0100"
    shown = curate.plan(standard, curator)
    if curator == "contradiction":
        assert [r["records"] for r in shown["rechecks"]] == [["ordinary-rule"]], (shown["rechecks"], [e["id"] for e in shown["selection"]])
    plan = json.dumps(shown, default=str)
    assert secret not in plan and not any(x in plan for x in hidden + stubs)
    result = curate.curate(standard, curator, proposals=None if curator == "lint" else [], model="m")
    inputs = (standard.root / "proposals" / result.run / "inputs.json").read_text(encoding="utf-8")
    assert secret not in inputs and not any(x in inputs for x in hidden + stubs)


# ------------------------- round 12: the capture-off marker stops curator writes


def test_r12_the_capture_off_marker_stops_curate_and_retract(mstore):
    from tendmemory import session
    from conftest import basic_input

    rid = mstore.capture(basic_input(id="ordinary-rule")).id
    session.turn_off(mstore)
    before = sorted(p.relative_to(mstore.root).as_posix() for p in mstore.root.rglob("*") if ".git" not in p.parts)
    with pytest.raises(session.CaptureOff):
        curate.curate(mstore, "rot", proposals=[])
    with pytest.raises(session.CaptureOff):
        curate.retract(mstore, rid, "withdrawn")
    after = sorted(p.relative_to(mstore.root).as_posix() for p in mstore.root.rglob("*") if ".git" not in p.parts)
    assert after == before


def test_r13_a_flag_binding_a_sensitive_record_cannot_be_reported_gone(standard):
    from conftest import basic_input, hand_write

    assert standard.config_change("curators.contradiction", "on")["status"] == "applied"
    a = standard.capture(basic_input(id="ordinary-rule", subject="git/merge/squash",
                                     claim="Always squash commits before merging.")).id
    b = standard.capture(basic_input(id="squash-never", subject="git/history/keep",
                                     claim="Never squash commits before merging.")).id
    run, flag = contradiction(standard, a, b)
    hand_write(standard, "records", {"schema_version": 1, "id": b, "type": "semantic", "mode": "value",
                                     "subject": "x/secret", "claim": "[sensitive]", "status": "active",
                                     "sensitive": True, "sources": [{"ref": "session:a"}]}, commit=True)
    plan = curate.plan(standard, "contradiction")
    with pytest.raises(StoreError, match="selected every record") as refused:
        curate.curate(standard, "contradiction", proposals=[], gone=["%s#%s" % (run, flag["id"])],
                      plan_id=plan["plan_id"])
    assert b not in str(refused.value)            # the refusal never names the sensitive record


# ------------- round 14: only sensitive records are hidden; bound matches the flag


def test_r14_a_flag_on_expired_records_still_escalates(mstore):
    from tendmemory import proposals as props
    from tendmemory.recordfile import read_text, split_record_file
    from conftest import hand_write

    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    for rid in (a, b):
        # Still active on disk, but out of the eligible pool.
        _, path = mstore._record_path(rid)
        record, body = split_record_file(read_text(path))
        hand_write(mstore, "records", dict(record, valid_to="2001-01-01"), body, commit=True)
    for n in (1, 2):
        shown = curate.plan(mstore, "contradiction")
        assert [r["records"] for r in shown["rechecks"]] == [[a, b]], shown["rechecks"]
        result = curate.curate(mstore, "contradiction", proposals=[])
        assert [r["outcome"] for r in result.rechecks] == ["pending"]
    assert props.flag_state(mstore, run, flag)[0] == "recheck_escalated"


def test_r14_a_flag_whose_bound_list_is_not_its_records_is_malformed(mstore):
    from tendmemory import proposals as props
    from tendmemory.proposals import material_digest
    from conftest import basic_input

    a, b = two_rules(mstore)
    c = mstore.capture(basic_input(id="third-rule", subject="x/third", claim="Tabs, not spaces.")).id
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    assert props.flag_state(mstore, run, flag)[0] == "needs_recheck"
    # A receipt that binds a record the flag is not about (target + cites)
    # would make the recheck select a shorter list than the flag binds.
    hostile = dict(flag, bound=flag["bound"] + [{"id": c, "material": material_digest(mstore, c)}])
    assert props.flag_stale(mstore, hostile) == "the flag binds a malformed record"
    assert props.flag_state(mstore, run, hostile)[0] == "closed"


# ------------- round 15: gone needs selected records; malformed items are closed


def test_r15_a_gone_report_on_an_expired_record_is_refused_without_a_crash(mstore):
    from conftest import basic_input, hand_write
    from tendmemory.recordfile import read_text, split_record_file

    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    # b stays active on disk but leaves the eligible pool: it is forced, never selected.
    _, path = mstore._record_path(b)
    record, body = split_record_file(read_text(path))
    hand_write(mstore, "records", dict(record, valid_to="2001-01-01"), body, commit=True)
    plan = curate.plan(mstore, "contradiction")
    assert [r["forced"] for r in plan["rechecks"]] == [[a, b]]
    assert b not in [e["id"] for e in plan["selection"]]
    with pytest.raises(StoreError, match="selected every record") as refused:
        curate.curate(mstore, "contradiction", proposals=[], gone=["%s#%s" % (run, flag["id"])],
                      plan_id=plan["plan_id"])
    assert b not in str(refused.value)


def _rewrite_run(store, run, change):
    from conftest import git
    from tendmemory.recordfile import read_text

    path = store.root / "proposals" / run / "proposals.json"
    data = json.loads(read_text(path))
    change(data)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    git(store.root, "add", "-A")
    git(store.root, "commit", "-q", "-m", "notes: edit by hand")


def test_r15_a_committed_flag_with_non_list_cites_is_malformed_and_curation_runs(mstore):
    from tendmemory import proposals as props

    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)

    def bad(data):
        [item] = [i for i in data["items"] if i.get("id") == flag["id"]]
        item["cites"] = 5
    _rewrite_run(mstore, run, bad)
    broken = dict(flag, cites=5)
    assert props.flag_stale(mstore, broken) == "the flag is malformed"
    assert props.flag_state(mstore, run, broken)[0] == "closed"
    result = curate.curate(mstore, "contradiction", proposals=[])
    assert result.rechecks == []


def test_r15_apply_sets_a_malformed_gone_report_aside_and_applies_the_rest(mstore, at_terminal):
    from test_slice_c_fixes3 import gone_run
    from tendmemory.proposals import digest, file_digest

    run, flag, ref, result, g = gone_run(mstore)
    bad = dict(g, id="contradiction-099", records=5)
    _rewrite_run(mstore, result.run, lambda data: data["items"].append(bad))
    out = review.decide(mstore, result.run, accept=[g["id"]], statements={g["id"]: "They no longer conflict."},
                        confirm_as_person=True)
    dpath = sorted((mstore.root / "proposals" / result.run / "decisions").glob("*.json"))[-1]
    decision = json.loads(dpath.read_text(encoding="utf-8"))
    entry = dict(decision["accepted"][0], id=bad["id"], item=bad, digest=digest(bad))
    decision["accepted"].append(entry)
    dpath.write_text(json.dumps(decision, indent=2) + "\n", encoding="utf-8", newline="\n")
    applied = review.apply(mstore, result.run, file_digest(dpath))
    assert applied.applied == [g["id"]]
    # Round 17: the loader finds it malformed, so apply refuses it unread.
    assert applied.stale == [] and [r["id"] for r in applied.refused] == [bad["id"]]
    assert "malformed" in applied.refused[0]["reasons"][0]


# ------------- round 16: one shape check for a flag's and a gone report's fields


def test_r16_a_flag_with_null_cites_is_malformed(mstore):
    from tendmemory import proposals as props

    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    # Both paths: with `bound`, and a flag written before material binding.
    legacy = {k: v for k, v in flag.items() if k != "bound"}
    assert props.flag_state(mstore, run, legacy)[0] == "open"
    both = (dict(legacy, cites=None), dict(flag, cites=None))
    assert [props.flag_state(mstore, run, broken)[0] for broken in both] == ["closed", "closed"]
    assert all(isinstance(props.flag_stale(mstore, broken), props.Malformed) for broken in both)


@pytest.mark.parametrize("bound", [5, None, [], [{"id": "squash-always"}], ["squash-always", "squash-never"]])
def test_r16_a_flag_with_a_malformed_bound_list_is_malformed(mstore, bound):
    from tendmemory import proposals as props

    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    broken = dict(flag, bound=bound)
    assert props.flag_state(mstore, run, broken)[0] == "closed"
    assert isinstance(props.flag_stale(mstore, broken), props.Malformed)


def test_r16_an_ordinary_flag_with_non_list_records_is_malformed(mstore):
    from tendmemory import proposals as props

    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    broken = dict(flag, records=5)
    assert props.flag_state(mstore, run, broken)[0] == "closed"
    assert isinstance(props.flag_stale(mstore, broken), props.Malformed)


def test_r16_a_bound_gone_report_with_a_non_str_target_is_malformed(mstore, at_terminal):
    from test_slice_c_fixes3 import gone_run
    from tendmemory import proposals as props

    run, flag, ref, result, g = gone_run(mstore)
    assert props.flag_stale(mstore, g) is None
    assert props.flag_stale(mstore, dict(g, target=5)) is not None
    assert isinstance(props.flag_stale(mstore, dict(g, target=5)), props.Malformed)


def test_r16_review_run_shows_a_flag_with_scalar_cites_as_malformed(mstore):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)

    def bad(data):
        [item] = [i for i in data["items"] if i.get("id") == flag["id"]]
        item["cites"] = 5
    _rewrite_run(mstore, run, bad)
    for fmt in ("text", "diff"):
        out = review.show(mstore, run, fmt)
        assert "[%s | malformed: its cites is not of its type]" % flag["id"] in out


@pytest.mark.parametrize("digest_matches,scalar", [(True, True), (False, True), (True, False)])
def test_r16_a_gone_report_without_bound_and_scalar_records_is_set_aside(mstore, at_terminal, digest_matches, scalar):
    from test_slice_c_fixes3 import gone_run
    from tendmemory.proposals import digest, file_digest

    run, flag, ref, result, g = gone_run(mstore)
    base = record_digest(mstore, g["target"]) if digest_matches else "0" * 64
    bad = {k: v for k, v in g.items() if k != "bound"}
    bad.update(id="contradiction-099", records=5 if scalar else g["records"], base_sha256=base)
    _rewrite_run(mstore, result.run, lambda data: data["items"].append(bad))
    review.decide(mstore, result.run, accept=[g["id"]], statements={g["id"]: "They no longer conflict."},
                  confirm_as_person=True)
    dpath = sorted((mstore.root / "proposals" / result.run / "decisions").glob("*.json"))[-1]
    decision = json.loads(dpath.read_text(encoding="utf-8"))
    decision["accepted"].append(dict(decision["accepted"][0], id=bad["id"], item=bad, digest=digest(bad)))
    dpath.write_text(json.dumps(decision, indent=2) + "\n", encoding="utf-8", newline="\n")
    applied = review.apply(mstore, result.run, file_digest(dpath))
    assert applied.applied == [g["id"]]
    # Round 17: the loader finds it malformed, so apply refuses it unread.
    assert applied.stale == [] and [r["id"] for r in applied.refused] == [bad["id"]]
    assert "malformed" in applied.refused[0]["reasons"][0]


def test_r16_a_valid_stale_report_on_a_record_named_malformed_keeps_its_new_read(mstore, at_terminal):
    from conftest import basic_input
    from test_slice_c_fixes3 import change_validity, plan_id
    from tendmemory.proposals import GONE

    mstore.config_change("curators.contradiction", "on")
    a = mstore.capture(basic_input(id="malformed-input-rule", subject="git/merge/squash",
                                   claim="Always squash commits before merging.")).id
    b = mstore.capture(basic_input(id="squash-never", subject="git/history/keep",
                                   claim="Never squash commits before merging.")).id
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    ref = "%s#%s" % (run, flag["id"])
    result = curate.curate(mstore, "contradiction", proposals=[], gone=[ref], plan_id=plan_id(mstore))
    [g] = [i for i in result.items if i["action"] == GONE]
    out = review.decide(mstore, result.run, accept=[g["id"]], statements={g["id"]: "They no longer conflict."},
                        confirm_as_person=True)
    # A record changes in substance after the review: the report is stale, not malformed.
    from tendmemory.recordfile import read_text, split_record_file
    from conftest import hand_write
    _, path = mstore._record_path(a)
    record, body = split_record_file(read_text(path))
    hand_write(mstore, "records", dict(record, valid_to="2028-01-01"), body, commit=True)
    applied = review.apply(mstore, result.run, out["review_sha256"])
    [stale] = applied.stale
    assert "malformed-input-rule" in stale["reasons"][0] and stale["new_read"], stale


def test_r16_apply_refuses_a_resolution_of_a_flag_whose_cites_became_scalar(mstore, at_terminal):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    mstore.renew_by_person(a, "2027-06-01", confirm_as_person=True)
    out = review.decide(mstore, run, resolve={flag["id"]: "retract:never_true@" + b},
                        statements={flag["id"]: "Never squash is wrong."}, confirm_as_person=True)

    def bad(data):
        [item] = [i for i in data["items"] if i.get("id") == flag["id"]]
        item["cites"] = 5
    _rewrite_run(mstore, run, bad)
    result = review.apply(mstore, run, out["review_sha256"])
    assert result.applied == [] and result.refused == [
        {"id": flag["id"], "reasons": ["the run's item %s is malformed" % flag["id"]]}]


# ------------- round 17: stored items are checked once, where they are loaded


@pytest.mark.parametrize("sha", [None, 5])
def test_r17_a_bound_flag_whose_cite_digest_is_not_text_is_malformed_at_load(mstore, sha):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)

    def bad(data):
        [item] = [i for i in data["items"] if i.get("id") == flag["id"]]
        item["cites"][1]["sha256"] = sha
    _rewrite_run(mstore, run, bad)
    for fmt in ("text", "diff"):
        assert "[%s | malformed: its cites are not records with digests]" % flag["id"] in review.show(mstore, run, fmt)
    assert proposals.load_run(mstore, run)["items"] == []


@pytest.mark.parametrize("key", ["id", "action"])
def test_r17_an_item_missing_its_id_or_action_is_malformed_at_load(mstore, key):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    _rewrite_run(mstore, run, lambda data: data["items"][0].pop(key))
    shown = review.show(mstore, run, "text")
    assert "malformed: its %s" % ("id is not an item id" if key == "id" else "action is not one the kernel knows") in shown
    assert proposals.load_run(mstore, run)["items"] == []
