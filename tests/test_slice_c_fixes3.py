"""Third round of cross-family review fixes for slice C: shape before
anything, contradictions that are rechecked rather than lost, and exit
status for partial applies and passes."""
import json

import pytest

from tendmemory import curate, person, review
from tendmemory.cli import main
from tendmemory import proposals as props
from tendmemory.proposals import load_run, open_flags, record_digest
from tendmemory.recordfile import read_text, split_record_file
from tendmemory.store import StoreError

from conftest import ACME_ROW, basic_input, hand_write, selected_input, store_on


@pytest.fixture
def at_terminal(monkeypatch):
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0])


@pytest.fixture
def mstore(tmp_path, clock, src):
    return store_on(tmp_path, clock, src, "minimal")


def down(store, rid, n=0):
    return {"action": "down_weight", "target": rid, "base_sha256": record_digest(store, rid), "factor": 0.5,
            "reason": "Rarely used %d." % n, "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}


# ------------------------------------------------------------ 1. shape before anything


ID_POSITIONS = ["cites.0.id", "cites.1.id", "cites.0.sha256", "successor.id", "survivor", "target",
                "evidence.0.ref", "successor.pointer.ref"]
UNHASHABLE = [[], {}, None, 7]


def malformed(store, a, b, where, bad):
    if where.startswith("cites"):
        p = {"action": "flag", "target": a, "base_sha256": record_digest(store, a), "reasoning": "They clash.",
             "cites": [{"id": i, "sha256": record_digest(store, i)} for i in (a, b)]}
    elif where.startswith("successor.pointer"):
        p = {"action": "repoint", "target": a, "base_sha256": record_digest(store, a),
             "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}],
             "successor": {"claim": "New.", "pointer": {"ref": "ops/approvals.md", "select": dict(ACME_ROW)}}}
    elif where.startswith("successor"):
        p = {"action": "supersede", "target": a, "base_sha256": record_digest(store, a),
             "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}], "successor": {"claim": "New."}}
    elif where == "survivor":
        p = {"action": "merge", "target": a, "base_sha256": record_digest(store, a), "survivor": b,
             "survivor_sha256": record_digest(store, b),
             "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}
    else:
        p = down(store, a)
    node, *path = where.split(".")
    holder, key = p, node
    for step in path:
        holder = holder[key]
        key = int(step) if step.isdigit() else step
    holder[key] = bad
    return p


def test_1_every_unhashable_id_is_refused_first_and_a_valid_proposal_still_applies(mstore, at_terminal):
    a = mstore.capture(selected_input()).id
    b = mstore.capture(basic_input(id="dup-of-a", subject="x/dup")).id
    for where in ID_POSITIONS:
        for bad in UNHASHABLE:
            p = malformed(mstore, a, b, where, bad)
            result = curate.curate(mstore, "rot", proposals=[p, down(mstore, b, len(where))])
            kept = [i for i in result.items if i["origin"] == "runtime"]
            assert [i["action"] for i in kept] == ["down_weight"], (where, bad, result.rejected)
            assert len([r for r in result.rejected if r["origin"] == "runtime"]) == 1, (where, bad)
            out = review.decide(mstore, result.run, accept=[kept[0]["id"]], confirm_as_person=True)
            assert review.apply(mstore, result.run, out["review_sha256"]).applied == [kept[0]["id"]], (where, bad)


# ------------------------------------------------------------ 2. contradictions are rechecked, not lost


def two_rules(store):
    store.config_change("curators.contradiction", "on")
    a = store.capture(basic_input(id="squash-always", subject="git/merge/squash",
                                  claim="Always squash commits before merging.")).id
    b = store.capture(basic_input(id="squash-never", subject="git/history/keep",
                                  claim="Never squash commits before merging.")).id
    return a, b


def contradiction(store, a, b):
    flag = {"action": "flag", "target": a, "base_sha256": record_digest(store, a),
            "reasoning": "Following one breaks the other.",
            "cites": [{"id": i, "sha256": record_digest(store, i)} for i in (a, b)]}
    result = curate.curate(store, "contradiction", proposals=[flag], model="m")
    return result.run, result.items[0]


def labelled(store, fid):
    return fid in [i["id"] for flags in open_flags(store).values() for _, i in flags]


def change_validity(store, rid):
    _, path = store._record_path(rid)
    record, body = split_record_file(read_text(path))
    hand_write(store, "records", dict(record, valid_to="2027-12-31"), body, commit=True)


def test_2_a_review_date_change_leaves_the_flag_open(mstore, at_terminal):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    mstore.renew_by_person(a, "2027-06-01", confirm_as_person=True)
    assert props.flag_state(mstore, run, flag)[0] == "open" and labelled(mstore, flag["id"])
    out = review.decide(mstore, run, resolve={flag["id"]: "retract:never_true@" + b},
                        statements={flag["id"]: "Never squash is wrong."}, confirm_as_person=True)
    assert review.apply(mstore, run, out["review_sha256"]).applied == [flag["id"]]


def test_2_codex_repro_a_review_date_change_then_a_budgeted_pass(mstore, at_terminal):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    mstore.renew_by_person(a, "2027-06-01", confirm_as_person=True)
    result = curate.curate(mstore, "contradiction", proposals=[], budget_tokens=1)   # selects neither
    assert labelled(mstore, flag["id"]) and props.flag_state(mstore, run, flag)[0] == "open"
    assert result.rechecks == []


def test_2_a_material_change_with_both_active_needs_a_recheck_that_selects_the_pair(mstore):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    assert props.flag_state(mstore, run, flag)[0] == "needs_recheck"
    assert labelled(mstore, flag["id"])                         # recall keeps the label
    plan = curate.plan(mstore, "contradiction", budget_tokens=1)
    assert {e["id"] for e in plan["selection"]} >= {a, b}       # ahead of the budget
    assert [(r["flag"], r["records"], r["forced"]) for r in plan["rechecks"]] == [("%s#%s" % (run, flag["id"]), [a, b], [a, b])]
    # A pass that does none of the three leaves it pending, and the label stays.
    result = curate.curate(mstore, "contradiction", proposals=[], budget_tokens=1)
    inputs = json.loads(read_text(mstore.root / "proposals" / result.run / "inputs.json"))
    assert {e["id"] for e in inputs["selected"]} >= {a, b}
    assert [r["outcome"] for r in result.rechecks] == ["pending"] and labelled(mstore, flag["id"])
    # Re-raising it closes the old flag; the new one carries the label.
    run2, new = contradiction(mstore, a, b)
    assert props.flag_state(mstore, run, flag)[0] == "closed" and labelled(mstore, new["id"])
    assert [r["outcome"] for r in load_run(mstore, run2)["rechecks"]] == ["re-raised"]


def plan_id(store):
    return curate.plan(store, "contradiction")["plan_id"]


def gone_run(store):
    a, b = two_rules(store)
    run, flag = contradiction(store, a, b)
    change_validity(store, a)
    ref = "%s#%s" % (run, flag["id"])
    with pytest.raises(StoreError, match="recheck"):
        curate.curate(store, "contradiction", proposals=[], gone=["%s#contradiction-009" % run],
                      plan_id=plan_id(store))
    result = curate.curate(store, "contradiction", proposals=[], gone=[ref], plan_id=plan_id(store))
    [g] = [i for i in result.items if i["action"] == "conflict_gone"]
    return run, flag, ref, result, g


def test_2_a_curators_gone_leaves_the_label_up_until_a_person_accepts_it(mstore, at_terminal):
    run, flag, ref, result, g = gone_run(mstore)
    assert g["recheck_of"] == ref and g["held_for_person"] is True
    assert [r["outcome"] for r in result.rechecks] == ["gone-for-review"]
    # The curator's word alone drops nothing: the label stays.
    assert props.flag_state(mstore, run, flag)[0] == "needs_recheck" and labelled(mstore, flag["id"])
    # The forced selection stops while a person has it.
    assert curate.plan(mstore, "contradiction", budget_tokens=1)["rechecks"] == []
    with pytest.raises(StoreError, match="statement"):
        review.decide(mstore, result.run, accept=[g["id"]], confirm_as_person=True)
    out = review.decide(mstore, result.run, accept=[g["id"]], statements={g["id"]: "They no longer conflict."},
                        confirm_as_person=True)
    assert props.flag_state(mstore, run, flag)[0] == "closed" and not labelled(mstore, flag["id"])
    assert review.apply(mstore, result.run, out["review_sha256"]).applied == [g["id"]]


def test_2_a_rejected_gone_puts_the_recheck_back(mstore, at_terminal):
    run, flag, ref, result, g = gone_run(mstore)
    review.decide(mstore, result.run, reject=[g["id"]], confirm_as_person=True)
    assert labelled(mstore, flag["id"])
    assert [r["flag"] for r in curate.plan(mstore, "contradiction", budget_tokens=1)["rechecks"]] == [ref]


def test_2_a_proposed_change_satisfies_the_recheck(mstore):
    a = mstore.capture(selected_input()).id
    flag = {"action": "flag", "target": a, "base_sha256": record_digest(mstore, a), "reasoning": "Looks rare.",
            "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}
    first = curate.curate(mstore, "rot", proposals=[flag])
    [item] = [i for i in first.items if i["origin"] == "runtime"]
    change_validity(mstore, a)
    assert props.flag_state(mstore, first.run, item)[0] == "needs_recheck"
    result = curate.curate(mstore, "rot", proposals=[down(mstore, a)])
    assert [r["outcome"] for r in result.rechecks] == ["proposed"]
    assert props.flag_state(mstore, first.run, item)[0] == "closed"


def test_2_a_needs_recheck_flag_cannot_be_resolved_at_review(mstore, at_terminal):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    with pytest.raises(StoreError, match="recheck"):
        review.decide(mstore, run, resolve={flag["id"]: "retract:never_true@" + b},
                      statements={flag["id"]: "Never squash is wrong."}, confirm_as_person=True)


# ------------------------------------------------------------ 3. exit status


def run_cli(*args):
    return main(list(args))


def test_3_apply_exits_3_when_partial_and_1_when_nothing_applied(mstore, capsys, at_terminal):
    a = mstore.capture(selected_input()).id
    b = mstore.capture(basic_input(id="dup-of-a", subject="x/dup")).id
    result = curate.curate(mstore, "rot", proposals=[down(mstore, a), down(mstore, b)])
    out = review.decide(mstore, result.run, accept=["rot-001", "rot-002"], confirm_as_person=True)
    mstore.renew_by_person(a, "2027-06-01", confirm_as_person=True)      # a changes after review
    capsys.readouterr()
    assert run_cli("--store", str(mstore.root), "apply", result.run, "--confirm", out["review_sha256"],
                   "--json") == 3
    data = json.loads(capsys.readouterr().out)
    assert data["counts"] == {"applied": 1, "refused": 1, "stale": 0}
    result = curate.curate(mstore, "rot", proposals=[down(mstore, a, 1)])
    out = review.decide(mstore, result.run, accept=["rot-001"], confirm_as_person=True)
    mstore.renew_by_person(a, "2027-07-01", confirm_as_person=True)
    assert run_cli("--store", str(mstore.root), "apply", result.run, "--confirm", out["review_sha256"]) == 1


def test_3_curate_exits_3_when_some_are_refused_and_1_when_all_are(mstore, capsys, tmp_path):
    a = mstore.capture(selected_input()).id
    good, bad = down(mstore, a), dict(down(mstore, a), factor=7)
    f = tmp_path / "p.json"
    f.write_text(json.dumps([bad, good]), encoding="utf-8")
    capsys.readouterr()
    assert run_cli("--store", str(mstore.root), "curate", "rot", "--proposals", str(f), "--json") == 3
    data = json.loads(capsys.readouterr().out)
    assert data["counts"]["refused"] == 1 and data["counts"]["stale"] == 0 and data["counts"]["kept"] >= 1
    f.write_text(json.dumps([bad]), encoding="utf-8")
    assert run_cli("--store", str(mstore.root), "curate", "rot", "--proposals", str(f)) == 1


def test_2_a_flag_with_a_malformed_binding_is_closed(mstore):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    assert props.flag_state(mstore, run, flag)[0] == "open"
    for bad in ([], [{"id": a}], [{"id": 7, "material": "x"}], "x"):
        assert props.flag_state(mstore, run, dict(flag, bound=bad))[0] == "closed", bad


def test_2_a_superseded_record_closes_the_flag_rather_than_rechecking(mstore):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    _, path = mstore._record_path(b)
    record, body = split_record_file(read_text(path))
    hand_write(mstore, "records", dict(record, status="retracted"), body, commit=True)
    assert props.flag_state(mstore, run, flag)[0] == "closed" and not labelled(mstore, flag["id"])


def test_1_shape_refuses_every_malformed_id_before_any_lookup(mstore, monkeypatch):
    from tendmemory import gate

    a = mstore.capture(selected_input()).id
    b = mstore.capture(basic_input(id="dup-of-a", subject="x/dup")).id
    cases = [(where, bad, malformed(mstore, a, b, where, bad)) for where in ID_POSITIONS for bad in UNHASHABLE]
    ctx = gate.GateContext.for_curate(mstore, "rot", selection={a, b})

    def no_lookup(*args, **kw):
        raise AssertionError("a lookup ran before the proposal's shape was checked")

    for name in ("locate", "_target", "record_digest", "repeats_rejection"):
        monkeypatch.setattr(gate, name, no_lookup)
    monkeypatch.setattr(type(mstore), "_capture_pointer", no_lookup)
    monkeypatch.setattr(type(mstore), "_record_path", no_lookup)
    for where, bad, p in cases:
        res = gate.check(mstore, p, ctx)
        assert res.outcome == "reject", (where, bad, res)


def selected_ids(store, run):
    return {e["id"] for e in json.loads(read_text(store.root / "proposals" / run / "inputs.json"))["selected"]}


def test_2_codex_repro_rechecks_never_starve_ordinary_curation_and_escalate(mstore, at_terminal):
    a, b = two_rules(mstore)
    c = mstore.capture(basic_input(id="third-rule", subject="x/third", claim="Tabs, not spaces.")).id
    run, flag = contradiction(mstore, a, b)
    mstore.config_change("curation.records", 2)
    change_validity(mstore, a)
    ref = "%s#%s" % (run, flag["id"])
    seen = set()
    for n in (1, 2):
        result = curate.curate(mstore, "contradiction", proposals=[])
        ids = selected_ids(mstore, result.run)
        assert len(ids) <= 2 and len(ids & {a, b}) <= 1, ids      # at most half the cap is forced
        assert [r["outcome"] for r in result.rechecks] == ["pending"]
        seen |= ids
    assert c in seen                                             # ordinary curation reached it
    assert props.flag_state(mstore, run, flag)[0] == "recheck_escalated" and labelled(mstore, flag["id"])
    assert curate.plan(mstore, "contradiction")["rechecks"] == []   # no longer forced
    assert any(ref in w and "recheck_escalated" in w for w in mstore.doctor().warnings)
    # A person decides it in review against the records as they are now.
    out = review.decide(mstore, run, resolve={flag["id"]: "retract:never_true@" + b},
                        statements={flag["id"]: "Never squash is wrong."}, confirm_as_person=True)
    assert review.apply(mstore, run, out["review_sha256"]).applied == [flag["id"]]


def test_2_a_gone_item_never_settles_another_recheck_on_the_same_record(mstore, at_terminal):
    a, b = two_rules(mstore)
    c = mstore.capture(basic_input(id="squash-sometimes", subject="git/merge/sometimes",
                                   claim="Squash commits only on Fridays.")).id
    run1, f1 = contradiction(mstore, a, b)
    run2, f2 = contradiction(mstore, a, c)
    change_validity(mstore, a)
    # Report the first recheck the pass settles gone, so its item exists
    # when the second (sharing a record) is settled.
    ref1, ref2 = [r["flag"] for r in curate.plan(mstore, "contradiction")["rechecks"]]
    f2 = f2 if ref2.endswith("#" + f2["id"]) and ref2.startswith(run2) else f1
    result = curate.curate(mstore, "contradiction", proposals=[], gone=[ref1], plan_id=plan_id(mstore))
    outcomes = {r["flag"]: r["outcome"] for r in result.rechecks}
    assert outcomes == {ref1: "gone-for-review", ref2: "pending"}
    assert labelled(mstore, f2["id"])
    [g] = [i for i in result.items if i["action"] == "conflict_gone"]
    labels = [(r, i["id"]) for flags in open_flags(mstore).values() for r, i in flags]
    assert (result.run, g["id"]) not in labels                  # the report itself is no label
    # Only the kernel writes one: a curator cannot propose it.
    smuggled = curate.curate(mstore, "contradiction", proposals=[dict(g, id=None)])
    assert smuggled.items == [] and smuggled.rejected


def change_claim(store, rid, claim):
    _, path = store._record_path(rid)
    record, body = split_record_file(read_text(path))
    hand_write(store, "records", dict(record, claim=claim), body, commit=True)


def test_2_a_gone_report_from_a_pass_that_omitted_a_record_is_refused(mstore, at_terminal):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    mstore.config_change("curation.records", 2)                 # one forced record per pass
    change_validity(mstore, a)
    ref = "%s#%s" % (run, flag["id"])
    [r] = curate.plan(mstore, "contradiction")["rechecks"]
    assert len(r["forced"]) == 1
    with pytest.raises(StoreError, match="every record"):
        curate.curate(mstore, "contradiction", proposals=[], gone=[ref], plan_id=plan_id(mstore))
    assert labelled(mstore, flag["id"])


def test_2_codex_repro_gone_report_is_stale_once_a_record_changes(mstore, at_terminal):
    run, flag, ref, result, g = gone_run(mstore)
    assert sorted(b["id"] for b in g["bound"]) == sorted(g["records"])
    a, b = g["records"]
    change_claim(mstore, b, "Never squash commits, not even on main.")   # before review
    with pytest.raises(StoreError, match="stale"):
        review.decide(mstore, result.run, accept=[g["id"]], statements={g["id"]: "They no longer conflict."},
                      confirm_as_person=True)
    assert labelled(mstore, flag["id"])
    # The recheck is forced again (it was never left pending, so not escalated).
    assert [x["flag"] for x in curate.plan(mstore, "contradiction")["rechecks"]] == [ref]


def test_2_a_record_change_between_review_and_apply_keeps_the_label(mstore, at_terminal):
    run, flag, ref, result, g = gone_run(mstore)
    out = review.decide(mstore, result.run, accept=[g["id"]], statements={g["id"]: "They no longer conflict."},
                        confirm_as_person=True)
    assert not labelled(mstore, flag["id"])                      # accepted, records as read
    change_claim(mstore, g["records"][1], "Never squash commits, not even on main.")
    assert labelled(mstore, flag["id"])                          # stale before apply runs
    res = review.apply(mstore, result.run, out["review_sha256"])
    assert res.applied == [] and [s["id"] if isinstance(s, dict) else s for s in res.stale] == [g["id"]]
    assert labelled(mstore, flag["id"])
    assert [x["flag"] for x in curate.plan(mstore, "contradiction")["rechecks"]] == [ref]
