"""Curator passes (DESIGN section 5, Curate and Curators; section 12, budgets).

Tests named test_NN_* implement DESIGN section 9 conformance test NN, or the
part of it this slice reaches."""
import json
import subprocess
from datetime import timedelta

import pytest

from tendmemory import curate, gate
from tendmemory.proposals import load_run, record_digest
from tendmemory.store import StoreError

from conftest import (
    ACME_ROW, REGISTER, basic_input, git_log, hand_write, selected_input, store_on, write_files,
)

APPROVED = REGISTER.replace("| Acme Hosting | Pending | 2026-10-05 |", "| Acme Hosting | Approved | 2026-11-30 |")


def tracked(store):
    out = subprocess.run(["git", "ls-files"], cwd=store.root, capture_output=True, text=True,
                         encoding="utf-8", check=True).stdout
    return set(out.split())


def records_snapshot(store):
    return {p.relative_to(store.root).as_posix(): p.read_bytes()
            for d in ("records", "history", "review") for p in (store.root / d).glob("*.md")}


def pass_receipts(store):
    out = []
    for p in sorted((store.root / "receipts").glob("*-pass.json")):
        out.append(json.loads(p.read_text(encoding="utf-8")))
    return out


# ------------------------------------------------------------ the pass itself


def test_a_pass_writes_proposals_and_a_receipt_and_never_a_record(sstore, src):
    rid = sstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    before = records_snapshot(sstore)
    result = curate.curate(sstore, "rot")
    assert records_snapshot(sstore) == before
    data = load_run(sstore, result.run)
    assert [i["target"] for i in data["items"]] == [rid]
    assert data["items"][0]["action"] == "flag"
    assert data["items"][0]["id"] == "rot-001"
    files = tracked(sstore)
    assert "proposals/%s/proposals.json" % result.run in files
    assert "proposals/%s/inputs.json" % result.run in files
    log = subprocess.run(["git", "log", "-1", "--format=%B"], cwd=sstore.root, capture_output=True,
                         text=True, encoding="utf-8").stdout
    assert log.startswith("tendmem curate: rot")
    assert "Acme" not in log and "pending" not in log.lower() and "register" not in log.lower()


def test_35_every_pass_receipt_names_curator_prompt_digest_runtime_and_unverified_model(sstore):
    sstore.capture(selected_input())
    curate.curate(sstore, "rot", model="example-model-7")
    curate.curate(sstore, "lint")
    receipts = pass_receipts(sstore)
    assert [r["curator"] for r in receipts] == ["rot", "lint"]
    for r in receipts:
        assert r["prompt_sha256"] == curate.prompt_digest(r["curator"])
        assert len(r["prompt_sha256"]) == 64
        assert r["runtime"] == "test-runtime"
    assert receipts[0]["model"] == {"name": "example-model-7", "reported_by": "runtime", "verified": False}
    assert receipts[1]["model"] is None


def test_the_prompt_digest_is_the_kernels_own_and_changes_with_the_prompt():
    for name in ("lint", "rot", "contradiction", "pattern", "lineage"):
        text = curate.prompt_text(name)
        assert text.strip()
        import hashlib
        assert curate.prompt_digest(name) == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_unknown_curator_is_refused(sstore):
    with pytest.raises(StoreError, match="curators.pattern"):
        curate.curate(sstore, "pattern")
    with pytest.raises(StoreError):
        curate.curate(sstore, "nonsense")


def test_plan_is_read_only_and_lists_the_selection_and_prompt(sstore, src):
    rid = sstore.capture(selected_input()).id
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=sstore.root, capture_output=True, text=True).stdout
    plan = curate.plan(sstore, "rot")
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=sstore.root, capture_output=True,
                          text=True).stdout == head
    assert not list((sstore.root / "proposals").glob("*-rot-*"))
    assert [s["id"] for s in plan["selection"]] == [rid]
    assert plan["selection"][0]["base_sha256"] == record_digest(sstore, rid)
    assert plan["prompt_sha256"] == curate.prompt_digest("rot")
    assert "read" in plan["prompt"].lower()


# ------------------------------------------------------------ rot


def test_23_a_changed_span_goes_first_in_the_next_pass(sstore, src, clock):
    calm = [sstore.capture(basic_input(id="calm-%d" % i, subject="x/calm-%d" % i, consequence="high",
                                       volatility="slow")).id for i in range(3)]
    changed = sstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    from tendmemory.recall import recall
    recall(sstore, "acme")   # the read-time check labels it and queues it
    plan = curate.plan(sstore, "rot")
    assert plan["selection"][0]["id"] == changed
    assert set(s["id"] for s in plan["selection"]) == set(calm) | {changed}


def test_rot_priority_follows_review_inputs_not_type(sstore):
    low = sstore.capture(basic_input(id="low-one", subject="x/low", consequence="low", type="episodic",
                                     event_stage="done")).id
    high = sstore.capture(basic_input(id="high-one", subject="x/high", consequence="high")).id
    plan = curate.plan(sstore, "rot")
    assert [s["id"] for s in plan["selection"]] == [high, low]


def test_rot_flags_a_selector_that_stopped_matching(sstore, src):
    rid = sstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": REGISTER.replace("Acme Hosting", "Acme Cloud")})
    data = load_run(sstore, curate.curate(sstore, "rot").run)
    assert data["items"][0]["target"] == rid
    assert data["items"][0]["cites"] == [{"id": rid, "sha256": record_digest(sstore, rid)}]


def test_rot_lists_unchanged_records_for_renewal_and_changes_nothing(sstore):
    rid = sstore.capture(selected_input()).id
    result = curate.curate(sstore, "rot")
    inputs = json.loads((sstore.root / "proposals" / result.run / "inputs.json").read_text(encoding="utf-8"))
    assert inputs["renewable"] == [rid]
    assert load_run(sstore, result.run)["items"] == []


def test_rot_takes_a_runtimes_proposals_through_the_gate(tmp_path, clock, src):
    store = store_on(tmp_path, clock, src, "minimal")
    rid = store.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    (src / "notes").mkdir()
    (src / "notes" / "copy.md").write_bytes((store.root / "records" / (rid + ".md")).read_bytes())
    proposals = [
        {"action": "supersede", "target": rid, "base_sha256": record_digest(store, rid),
         "reasoning": "The register shows Approved.", "confidence": "high", "review_tier": 0,
         "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW),
                       "authority": "system_of_record"}],
         "successor": {"claim": "The Acme Hosting migration was approved on 2026-11-30."}},
        {"action": "supersede", "target": rid, "base_sha256": record_digest(store, rid),
         "evidence": [{"ref": "notes/copy.md", "select": {"kind": "whole"}}],
         "successor": {"claim": "x"}},
    ]
    result = curate.curate(store, "rot", proposals=proposals, model="m")
    data = load_run(store, result.run)
    actions = [i["action"] for i in data["items"]]
    assert "supersede" in actions
    sup = [i for i in data["items"] if i["action"] == "supersede"][0]
    assert sup["evidence"][0]["authority"] == "agent_report" and sup["review_tier"] == 2
    assert len(data["rejected"]) == 1


def test_a_runtime_proposal_outside_the_selection_is_rejected(sstore):
    sstore.capture(selected_input())
    other = sstore.capture(basic_input(id="other-rec", subject="x/other")).id
    sstore.config_change("curation.records", "1")
    plan = curate.plan(sstore, "rot")
    chosen = {s["id"] for s in plan["selection"]}
    outside = other if other not in chosen else next(iter({"vendor-acme-hosting-approval-status"} - chosen))
    p = {"action": "down_weight", "target": outside, "base_sha256": record_digest(sstore, outside),
         "factor": 0.5, "reason": "Rarely used.", "evidence": []}
    data = load_run(sstore, curate.curate(sstore, "rot", proposals=[p]).run)
    assert data["rejected"] and "not selected" in " ".join(data["rejected"][0]["reasons"])


# ------------------------------------------------------------ budgets


def test_the_pass_stops_at_the_record_budget_and_records_what_it_did_not_reach(sstore):
    for i in range(5):
        sstore.capture(basic_input(id="rec-%d" % i, subject="x/rec-%d" % i))
    sstore.config_change("curation.records", "2")
    result = curate.curate(sstore, "rot")
    inputs = json.loads((sstore.root / "proposals" / result.run / "inputs.json").read_text(encoding="utf-8"))
    assert len(inputs["selected"]) == 2 and len(inputs["not_reached"]) == 3
    assert pass_receipts(sstore)[-1]["counts"]["not_reached"] == 3


def test_the_pass_stops_at_the_source_read_budget(sstore, src):
    for i in range(3):
        sstore.capture(selected_input(id="sel-%d" % i, subject="x/sel-%d" % i))
    sstore.config_change("curation.source_reads", "2")
    plan = curate.plan(sstore, "rot")
    assert len(plan["selection"]) == 2 and len(plan["not_reached"]) == 1
    assert plan["reads"] == 2


def test_the_token_budget_caps_what_the_pass_hands_a_model(sstore):
    for i in range(4):
        sstore.capture(basic_input(id="tok-%d" % i, subject="x/tok-%d" % i))
    plan = curate.plan(sstore, "rot", budget_tokens=1)
    assert plan["selection"] == [] and len(plan["not_reached"]) == 4


def test_the_proposal_cap_holds(tmp_path, clock, src):
    store = store_on(tmp_path, clock, src, "minimal")
    ids = [store.capture(basic_input(id="cap-%d" % i, subject="x/cap-%d" % i)).id for i in range(4)]
    store.config_change("curation.proposals", "2")
    ps = [{"action": "down_weight", "target": i, "base_sha256": record_digest(store, i), "factor": 0.5,
           "reason": "Rarely used.", "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}
          for i in ids]
    data = load_run(store, curate.curate(store, "rot", proposals=ps).run)
    assert len(data["items"]) == 2
    assert sum("pass cap" in " ".join(r["reasons"]) for r in data["rejected"]) == 2


# ------------------------------------------------------------ lint


def test_lint_curator_flags_two_active_records_on_one_subject(sstore):
    a = sstore.capture(basic_input(id="dup-a")).id
    rec = sstore.load(a)[1]
    hand_write(sstore, "records", dict(rec, id="dup-b"), commit=True)
    data = load_run(sstore, curate.curate(sstore, "lint").run)
    dup = [i for i in data["items"] if len(i.get("cites", [])) == 2]
    assert dup and {c["id"] for c in dup[0]["cites"]} == {"dup-a", "dup-b"}


def test_lint_curator_does_not_raise_an_open_flag_twice(sstore):
    a = sstore.capture(basic_input(id="dup-a")).id
    hand_write(sstore, "records", dict(sstore.load(a)[1], id="dup-b"), commit=True)
    first = load_run(sstore, curate.curate(sstore, "lint").run)["items"]
    second = load_run(sstore, curate.curate(sstore, "lint").run)["items"]
    assert first and second == []


# ------------------------------------------------------------ contradiction


def test_contradiction_needs_its_own_toggle(sstore):
    with pytest.raises(StoreError, match="curators.contradiction"):
        curate.curate(sstore, "contradiction")
    sstore.config_change("modules.extra-curators", "on")
    with pytest.raises(StoreError, match="curators.contradiction"):
        curate.curate(sstore, "contradiction")
    sstore.config_change("curators.contradiction", "on")
    curate.curate(sstore, "contradiction")


def test_contradiction_takes_flags_citing_two_records(sstore):
    sstore.config_change("curators.contradiction", "on")
    a = sstore.capture(basic_input(id="rule-a", subject="x/a",
                                   claim="Always squash commits before merging.")).id
    b = sstore.capture(basic_input(id="rule-b", subject="y/b",
                                   claim="Never squash commits; keep every commit.")).id
    flag = {"action": "flag", "target": a, "base_sha256": record_digest(sstore, a),
            "reasoning": "These two cannot both be followed.",
            "cites": [{"id": a, "sha256": record_digest(sstore, a)}, {"id": b, "sha256": record_digest(sstore, b)}]}
    change = {"action": "retract", "target": b, "base_sha256": record_digest(sstore, b), "kind": "never_true",
              "reason": "x", "evidence": []}
    data = load_run(sstore, curate.curate(sstore, "contradiction", proposals=[flag, change]).run)
    assert [i["action"] for i in data["items"]] == ["flag"]
    assert len(data["rejected"]) == 1


# ------------------------------------------------------------ measure


# ------------------------------------------------------------ evidence reads (issue 73)


@pytest.fixture
def counted(monkeypatch):
    """Every locator a pass really reads, in order."""
    from tendmemory.reader import SourceRoot

    calls, real = [], SourceRoot.read
    monkeypatch.setattr(SourceRoot, "read", lambda self, ref, subject=None: calls.append(ref) or real(self, ref, subject))
    return calls


def _flags(store, refs):
    pair = [store.capture(basic_input(id=rid, subject="x/" + rid, claim=claim)).id for rid, claim in (
        ("rule-a", "Always squash commits before merging."), ("rule-b", "Never squash commits; keep every commit."))]
    cites = [{"id": rid, "sha256": record_digest(store, rid)} for rid in pair]
    return [{"action": "flag", "target": pair[0], "base_sha256": cites[0]["sha256"], "cites": cites,
             "reasoning": "Differs, %s." % ref, "evidence": [{"ref": ref, "select": {"kind": "heading", "heading": "Note"}}]} for ref in refs]


def test_a_proposal_over_the_source_read_budget_is_refused_unread(sstore, src, counted):
    refs = ["notes/%d.md" % n for n in range(4)]
    write_files(src, {ref: "# Note\n\nText %s.\n" % ref for ref in refs})
    proposals = _flags(sstore, refs)
    sstore.config_change("curators.contradiction", "on")
    sstore.config_change("curation.source_reads", "2")
    # The same locator again costs nothing more.
    proposals.insert(1, dict(proposals[0], reasoning="Another reason."))
    counted.clear()
    result = curate.curate(sstore, "contradiction", proposals=proposals)
    assert [i["evidence"][0]["ref"] for i in result.items] == [refs[0], refs[0], refs[1]]
    assert counted == refs[:2]
    assert [r["index"] for r in result.rejected] == [4, 5]
    assert all("may read 2 sources (curation.source_reads)" in r["reasons"][0] for r in result.rejected)
    assert pass_receipts(sstore)[-1]["counts"]["reads"] == 2


@pytest.mark.parametrize("change", [{"select": None}, {"ref": ".git/config"}])
def test_evidence_the_gate_never_reads_is_not_reserved(sstore, src, counted, change):
    refs = ["notes/%d.md" % n for n in range(2)]
    write_files(src, {ref: "# Note\n\nText %s.\n" % ref for ref in refs})
    proposals = _flags(sstore, refs)
    span = dict(proposals[1]["evidence"][0], **change)
    proposals[1]["evidence"] = [{k: v for k, v in span.items() if v is not None}]
    sstore.config_change("curators.contradiction", "on")
    sstore.config_change("curation.source_reads", "1")
    counted.clear()
    result = curate.curate(sstore, "contradiction", proposals=proposals)
    assert not result.rejected and len(result.items) == 2 and counted == refs[:1]


def test_evidence_the_selection_already_read_costs_nothing_more(sstore, src, counted):
    rid = sstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED, "notes/other.md": "# Note\n\nText.\n"})
    sstore.config_change("curation.source_reads", "1")
    counted.clear()
    base = {"action": "flag", "target": rid, "base_sha256": record_digest(sstore, rid)}
    result = curate.curate(sstore, "rot", proposals=[
        dict(base, reasoning="The row changed.", evidence=[{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]),
        dict(base, reasoning="Another file.", evidence=[
            {"ref": "notes/other.md", "select": {"kind": "heading", "heading": "Note"}}])])
    assert counted == ["ops/approvals.md"]  # once, so the gate judged the text the selection read
    assert [(r["origin"], r["index"]) for r in result.rejected] == [("runtime", 2)]
    assert result.items and pass_receipts(sstore)[-1]["counts"]["reads"] == 1


def test_a_file_read_for_a_record_that_did_not_fit_is_counted(sstore, src, counted):
    sstore.capture(selected_input())
    counted.clear()
    kernel = sstore._shared_root = gate.PassReads(sstore)
    try:
        chosen = curate.select(sstore, "rot", 0)
    finally:
        sstore._shared_root = None
    assert not chosen["selected"] and chosen["reads"] == 0
    assert counted == ["ops/approvals.md"] and kernel.spent == 1
    assert not kernel.limited(1).fits({"notes/other.md"}) and not kernel.read("notes/other.md").ok
    assert kernel.read("ops/approvals.md").ok and counted == ["ops/approvals.md"]
    counted.clear()
    curate.curate(sstore, "rot", budget_tokens=0)
    assert counted == ["ops/approvals.md"] and pass_receipts(sstore)[-1]["counts"]["reads"] == 1


def test_a_successors_pointer_is_reserved_with_the_evidence():
    item = {"ref": "a.md", "select": {"kind": "whole"}}
    named = {"evidence": [item, {"ref": "c.md"}], "successor": {"pointer": {"ref": "b.md"}}}
    assert curate._evidence_refs(named) == {"a.md", "b.md"}
    assert curate._evidence_refs(dict(named, evidence=[item] * (gate.MAX_EVIDENCE + 1))) == {"b.md"}
    for odd in (None, [], {"successor": []}, {"successor": {"pointer": "b.md"}}, {"evidence": [{"ref": 1}, 2]}):
        assert curate._evidence_refs(odd) == set()


def test_two_spellings_of_one_file_are_one_read(sstore, monkeypatch, counted):
    monkeypatch.setattr(gate, "_canonical_ref", lambda store, ref: ref.casefold())
    monkeypatch.setattr(gate, "_same_file", lambda a, b: True)
    reads = gate.PassReads(sstore).limited(1)
    assert reads.fits({"Ops/Approvals.md", "ops/approvals.md"}) and not reads.fits({"ops/approvals.md", "b.md"})
    first = reads.read("ops/approvals.md")
    assert first.ok and reads.read("Ops/Approvals.md") is first and counted == ["ops/approvals.md"]
    assert not reads.read("b.md").ok and reads.spent == 1 and counted == ["ops/approvals.md"]


@pytest.mark.parametrize("first", ["ops/approvals.md", "Ops/Approvals.md"])
def test_a_respelled_name_that_is_no_file_keeps_its_own_read(sstore, monkeypatch, first):
    """As where case counts: only one of the two names opens."""
    from tendmemory.reader import Read, SourceRoot

    def missing(a, b):
        raise FileNotFoundError

    monkeypatch.setattr(gate, "_canonical_ref", lambda store, ref: "ops/approvals.md")
    monkeypatch.setattr(gate, "_same_file", missing)
    monkeypatch.setattr(SourceRoot, "read", lambda self, ref, subject=None: Read("text") if ref.islower() else Read(
        None, "not found"))
    reads = gate.PassReads(sstore)
    for ref in (first, "ops/approvals.md", "Ops/Approvals.md"):
        assert reads.read(ref).ok == ref.islower()
