"""Second round of cross-family review fixes for slice C: no generated
statements and no stamp above its recomputed class, stale contradiction
flags, and malformed proposals refused one by one."""
import pytest

from tendmemory import authority as auth
from tendmemory import curate, gate, person, review
from tendmemory.gate import REJECT, GateContext
from tendmemory.proposals import load_run, open_flags, record_digest
from tendmemory.recordfile import read_text, split_record_file
from tendmemory.store import StoreError

from conftest import ACME_ROW, REGISTER, basic_input, selected_input, store_on, write_files

APPROVED = REGISTER.replace("| Acme Hosting | Pending | 2026-10-05 |", "| Acme Hosting | Approved | 2026-11-30 |")
NEW_CLAIM = "The Acme Hosting migration was approved on 2026-11-30."


@pytest.fixture
def at_terminal(monkeypatch):
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0])


@pytest.fixture
def mstore(tmp_path, clock, src):
    return store_on(tmp_path, clock, src, "minimal")


def two_rules(store):
    store.config_change("curators.contradiction", "on")
    a = store.capture(basic_input(id="squash-always", subject="git/merge/squash",
                                  claim="Always squash commits before merging.")).id
    b = store.capture(basic_input(id="squash-never", subject="git/history/keep",
                                  claim="Never squash commits before merging.")).id
    return a, b


def contradiction_run(store, a, b):
    flag = {"action": "flag", "target": a, "base_sha256": record_digest(store, a),
            "reasoning": "Following one breaks the other.",
            "cites": [{"id": i, "sha256": record_digest(store, i)} for i in (a, b)]}
    result = curate.curate(store, "contradiction", proposals=[flag], model="m")
    return result.run, result.items[0]["id"]


def stamps_above_recomputed(store):
    """Every place a record stamps a class higher than the kernel recomputes
    for what it rests on."""
    on = bool(store.config["modules"].get("authority"))
    bad = []
    for d in ("records", "history", "review"):
        for p in (store.root / d).glob("*.md"):
            record, _ = split_record_file(read_text(p))
            confirmed = isinstance(record.get("confirmation"), dict)
            sources = list(record.get("sources") or [])
            sources += list((record.get("retraction") or {}).get("evidence") or [])
            for s in sources:
                if "authority" in s:
                    now = auth.read_class(s, record.get("claim", ""), on, confirmed)
                    if auth.RANK[s["authority"]] > auth.RANK[now]:
                        bad.append((record["id"], "source " + s["ref"], s["authority"], now))
            if record.get("status") == "active" and "authority" in record:
                now = auth.effective_class(record, store._parent, on)
                if auth.RANK[record["authority"]] > auth.RANK[now]:
                    bad.append((record["id"], "authority", record["authority"], now))
            lv = (record.get("review") or {}).get("last_verified")
            if isinstance(lv, dict):
                named = [s for s in sources if s.get("ref") == lv.get("source_ref")]
                now = max((auth.read_class(s, record.get("claim", ""), on, confirmed) for s in named),
                          key=lambda c: auth.RANK[c], default="untrusted")
                if auth.RANK[lv.get("authority", "untrusted")] > auth.RANK[now]:
                    bad.append((record["id"], "last_verified", lv.get("authority"), now))
    return bad


# ------------------------------------------------------------ 1. no generated statements


def test_1_a_supersede_resolution_needs_the_persons_own_statement(sstore, at_terminal):
    a, b = two_rules(sstore)
    run, fid = contradiction_run(sstore, a, b)
    with pytest.raises(StoreError, match="statement"):
        review.decide(sstore, run, resolve={fid: "supersede@" + a},
                      successors={fid: "Squash only feature branches before merging."}, confirm_as_person=True)
    assert not (sstore.root / "proposals" / run / "decisions").exists()


def test_1_every_held_item_needs_the_persons_own_statement(sstore, at_terminal):
    rid = sstore.capture(basic_input()).id
    run = curate.retract(sstore, rid, "withdrawn").run
    with pytest.raises(StoreError, match="statement"):
        review.decide(sstore, run, accept=["retract-001"], confirm_as_person=True)


def test_1_the_successor_claim_is_verbatim_in_the_statement_or_confirmed(sstore, at_terminal):
    a, b = two_rules(sstore)
    run, fid = contradiction_run(sstore, a, b)
    claim = "Squash only feature branches before merging."
    with pytest.raises(StoreError, match="verbatim"):
        review.decide(sstore, run, resolve={fid: "supersede@" + a}, successors={fid: claim},
                      statements={fid: "Feature branches only."}, confirm_as_person=True)
    out = review.decide(sstore, run, resolve={fid: "supersede@" + a}, successors={fid: claim},
                        statements={fid: "Feature branches only."}, confirm_successors=[fid],
                        confirm_as_person=True)
    assert review.apply(sstore, run, out["review_sha256"]).applied == [fid]
    assert stamps_above_recomputed(sstore) == []


def test_1_codex_case_no_stamp_above_what_the_kernel_recomputes(sstore, at_terminal):
    a, b = two_rules(sstore)
    run, fid = contradiction_run(sstore, a, b)
    claim = "Squash only feature branches before merging."
    out = review.decide(sstore, run, resolve={fid: "supersede@" + a}, successors={fid: claim},
                        statements={fid: "We agreed: " + claim}, confirm_as_person=True)
    assert review.apply(sstore, run, out["review_sha256"]).applied == [fid]
    succ = sstore.load(sstore.load(a)[1]["superseded_by"])[1]
    on = bool(sstore.config["modules"].get("authority"))
    for s in succ["sources"]:
        assert s.get("authority", "agent_report") == auth.read_class(s, succ["claim"], on)
    lv = succ["review"].get("last_verified")
    assert lv is None or auth.RANK[lv["authority"]] <= auth.RANK[auth.read_class(succ["sources"][0], succ["claim"], on)]
    assert stamps_above_recomputed(sstore) == []


def test_1_property_no_applied_record_stamps_above_its_recomputed_class(sstore, src, at_terminal):
    # A held retract, a confirm, a downgraded supersede resolved to its original.
    r1 = sstore.capture(basic_input()).id
    run = curate.retract(sstore, r1, "never_true").run
    out = review.decide(sstore, run, accept=["retract-001"], statements={"retract-001": "I never said that."},
                        confirm_as_person=True)
    review.apply(sstore, run, out["review_sha256"])
    r2 = sstore.capture(selected_input()).id
    p = {"action": "confirm", "target": r2, "base_sha256": record_digest(sstore, r2),
         "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}
    run = curate.curate(sstore, "rot", proposals=[p]).run
    out = review.decide(sstore, run, accept=["rot-001"], statements={"rot-001": "Still pending; I checked."},
                        confirm_as_person=True)
    assert review.apply(sstore, run, out["review_sha256"]).applied == ["rot-001"]
    write_files(src, {"ops/approvals.md": APPROVED})
    p = {"action": "supersede", "target": r2, "base_sha256": record_digest(sstore, r2), "valid_to": "2026-12-07",
         "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}], "successor": {"claim": NEW_CLAIM}}
    run = curate.curate(sstore, "rot", proposals=[p]).run
    fid = [i["id"] for i in load_run(sstore, run)["items"] if i.get("downgraded_from")][0]
    out = review.decide(sstore, run, resolve={fid: "original"}, statements={fid: NEW_CLAIM},
                        confirm_as_person=True)
    assert review.apply(sstore, run, out["review_sha256"]).applied == [fid]
    assert stamps_above_recomputed(sstore) == []


# ------------------------------------------------------------ 2. stale contradiction flags


def supersede_now(store, rid, src):
    write_files(src, {"ops/x.md": "Squash merges are banned.\n"})
    p = {"action": "supersede", "target": rid, "base_sha256": record_digest(store, rid),
         "evidence": [{"ref": "ops/x.md", "select": {"kind": "whole"}}],
         "successor": {"claim": "Squash merges are banned."}}
    run = curate.curate(store, "rot", proposals=[p]).run
    out = review.decide(store, run, accept=["rot-001"], confirm_as_person=True)
    assert review.apply(store, run, out["review_sha256"]).applied == ["rot-001"]


def test_2_a_flag_whose_cited_record_was_superseded_cannot_be_resolved(mstore, src, at_terminal):
    a, b = two_rules(mstore)
    run, fid = contradiction_run(mstore, a, b)
    supersede_now(mstore, a, src)
    with pytest.raises(StoreError, match="stale"):
        review.decide(mstore, run, resolve={fid: "retract:never_true@" + b},
                      statements={fid: "Never squash is wrong."}, confirm_as_person=True)
    # It no longer labels anything, so a new pass can raise it again.
    assert fid not in [i["id"] for flags in open_flags(mstore).values() for _, i in flags]


def test_2_a_cited_record_that_changes_after_review_makes_the_resolution_stale(mstore, src, at_terminal):
    a, b = two_rules(mstore)
    run, fid = contradiction_run(mstore, a, b)
    out = review.decide(mstore, run, resolve={fid: "retract:never_true@" + b},
                        statements={fid: "Never squash is wrong."}, confirm_as_person=True)
    supersede_now(mstore, a, src)
    result = review.apply(mstore, run, out["review_sha256"])
    assert result.applied == [] and result.stale and result.stale[0]["id"] == fid
    assert mstore.load(b)[1]["status"] == "active"


# ------------------------------------------------------------ 3. malformed proposals


BAD = [[], {}, None, 7, True, "x" * 200_000]


def valid(store, a, b, action):
    base = {"target": b, "base_sha256": record_digest(store, b),
            "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}], "reasoning": "r"}
    extra = {
        "supersede": {"successor": {"claim": "New."}, "valid_to": "2026-12-07"},
        "repoint": {"successor": {"claim": "New.", "pointer": {"ref": "ops/approvals.md",
                                                                "select": dict(ACME_ROW)}}},
        "retract": {"kind": "never_true", "reason": "Wrong."},
        "merge": {"survivor": a, "survivor_sha256": record_digest(store, a)},
        "down_weight": {"factor": 0.5, "reason": "Rare."},
        "confirm": {}, "amend": {}, "flag": {},
    }[action]
    return dict(base, action=action, **extra)


@pytest.mark.parametrize("action", ["supersede", "repoint", "retract", "merge", "down_weight", "confirm",
                                    "amend", "flag"])
def test_3_every_malformed_field_is_refused_on_its_own(mstore, action):
    a = mstore.capture(selected_input()).id
    b = mstore.capture(basic_input(id="dup-of-a", subject="x/dup")).id
    ctx = GateContext.for_curate(mstore, "rot")
    good = valid(mstore, a, b, action)
    assert gate.check(mstore, good, ctx).outcome != REJECT, gate.check(mstore, good, ctx).reasons
    fields = sorted(set(good) | {"id", "confidence", "cites", "survivor", "successor", "factor", "valid_from",
                                  "review_tier"})
    for f in fields:
        for bad in BAD:
            if (action, f, bad) == ("retract", "evidence", []):
                continue   # a retract with no evidence is held for the person's statement (DESIGN section 6)
            p = dict(good, **{f: bad})
            res = gate.check(mstore, p, ctx)
            assert res.outcome == REJECT and res.reasons and all(isinstance(r, str) for r in res.reasons), (f, bad)
            if bad is None:
                assert "null" in res.reasons[0], (f, res.reasons)   # said plainly, before any use


def test_3_a_malformed_proposal_never_aborts_the_pass(mstore):
    a = mstore.capture(selected_input()).id
    b = mstore.capture(basic_input(id="dup-of-a", subject="x/dup")).id
    good = valid(mstore, a, b, "down_weight")
    bad = [dict(valid(mstore, a, b, "merge"), survivor=[a]), dict(good, evidence=None), dict(good, target={"x": 1}),
           dict(valid(mstore, a, b, "supersede"), successor=[]), "not an object"]
    result = curate.curate(mstore, "rot", proposals=bad + [good])
    assert [i["action"] for i in result.items if i["origin"] == "runtime"] == ["down_weight"]
    assert len([r for r in result.rejected if r["origin"] == "runtime"]) == len(bad)


def test_1_at_apply_a_statement_counts_only_for_a_claim_it_holds_or_confirms(sstore):
    # A decision record written by hand cannot skip review's verbatim check:
    # the gate classes the statement from what it says (choice 68).
    a, b = two_rules(sstore)
    claim = "Squash only feature branches before merging."
    by = sstore.config["principal"]

    def gated(text, confirms=False):
        item = {"id": "contradiction-001", "action": "supersede", "target": a,
                "base_sha256": record_digest(sstore, a), "evidence": [], "resolved_from": "contradiction-001",
                "successor": {"claim": claim, "mode": "value"},
                "review_source": {"ref": "review:run-a/1#contradiction-001", "authority": "agent_report",
                                  "observed_at": "2026-12-07T12:00:00Z", "quote": text}}
        st = {"by": by, "at": "2026-12-07T12:00:00Z", "text": text}
        if confirms:
            st["confirms_successor"] = True
        ctx = GateContext.for_apply(sstore, "contradiction", {"run": "run-a", "seq": 1, "by": by,
                                                               "statements": {"contradiction-001": st}})
        return gate.check(sstore, item, ctx)

    res = gated("Feature branches only.")
    assert res.outcome == REJECT and "verbatim" in " ".join(res.reasons)
    assert gated("We agreed: " + claim).outcome == "pass"
    assert gated("Feature branches only.", confirms=True).outcome == "pass"


def test_1_the_verbatim_rule_holds_at_apply_with_authority_off(mstore):
    a, b = two_rules(mstore)
    claim = "Squash only feature branches before merging."
    by = mstore.config["principal"]
    assert not mstore.config["modules"].get("authority")

    def gated(text, confirms=False):
        item = {"id": "contradiction-001", "action": "supersede", "target": a,
                "base_sha256": record_digest(mstore, a), "evidence": [], "resolved_from": "contradiction-001",
                "successor": {"claim": claim, "mode": "value"},
                "review_source": {"ref": "review:run-a/1#contradiction-001", "authority": "agent_report",
                                  "observed_at": "2026-12-07T12:00:00Z", "quote": text}}
        st = {"by": by, "at": "2026-12-07T12:00:00Z", "text": text}
        if confirms:
            st["confirms_successor"] = True
        ctx = GateContext.for_apply(mstore, "contradiction", {"run": "run-a", "seq": 1, "by": by,
                                                               "statements": {"contradiction-001": st}})
        return gate.check(mstore, item, ctx)

    res = gated("Feature branches only.")
    assert res.outcome == REJECT and "verbatim" in " ".join(res.reasons)
    assert gated("We agreed: " + claim).outcome == "pass"
    assert gated("Feature branches only.", confirms=True).outcome == "pass"


def test_1_confirm_successor_names_an_item_with_a_successor(sstore, at_terminal):
    rid = sstore.capture(basic_input()).id
    run = curate.retract(sstore, rid, "withdrawn").run
    with pytest.raises(StoreError, match="confirm-successor"):
        review.decide(sstore, run, accept=["retract-001"], statements={"retract-001": "Forget it."},
                      confirm_successors=["retract-001"], confirm_as_person=True)


# ------------------------------------------------------------ 3. nested fields and apply


NESTED = {
    "successor": ["id", "claim", "mode", "pointer", "body"],
    "pointer": ["ref", "select"],
    "evidence": ["ref", "select", "quote", "sha256"],
    "cites": ["id", "sha256"],
}


def nested_cases(store, a, b):
    sup = valid(store, a, b, "supersede")
    rep = valid(store, a, b, "repoint")
    flag = {"action": "flag", "target": b, "base_sha256": record_digest(store, b), "reasoning": "r",
            "cites": [{"id": i, "sha256": record_digest(store, i)} for i in (a, b)]}
    down = valid(store, a, b, "down_weight")
    for f in NESTED["successor"]:
        yield sup, lambda p, v, f=f: p["successor"].__setitem__(f, v)
    for f in NESTED["pointer"]:
        yield rep, lambda p, v, f=f: p["successor"]["pointer"].__setitem__(f, v)
    for f in NESTED["evidence"]:
        yield down, lambda p, v, f=f: p["evidence"][0].__setitem__(f, v)
    for f in NESTED["cites"]:
        yield flag, lambda p, v, f=f: p["cites"][0].__setitem__(f, v)


def test_3_every_malformed_nested_field_is_refused_on_its_own(mstore):
    import copy

    a = mstore.capture(selected_input()).id
    b = mstore.capture(basic_input(id="dup-of-a", subject="x/dup")).id
    ctx = GateContext.for_curate(mstore, "rot")
    n = 0
    for good, put in nested_cases(mstore, a, b):
        assert gate.check(mstore, good, ctx).outcome != REJECT, (good, gate.check(mstore, good, ctx).reasons)
        for bad in BAD:
            p = copy.deepcopy(good)
            put(p, bad)
            res = gate.check(mstore, p, ctx)
            assert res.outcome == REJECT and res.reasons, (put.__defaults__, repr(bad)[:20], res.outcome)
            if bad is None and good["action"] in ("supersede", "down_weight"):
                assert "null" in res.reasons[0], (put.__defaults__, res.reasons)   # successor and evidence
            n += 1
    assert n == len(BAD) * sum(len(v) for v in NESTED.values())


def test_3_at_apply_a_malformed_item_is_refused_and_the_rest_applies(mstore, at_terminal, monkeypatch):
    a = mstore.capture(selected_input()).id
    b = mstore.capture(basic_input(id="dup-of-a", subject="x/dup")).id
    ps = [{"action": "down_weight", "target": t, "base_sha256": record_digest(mstore, t), "factor": 0.5,
           "reason": "Rare.", "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]} for t in (a, b)]
    run = curate.curate(mstore, "rot", proposals=ps).run
    out = review.decide(mstore, run, accept=["rot-001", "rot-002"], confirm_as_person=True)
    real = review.plan_writes

    def plan(store, item, shown, run_):
        if item["target"] == a:
            raise TypeError("malformed")
        return real(store, item, shown, run_)

    monkeypatch.setattr(review, "plan_writes", plan)
    result = review.apply(mstore, run, out["review_sha256"])
    assert result.applied == ["rot-002"] and result.refused[0]["id"] == "rot-001"
    assert "down_weight" in mstore.load(b)[1]["retrieval"]


def test_2_a_flag_binding_a_malformed_record_is_stale(mstore):
    from tendmemory.proposals import flag_stale

    a = mstore.capture(selected_input()).id
    good = {"action": "flag", "target": a, "base_sha256": record_digest(mstore, a)}
    assert flag_stale(mstore, good) is None
    assert flag_stale(mstore, "not a flag") == "the flag is malformed"
    assert "malformed" in flag_stale(mstore, dict(good, cites=[7]))
    assert "malformed" in flag_stale(mstore, dict(good, base_sha256=None))


def test_3_a_pointer_successor_passes_the_capture_pointer_check_at_the_gate(mstore):
    a = mstore.capture(selected_input()).id
    b = mstore.capture(basic_input(id="dup-of-a", subject="x/dup")).id
    ctx = GateContext.for_curate(mstore, "rot")
    good = valid(mstore, a, b, "repoint")
    assert gate.check(mstore, good, ctx).outcome != REJECT
    bad = valid(mstore, a, b, "repoint")
    bad["successor"]["pointer"] = {"ref": "ops/../../outside.md", "select": dict(ACME_ROW)}
    res = gate.check(mstore, bad, ctx)
    assert res.outcome == REJECT and "pointer" in " ".join(res.reasons)


def test_3_a_filesystem_error_on_one_proposal_refuses_only_that_one(mstore, monkeypatch):
    # Windows without long paths raises ValueError on a long locator; the
    # proposal is refused on its own and the pass runs on.
    a = mstore.capture(selected_input()).id
    b = mstore.capture(basic_input(id="dup-of-a", subject="x/dup")).id
    real = gate.locate

    def locate(store, ref):
        if ref.startswith("long/"):
            raise ValueError("stat: path too long for Windows")
        return real(store, ref)

    monkeypatch.setattr(gate, "locate", locate)
    good = valid(mstore, a, b, "down_weight")
    bad = dict(good, evidence=[{"ref": "long/" + "x" * 300, "select": dict(ACME_ROW)}])
    res = gate.check(mstore, bad, GateContext.for_curate(mstore, "rot"))
    assert res.outcome == REJECT and "cannot be checked" in res.reasons[0]
    result = curate.curate(mstore, "rot", proposals=[bad, good])
    assert [i["action"] for i in result.items if i["origin"] == "runtime"] == ["down_weight"]
