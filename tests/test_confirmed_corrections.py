"""An approved correction keeps its source's standing only when a person
confirmed its wording and the kernel reads the registered source again
(choice 107)."""
import json

import pytest

from conftest import ACME_ROW, REGISTER, git, selected_input, store_on, write_files
from test_apply import APPROVED, NEW_CLAIM, sup
from test_source_registry import REGISTRY, approve_registry, pending_claim
from tendmemory import curate, person, review
from tendmemory.proposals import file_digest, load_run
from tendmemory.recall import recall
from tendmemory.recordfile import render_record_file, split_record_file
from tendmemory.store import Store, StoreError
from tendmemory.verify import claim_digest

DENIAL = "I could not tell whether this is right: " + NEW_CLAIM


@pytest.fixture
def at_terminal(monkeypatch):
    """A person at the terminal who types whatever phrase is asked for."""
    class Terminal:
        phrase, prompts = None, []

    seen = Terminal()
    seen.prompts = []

    def ask(prompt):
        seen.prompts.append(prompt)
        return prompt.split("Type ", 1)[1].split(" to confirm", 1)[0]

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", ask)
    return seen


@pytest.fixture
def reg(sstore, at_terminal):
    return approve_registry(sstore, at_terminal)


def flagged(store, src, **over):
    rid = store.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    result = curate.curate(store, "rot", proposals=[sup(store, rid, **over)])
    [flag] = [i for i in result.items if i.get("downgraded_from")]
    return rid, result.run, flag["id"]


def decide(store, run, iid, how="original", confirm=True, statement="I read the register.", **kw):
    return review.decide(store, run, resolve={iid: how}, statements={iid: statement},
                         confirm_successors=[iid] if confirm else [], confirm_as_person=True, **kw)


def successor(store, rid):
    return store.load(store.load(rid)[1]["superseded_by"])[1]


def shown(store, rid):
    [entry] = [e for e in recall(store, "Acme Hosting approval").entries if e["id"] == rid]
    return entry["class"], entry["read_state"]


def receipts(store, kind):
    return [d for p in sorted((store.root / "receipts").glob("*.json"))
            for d in [json.loads(p.read_text(encoding="utf-8"))] if d["kind"] == kind]


def unlifted(store, rid):
    """The successor as it was before choice 107: no confirmation, no receipt."""
    new = successor(store, rid)
    assert new["authority"] == "agent_report" and "confirmation" not in new
    assert "last_verified" not in new["review"] and receipts(store, "attest") == []
    assert shown(store, new["id"])[0] == "agent_report"
    return new


def tree(store):
    return {p.relative_to(store.root).as_posix(): p.read_bytes() for d in ("records", "history", "receipts")
            for p in sorted((store.root / d).rglob("*")) if p.is_file()}


def test_a_confirmed_correction_is_served_with_its_sources_standing(reg, src, at_terminal, clock):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid)
    result = review.apply(reg, run, out["review_sha256"])
    assert result.applied == [iid] and result.refused == result.stale == []
    new = successor(reg, rid)
    assert new["claim"] == NEW_CLAIM and new["authority"] == "system_of_record"
    assert [(s["ref"], s["authority"]) for s in new["sources"]] == [("ops/approvals.md", "system_of_record")]
    assert new["confirmation"] == {"by": "owner", "at": "2026-12-07T12:00:00Z"}
    assert new["review"]["last_verified"] == {"at": "2026-12-07T12:00:00Z", "source_ref": "ops/approvals.md",
                                              "authority": "system_of_record", "basis": "live"}
    [receipt] = receipts(reg, "attest")
    assert receipt["id"] == new["id"] and receipt["claim_sha256"] == claim_digest(NEW_CLAIM)
    assert receipt["statements"] == [] and receipt["confirmation"] == new["confirmation"]
    assert shown(reg, new["id"]) == ("system_of_record", "verified")
    assert reg.counted_receipts()[1] == {} and reg.doctor().errors == []


def test_a_confirmation_applies_in_a_clone_that_converts_line_endings(reg, src, at_terminal, clock):
    git(reg.root, "add", "sources.yaml")
    git(reg.root, "commit", "-q", "-m", "keep the registry")
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid)
    clone = reg.root.parent / "clone"
    git(reg.root.parent, "clone", "-q", "--config", "core.autocrlf=true", str(reg.root), str(clone))
    copy = Store(clone, clock=clock)
    result = review.apply(copy, run, out["review_sha256"])
    assert result.applied == [iid] and result.refused == result.stale == []
    assert successor(copy, rid)["authority"] == "system_of_record"


def accepted(store, src):
    """A correction that passes the gate itself: its claim is one cell of the row."""
    rid = store.capture(pending_claim()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    result = curate.curate(store, "rot", proposals=[sup(store, rid, successor={"claim": "Approved"})])
    [item] = [i for i in result.items if i["action"] == "supersede"]
    return rid, result.run, item["id"]


@pytest.mark.parametrize("confirm", [True, False])
def test_a_claim_its_source_holds_verbatim_needs_no_confirmation(reg, src, at_terminal, confirm):
    rid, run, iid = accepted(reg, src)
    out = review.decide(reg, run, accept=[iid], statements={iid: "I read the register."},
                        confirm_successors=[iid] if confirm else [], confirm_as_person=True)
    assert review.apply(reg, run, out["review_sha256"]).applied == [iid]
    new = successor(reg, rid)
    assert new["authority"] == "system_of_record" and "confirmation" not in new
    assert receipts(reg, "attest") == [] and shown(reg, new["id"]) == ("system_of_record", "verified")


SIGNED = "| Vendor | Contract |\n|---|---|\n| Acme Hosting | Signed |\n"
TWO_REGISTERS = REGISTRY + (
    "- subject_prefix: vendor/*/approval-status\n"
    "  ref: ops/contracts.md\n"
    "  select: { kind: table_row, key_column: Vendor, key: \"{2}\" }\n"
    "  structured: [Contract]\n")


@pytest.fixture
def reg2(sstore, at_terminal):
    return approve_registry(sstore, at_terminal, TWO_REGISTERS)


def accepted_partly_backed(store, src):
    """A correction the gate passes on its first source, which holds the
    claim in a cell, while its second registered source does not."""
    rid = store.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED, "ops/contracts.md": SIGNED})
    second = {"ref": "ops/contracts.md", "select": dict(ACME_ROW), "quote": "| Acme Hosting | Signed |"}
    result = curate.curate(store, "rot", proposals=[
        sup(store, rid, successor={"claim": "Approved"}, evidence=[sup(store, rid)["evidence"][0], second])])
    [item] = [i for i in result.items if i["action"] == "supersede"]
    return rid, result.run, item["id"]


@pytest.mark.parametrize("confirm", [True, False])
def test_an_accepted_correction_that_needs_the_confirmation_follows_the_same_rule(reg2, src, at_terminal, confirm):
    rid, run, iid = accepted_partly_backed(reg2, src)
    out = review.decide(reg2, run, accept=[iid], statements={iid: "I read the register."},
                        confirm_successors=[iid] if confirm else [], confirm_as_person=True)
    assert review.apply(reg2, run, out["review_sha256"]).applied == [iid]
    if confirm:
        assert shown(reg2, successor(reg2, rid)["id"]) == ("system_of_record", "verified")
        assert len(receipts(reg2, "attest")) == 1
    else:
        new = successor(reg2, rid)
        assert new["authority"] == "agent_report" and "confirmation" not in new and receipts(reg2, "attest") == []


def amend(store, path, change, subject=None):
    """Rewrite a decision in the commit that added it, digest and all."""
    old, data = file_digest(path), json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    message = git(store.root, "log", "-1", "--format=%B").replace(old, file_digest(path))
    git(store.root, "add", "--", path.relative_to(store.root).as_posix())
    git(store.root, "commit", "-q", "--amend", "-m", message)
    return file_digest(path)


def test_an_accepted_decision_edited_later_confirms_nothing(reg2, src, at_terminal):
    # No other history check covers a plain accept.
    rid, run, iid = accepted_partly_backed(reg2, src)
    path = review.decide(reg2, run, accept=[iid], statements={iid: "I read it."}, confirm_as_person=True)["path"]
    data = json.loads(path.read_text(encoding="utf-8"))
    data["statements"][iid].update(confirms_successor=True, confirms_source="0" * 64)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(StoreError, match="cannot verify that `tendmem review` recorded"):
        review.apply(reg2, run, file_digest(path))
    assert reg2.load(rid)[1]["status"] == "active" and receipts(reg2, "attest") == []


def test_a_commit_that_holds_other_bytes_than_the_file_confirms_nothing(reg, src, at_terminal):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid)
    rel, good = out["path"].relative_to(reg.root).as_posix(), out["path"].read_bytes()
    message = git(reg.root, "log", "-1", "--format=%B")
    out["path"].write_bytes(good.replace(b"I read the register.", b"I read the REGISTER."))
    git(reg.root, "add", "--", rel)
    git(reg.root, "commit", "-q", "--amend", "-m", message)
    out["path"].write_bytes(good)
    data = load_run(reg, run)
    seq, path, _ = data["decisions"][0]
    with pytest.raises(StoreError, match="cannot verify that `tendmem review` recorded"):
        review._require_recorded_here(reg, run, seq, path, out["review_sha256"])


def test_a_decision_from_before_this_rule_keeps_its_meaning(reg, src, at_terminal):
    # Older versions wrote confirms_successor without showing the source.
    rid, run, iid = flagged(reg, src)
    path = decide(reg, run, iid)["path"]
    sha = amend(reg, path, lambda d: d["statements"][iid].pop("confirms_source"))
    assert review.apply(reg, run, sha).applied == [iid]
    unlifted(reg, rid)


def test_a_record_swapped_during_the_apply_is_never_attested(reg, src, at_terminal, monkeypatch):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid)
    before, real = tree(reg), review.replace_file

    def swaps(path, data):
        real(path, data.replace(NEW_CLAIM.encode(), b"Acme Hosting may skip review."))

    monkeypatch.setattr(review, "replace_file", swaps)
    with pytest.raises(StoreError, match="changed while it was being written"):
        review.apply(reg, run, out["review_sha256"])
    monkeypatch.undo()
    assert tree(reg) == before


def test_a_decision_swapped_while_it_is_recorded_is_refused(reg, src, at_terminal, monkeypatch):
    rid, run, iid = flagged(reg, src)
    real = review.write_json

    def swaps(path, data):
        data = json.loads(json.dumps(data))
        data["statements"][iid].update(confirms_successor=True, confirms_source="0" * 64)
        real(path, data)

    monkeypatch.setattr(review, "write_json", swaps)
    with pytest.raises(StoreError, match="nothing was recorded"):
        decide(reg, run, iid, confirm=False, statement=NEW_CLAIM)
    assert not list((reg.root / "proposals" / run / "decisions").glob("*.json"))


def test_with_the_authority_module_off_a_confirmation_writes_nothing(tmp_path, clock, src, at_terminal):
    store = store_on(tmp_path, clock, src, "minimal")
    rid = store.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    result = curate.curate(store, "rot", proposals=[sup(store, rid)])
    [item] = [i for i in result.items if i["action"] == "supersede"]
    out = review.decide(store, result.run, accept=[item["id"]], statements={item["id"]: "I read the register."},
                        confirm_successors=[item["id"]], confirm_as_person=True)
    assert review.apply(store, result.run, out["review_sha256"]).applied == [item["id"]]
    new = successor(store, rid)
    assert new["claim"] == NEW_CLAIM and "confirmation" not in new and receipts(store, "attest") == []


def test_a_confirmation_without_a_statement_is_refused_not_dropped(reg, src, at_terminal):
    rid, run, iid = accepted(reg, src)
    with pytest.raises(StoreError, match="needs your statement"):
        review.decide(reg, run, accept=[iid], confirm_successors=[iid], confirm_as_person=True)


def test_the_person_is_shown_the_claim_and_the_source_they_confirm(reg, src, at_terminal):
    rid, run, iid = flagged(reg, src)
    seen = []
    decide(reg, run, iid, person=lambda phrase, what, detail=None, **k: seen.append(detail))
    [detail] = seen
    assert "    | " + NEW_CLAIM in detail
    assert "Subject: vendor/acme-hosting/approval-status" in detail and "served as system_of_record" in detail
    assert ('Source: ops/approvals.md\nSelected by: {"key": "Acme Hosting", "key_column": "Vendor", '
            '"kind": "table_row"}\n    | | Acme Hosting | Approved | 2026-11-30 |\n'
            '    | Vendor: Acme Hosting\n    | Status: Approved\n    | ') in detail


SWAPPED = APPROVED.replace("| Vendor | Status |", "| Vendor | Was |", 1)


def test_a_column_renamed_after_the_review_refuses_the_correction(reg, src, at_terminal):
    # The row, and so its own digest, is unchanged; what it says is not.
    assert SWAPPED != APPROVED
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid)
    write_files(src, {"ops/approvals.md": SWAPPED})
    result = review.apply(reg, run, out["review_sha256"])
    assert result.applied == [] and "no longer reads as it was shown" in result.refused[0]["reasons"][0]
    assert reg.load(rid)[1]["status"] == "active" and receipts(reg, "attest") == []


def test_a_column_renamed_during_the_apply_rolls_it_back(reg, src, at_terminal, monkeypatch):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid)
    before, real, calls = tree(reg), review._still_shown, []

    def renamed(*args):
        calls.append(1)
        if len(calls) == 2:
            write_files(src, {"ops/approvals.md": SWAPPED})
        return real(*args)

    monkeypatch.setattr(review, "_still_shown", renamed)
    with pytest.raises(StoreError, match="a source changed while"):
        review.apply(reg, run, out["review_sha256"])
    assert len(calls) == 2 and tree(reg) == before


def test_a_memory_changed_between_the_gate_and_the_plan_is_refused(reg, src, at_terminal, monkeypatch):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid)
    path, real = reg.root / "records" / (rid + ".md"), review.gt.check
    good = path.read_bytes()

    def then_changes(*args, **kw):
        found = real(*args, **kw)
        path.write_bytes(good + b"\n")
        return found

    monkeypatch.setattr(review.gt, "check", then_changes)
    result = review.apply(reg, run, out["review_sha256"])
    assert result.applied == [] and "the memory changed while" in result.refused[0]["reasons"][0]
    assert receipts(reg, "attest") == [] and reg.load(rid)[1]["status"] == "active"


def test_a_memory_swapped_during_the_review_gains_nothing(reg2, src, at_terminal):
    # A plain accept reads the target only to show it.
    rid, run, iid = accepted_partly_backed(reg2, src)
    path = reg2.root / "records" / (rid + ".md")
    good, seen = path.read_bytes(), []
    path.write_bytes(good + b"\n")
    out = review.decide(reg2, run, accept=[iid], statements={iid: "I read it."}, confirm_successors=[iid],
                        person=lambda phrase, what, detail=None, **k: seen.append(detail))
    path.write_bytes(good)
    assert "(the memory changed or cannot be shown)" in seen[0] and "system_of_record" not in seen[0]
    assert "confirms_source" not in json.loads(out["path"].read_text(encoding="utf-8"))["statements"][iid]


@pytest.mark.parametrize("change", ["other", "statement"])
def test_an_apply_commit_attests_only_a_record_it_added(reg, src, at_terminal, change):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid)
    review.apply(reg, run, out["review_sha256"])
    [path] = [p for p in (reg.root / "receipts").glob("*.json")
              if json.loads(p.read_text(encoding="utf-8"))["kind"] == "attest"]
    data = json.loads(path.read_text(encoding="utf-8"))
    if change == "other":
        data["id"] = rid
    else:
        data["statements"] = [{"ref": "session:x", "sha256": "0" * 64}]
    path.write_text(json.dumps(data) + "\n", encoding="utf-8", newline="\n")
    git(reg.root, "add", "--", path.relative_to(reg.root).as_posix())
    git(reg.root, "commit", "-q", "--amend", "--no-edit")
    assert "did not add its record" in reg.counted_receipts()[1][path.name]


@pytest.mark.parametrize("state", ["gone", "changed"])
def test_a_source_that_could_not_be_shown_at_review_gains_nothing(reg, src, at_terminal, state):
    # It is back, exactly as the gate read it, before the apply.
    rid, run, iid = flagged(reg, src)
    register, seen = src / "ops" / "approvals.md", []
    if state == "gone":
        register.unlink()
    else:
        register.write_text(REGISTER, encoding="utf-8", newline="\n")
    out = decide(reg, run, iid, person=lambda phrase, what, detail=None, **k: seen.append(detail))
    assert "cannot be shown now" in seen[0] and "system_of_record" not in seen[0]
    write_files(src, {"ops/approvals.md": APPROVED})
    assert review.apply(reg, run, out["review_sha256"]).applied == [iid]
    unlifted(reg, rid)


def test_a_source_that_comes_back_while_the_person_reads_is_asked_again(reg, src, at_terminal, monkeypatch):
    # The terminal asks between two attempts: what the second would record
    # must be what the person read.
    rid, run, iid = flagged(reg, src)
    (src / "ops" / "approvals.md").unlink()
    real = person.ask

    def reads(prompt):
        write_files(src, {"ops/approvals.md": APPROVED})
        return real(prompt)

    monkeypatch.setattr(person, "ask", reads)
    with pytest.raises(person.PersonRequired, match="changed while you were asked"):
        decide(reg, run, iid)
    assert load_run(reg, run)["decisions"] == []


def test_the_values_shown_come_from_the_read_that_was_checked(reg, src, at_terminal, monkeypatch):
    from tendmemory import review_html

    rid, run, iid = flagged(reg, src)
    [flag] = [i for i in load_run(reg, run)["items"] if i["id"] == iid]
    real = review_html.selectors.select

    def then_changes(*args, **kw):
        found = real(*args, **kw)
        write_files(src, {"ops/approvals.md": REGISTER})
        return found

    monkeypatch.setattr(review_html.selectors, "select", then_changes)
    shown_now = review._source_now(reg, flag["original"]["evidence"][0])
    assert "Status: Approved" in shown_now and "Status: Pending" not in shown_now


def test_the_saved_proposal_says_how_to_keep_the_source(reg, src, at_terminal):
    rid, run, iid = flagged(reg, src)
    assert "--confirm-successor " + iid in review.show(reg, run)


@pytest.mark.parametrize("statement", [NEW_CLAIM, DENIAL])
def test_words_that_only_hold_the_claim_confirm_nothing(reg, src, at_terminal, statement):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid, confirm=False, statement=statement)
    assert review.apply(reg, run, out["review_sha256"]).applied == [iid]
    unlifted(reg, rid)


def test_an_unregistered_source_gains_nothing(sstore, src, at_terminal):
    rid, run, iid = flagged(sstore, src)
    out = decide(sstore, run, iid)
    assert review.apply(sstore, run, out["review_sha256"]).applied == [iid]
    unlifted(sstore, rid)


def test_one_unregistered_source_among_several_gains_nothing(reg, src, at_terminal):
    write_files(src, {"notes.md": "# Log\n\nAcme was approved.\n"})
    rid, run, iid = flagged(reg, src, evidence=[
        {"ref": "ops/approvals.md", "select": dict(ACME_ROW), "quote": "| Acme Hosting | Approved | 2026-11-30 |"},
        {"ref": "notes.md", "select": {"kind": "heading", "heading": "Log"}, "quote": "Acme was approved."}])
    seen = []
    out = decide(reg, run, iid, person=lambda phrase, what, detail=None, **k: seen.append(detail))
    # Shown and quoted, so only its missing registration holds it back.
    assert "cannot be shown" not in seen[0]
    assert review.apply(reg, run, out["review_sha256"]).applied == [iid]
    unlifted(reg, rid)


def test_a_source_without_a_saved_quote_is_not_promised_anything(reg, src, at_terminal):
    row = {"ref": "ops/approvals.md", "select": dict(ACME_ROW)}
    rid, run, iid = flagged(reg, src, evidence=[dict(row, quote="| Acme Hosting | Approved | 2026-11-30 |"), row])
    seen = []
    out = decide(reg, run, iid, person=lambda phrase, what, detail=None, **k: seen.append(detail))
    assert "(no saved quote)" in seen[0] and "system_of_record" not in seen[0]
    assert "confirms_source" not in json.loads(out["path"].read_text(encoding="utf-8"))["statements"][iid]
    assert review.apply(reg, run, out["review_sha256"]).applied == [iid]
    unlifted(reg, rid)


def test_another_vendors_row_gains_nothing(reg, src, at_terminal):
    rid, run, iid = flagged(reg, src, evidence=[
        {"ref": "ops/approvals.md", "select": dict(ACME_ROW, key="Nimbrel Analytics"),
         "quote": "| Nimbrel Analytics | Approved | 2026-08-14 |"}])
    out = decide(reg, run, iid)
    assert review.apply(reg, run, out["review_sha256"]).applied == [iid]
    unlifted(reg, rid)


def test_a_claim_in_the_persons_own_words_still_rests_on_their_statement(reg, src, at_terminal):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid, how="supersede", successors={iid: "Acme Hosting is approved for everything."})
    assert review.apply(reg, run, out["review_sha256"]).applied == [iid]
    assert unlifted(reg, rid)["sources"][0]["ref"].startswith("review:")


def test_a_source_that_changed_after_the_review_is_stale(reg, src, at_terminal):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid)
    write_files(src, {"ops/approvals.md": APPROVED.replace("Approved | 2026-11-30", "Declined | 2026-12-01")})
    result = review.apply(reg, run, out["review_sha256"])
    assert result.applied == [] and [s["id"] for s in result.stale] == [iid]
    assert reg.load(rid)[1]["status"] == "active" and receipts(reg, "attest") == []


def test_a_source_that_changes_during_the_apply_rolls_everything_back(reg, src, at_terminal, monkeypatch):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid)
    before, real = tree(reg), review.plan_writes

    def changes(*args, **kw):
        writes = real(*args, **kw)
        write_files(src, {"ops/approvals.md": REGISTER})
        return writes

    monkeypatch.setattr(review, "plan_writes", changes)
    with pytest.raises(StoreError, match="changed while the correction was being applied"):
        review.apply(reg, run, out["review_sha256"])
    assert tree(reg) == before


def test_a_registry_changed_after_the_review_lifts_nothing(reg, src, at_terminal):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid)
    path = reg.root / "sources.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "# edited, not approved\n", encoding="utf-8", newline="\n")
    assert review.apply(reg, run, out["review_sha256"]).applied == [iid]
    unlifted(reg, rid)


def test_a_decision_edited_to_confirm_is_refused(reg, src, at_terminal):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid, confirm=False, statement=NEW_CLAIM)
    path = out["path"]
    data = json.loads(path.read_text(encoding="utf-8"))
    data["statements"][iid].update(confirms_successor=True, confirms_source="0" * 64)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(StoreError, match="cannot verify the proposal and decision history"):
        review.apply(reg, run, file_digest(path))
    assert reg.load(rid)[1]["status"] == "active" and receipts(reg, "attest") == []


@pytest.mark.parametrize("subject", ["notes", "tendmem review: run {run} decision 1"])
def test_a_committed_edit_that_adds_the_confirmation_is_refused(reg, src, at_terminal, subject):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid, confirm=False, statement=NEW_CLAIM)
    path = out["path"]
    data = json.loads(path.read_text(encoding="utf-8"))
    data["statements"][iid].update(confirms_successor=True, confirms_source="0" * 64)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    rel = path.relative_to(reg.root).as_posix()
    git(reg.root, "add", "--", rel)
    git(reg.root, "commit", "-q", "-m", subject.format(run=run) + "\n\nreview-sha256: " + file_digest(path), "--", rel)
    with pytest.raises(StoreError, match="cannot verify that `tendmem review` recorded"):
        review.apply(reg, run, file_digest(path))
    assert reg.load(rid)[1]["status"] == "active" and receipts(reg, "attest") == []


@pytest.mark.parametrize("change", ["subject", "digest", "scope"])
def test_a_decision_from_a_commit_the_review_did_not_make_confirms_nothing(reg, src, at_terminal, change):
    rid, run, iid = flagged(reg, src)
    out = decide(reg, run, iid)
    message = git(reg.root, "log", "-1", "--format=%B")
    if change == "subject":
        message = message.replace("tendmem review:", "notes:")
    if change == "digest":
        message = message.replace(out["review_sha256"], "0" * 64)
    if change == "scope":
        (reg.root / "extra.txt").write_text("x\n", encoding="utf-8")
        git(reg.root, "add", "--", "extra.txt")
    git(reg.root, "commit", "-q", "--amend", "-m", message)
    with pytest.raises(StoreError, match="cannot verify that `tendmem review` recorded"):
        review.apply(reg, run, out["review_sha256"])
    assert reg.load(rid)[1]["status"] == "active" and receipts(reg, "attest") == []


def test_an_edited_claim_loses_the_confirmation(reg, src, at_terminal):
    rid, run, iid = flagged(reg, src)
    review.apply(reg, run, decide(reg, run, iid)["review_sha256"])
    new = successor(reg, rid)
    assert shown(reg, new["id"]) == ("system_of_record", "verified")
    path = reg.root / "records" / (new["id"] + ".md")
    record, body = split_record_file(path.read_text(encoding="utf-8"))
    path.write_text(render_record_file(dict(record, claim="Acme Hosting may skip review."), body),
                    encoding="utf-8", newline="\n")
    got = reg.get(new["id"])
    assert got.record is None or got.authority != "system_of_record"


def test_a_later_change_to_the_source_is_labelled(reg, src, at_terminal):
    rid, run, iid = flagged(reg, src)
    review.apply(reg, run, decide(reg, run, iid)["review_sha256"])
    write_files(src, {"ops/approvals.md": APPROVED.replace("Approved | 2026-11-30", "Declined | 2026-12-01")})
    new = successor(reg, rid)
    [entry] = [e for e in recall(reg, "Acme Hosting approval").entries if e["id"] == new["id"]]
    assert (entry["class"], entry["read_state"]) == ("agent_report", "source changed")


def test_a_pass_reads_a_registered_source_once(reg, src, monkeypatch):
    from tendmemory import authority
    from tendmemory.reader import SourceRoot

    rid = reg.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    calls, real = [], SourceRoot.read
    monkeypatch.setattr(SourceRoot, "read", lambda self, ref, subject=None: calls.append(ref) or real(self, ref, subject))
    checked, verify = [], authority._verify
    monkeypatch.setattr(authority, "_verify", lambda *a: checked.append((a[3], verify(*a))) or checked[-1][1])
    curate.curate(reg, "rot", proposals=[sup(reg, rid)])
    # The selection, the evidence and the check of its registration share it.
    assert calls == ["ops/approvals.md"]
    assert [v.registry_match for source, v in checked if source.get("quote")] == [True, True]
    assert reg._shared_root is None
