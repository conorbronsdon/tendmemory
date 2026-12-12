"""Round ten review fixes: rechecks reuse the pass's snapshot, a receipt
name already taken is never rolled back, and an applied system_of_record
successor is witnessed."""

import json

import pytest

from conftest import ACME_ROW, REGISTER, commit_files
from test_slice_c_fixes3 import at_terminal, change_validity, contradiction, mstore, two_rules  # noqa: F401
from test_slice_c_fixes6 import person_at_terminal, reg  # noqa: F401
from test_source_registry import changed_register, pending_claim
from tendmemory import curate, proposals, review
from tendmemory.proposals import record_digest

APPROVED_ROW = "| Acme Hosting | Approved | 2026-11-18 |"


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


def test_r13_a_flag_binding_a_sensitive_record_never_names_it_in_the_plan(standard):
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
    assert b not in [rid for r in plan["rechecks"] for rid in r["records"] + r["forced"]]
    assert b not in [e["id"] for e in plan["selection"]]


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


def _rewrite_run(store, run, change):
    from conftest import git
    from tendmemory.recordfile import read_text

    path = store.root / "proposals" / run / "proposals.json"
    data = json.loads(read_text(path))
    change(data)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    git(store.root, "add", "-A")
    git(store.root, "commit", "-q", "-m", "notes: edit by hand")


def test_r16_a_valid_stale_resolution_on_a_record_named_malformed_keeps_its_new_read(mstore, at_terminal):
    from conftest import basic_input, hand_write
    from tendmemory.recordfile import read_text, split_record_file

    mstore.config_change("curators.contradiction", "on")
    a = mstore.capture(basic_input(id="malformed-input-rule", subject="git/merge/squash",
                                   claim="Always squash commits before merging.")).id
    b = mstore.capture(basic_input(id="squash-never", subject="git/history/keep",
                                   claim="Never squash commits before merging.")).id
    run, flag = contradiction(mstore, a, b)
    out = review.decide(mstore, run, resolve={flag["id"]: "retract:never_true@" + b},
                        statements={flag["id"]: "Never squash is wrong."}, confirm_as_person=True)
    # A record changes in substance after the review: the resolution is stale, not malformed.
    _, path = mstore._record_path(a)
    record, body = split_record_file(read_text(path))
    hand_write(mstore, "records", dict(record, valid_to="2028-01-01"), body, commit=True)
    applied = review.apply(mstore, run, out["review_sha256"])
    [stale] = applied.stale
    assert "malformed-input-rule" in stale["reasons"][0] and stale["new_read"], stale


# ------------- round 18: the earlier malformed cases refuse the run whole


def _flag_edit(change):
    def edit(data, flag):
        [item] = [i for i in data["items"] if i.get("id") == flag["id"]]
        change(item)
    return edit


EARLIER = {
    "bound names another record": _flag_edit(lambda i: i["bound"].append(dict(i["bound"][0], id="third-rule"))),
    "cites is a number": _flag_edit(lambda i: i.__setitem__("cites", 5)),
    "cites is null, bound": _flag_edit(lambda i: i.__setitem__("cites", None)),
    "cites is null, legacy": _flag_edit(lambda i: (i.pop("bound"), i.__setitem__("cites", None))),
    "bound is a number": _flag_edit(lambda i: i.__setitem__("bound", 5)),
    "bound is null": _flag_edit(lambda i: i.__setitem__("bound", None)),
    "bound is empty": _flag_edit(lambda i: i.__setitem__("bound", [])),
    "bound has no material": _flag_edit(lambda i: i.__setitem__("bound", [{"id": "squash-always"}])),
    "bound is a list of ids": _flag_edit(lambda i: i.__setitem__("bound", ["squash-always", "squash-never"])),
    "records on a flag": _flag_edit(lambda i: i.__setitem__("records", 5)),
    "cite digest is null": _flag_edit(lambda i: i["cites"][1].__setitem__("sha256", None)),
    "cite digest is a number": _flag_edit(lambda i: i["cites"][1].__setitem__("sha256", 5)),
    "no id": _flag_edit(lambda i: i.pop("id")),
    "no action": _flag_edit(lambda i: i.pop("action")),
}


@pytest.mark.parametrize("case", sorted(EARLIER))
def test_r18_each_earlier_malformed_flag_refuses_the_run_and_curation_runs(mstore, case):
    a, b = two_rules(mstore)
    from conftest import basic_input

    mstore.capture(basic_input(id="third-rule", subject="x/third", claim="Tabs."))
    run, flag = contradiction(mstore, a, b)
    _rewrite_run(mstore, run, lambda data: EARLIER[case](data, flag))
    for fmt in ("text", "diff", "json"):
        with pytest.raises(proposals.RunRefused, match="run %s is refused" % run):
            review.show(mstore, run, fmt)
    assert proposals.open_flags(mstore) == {}
    assert curate.curate(mstore, "contradiction", proposals=[]).rechecks == []


def test_r18_apply_refuses_a_resolution_whole_when_its_flag_became_malformed(mstore, at_terminal):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    mstore.renew_by_person(a, "2027-06-01", confirm_as_person=True)
    out = review.decide(mstore, run, resolve={flag["id"]: "retract:never_true@" + b},
                        statements={flag["id"]: "Never squash is wrong."}, confirm_as_person=True)
    _rewrite_run(mstore, run, lambda data: EARLIER["cites is a number"](data, flag))
    with pytest.raises(proposals.RunRefused):
        review.apply(mstore, run, out["review_sha256"])
    assert (mstore.root / "records" / (b + ".md")).exists()
