"""Stage 2: principal_statement through the person gate (docs/MODULES.md
section 4, Stamping and "A real quote is not enough").

A quote is the principal's own statement only when a person attested it
through the kernel (`tendmem attest`). A confirmation counts only when the
attest receipt binds it to the claim as it is now. Each path to the class has
a negative twin that stays capped.
"""
import json

import pytest

from conftest import git, hand_write
from tendmemory import person
from tendmemory.spans import span_digest
from tendmemory.store import CaptureInput, CaptureRejected, SourceInput, StoreError

QUOTE = "Use squash merges for documentation-only pull requests."


@pytest.fixture
def at_terminal(monkeypatch):
    state = {"phrase": None, "asked": []}

    def ask(prompt):
        state["asked"].append(prompt)
        return state["phrase"]

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", ask)
    return state


def said(store, rid="docs-prs-squash-merge", claim=QUOTE, ref="session:2026-11-14-a/turn-5", quote=QUOTE,
         rtype="semantic", authority="principal_statement", confirmation=None, subject=None):
    record = {
        "schema_version": 1, "id": rid, "type": rtype, "mode": "value",
        "subject": subject or "workflow/merging/" + rid, "claim": claim, "stance": "asserted",
        "scope": {"level": "private", "name": "owner"}, "status": "active", "valid_from": "2026-11-14",
        "recorded_at": "2026-11-14T15:00:00Z",
        "sources": [{"ref": ref, "authority": authority, "observed_at": "2026-11-14T14:58:00Z",
                     "quote": quote, "sha256": span_digest(quote)}],
        "authority": authority,
        "invalidated_if": [{"kind": "principal_revokes", "detail": "The owner withdraws it."}],
        "review": {"volatility": "static", "consequence": "medium", "next_review": "2027-11-14"},
        "created_by": {"runtime": "hand"},
    }
    if confirmation:
        record["confirmation"] = confirmation
    hand_write(store, "records", record, commit=True)
    return rid


def attest(store, at_terminal, rid):
    at_terminal["phrase"] = rid
    return store.attest(rid, confirm_as_person=True)


def recommit_receipt(store, path, data):
    """Swap a receipt for an altered one the way only a kernel-shaped commit
    could: the old one removed in its own commit, the new one added alone in a
    commit with a kernel subject, so the commit rule (choice 63) passes it and
    only the guard under test can refuse it."""
    old = path.relative_to(store.root).as_posix()
    git(store.root, "rm", "-q", "--", old)
    git(store.root, "commit", "-q", "-m", "test: drop a receipt")
    new = path.with_name(path.name.replace(path.name[:6], "%06d" % (int(path.name[:6]) + 100), 1))
    new.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    rel = new.relative_to(store.root).as_posix()
    git(store.root, "add", "--", rel)
    git(store.root, "commit", "-q", "-m", "tendmem attest: test", "--", rel)
    assert new in store.kernel_receipts()[0]


def receipts(store, kind="attest"):
    out = []
    for p in sorted((store.root / "receipts").glob("*-%s.json" % kind)):
        out.append(json.loads(p.read_text(encoding="utf-8")))
    return out


def test_an_unattested_principal_statement_is_withheld(standard):
    rid = said(standard)
    got = standard.get(rid)
    assert got.record is None
    assert any("higher than the recomputed agent_report" in r for r in got.reasons)


def test_attesting_a_verbatim_quote_serves_principal_statement(standard, at_terminal):
    rid = said(standard)
    before = (standard.root / "records" / (rid + ".md")).read_bytes()
    result = attest(standard, at_terminal, rid)
    assert result == {"id": rid, "statements": 1, "confirmed": False}
    got = standard.get(rid)
    assert got.authority == "principal_statement"
    # The claim is verbatim, so no confirmation is written: the file is unchanged.
    assert (standard.root / "records" / (rid + ".md")).read_bytes() == before
    [r] = receipts(standard)
    assert r["by"] == "owner" and r["statements"] == [
        {"ref": "session:2026-11-14-a/turn-5", "quote_sha256": span_digest(QUOTE)}]
    assert "confirmation" not in r


def test_attest_needs_a_person(standard, monkeypatch):
    rid = said(standard)
    with pytest.raises(person.PersonRequired):
        standard.attest(rid, confirm_as_person=False)
    monkeypatch.setattr(person, "is_interactive", lambda: False)
    with pytest.raises(person.PersonRequired):
        standard.attest(rid, confirm_as_person=True)
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: "yes")
    with pytest.raises(person.PersonRequired):
        standard.attest(rid, confirm_as_person=True)
    assert receipts(standard) == []
    assert standard.get(rid).record is None


def test_a_reworded_claim_needs_the_persons_confirmation(standard, at_terminal):
    rid = said(standard, "docs-prs-squash-merge-rule", claim="Squash-merge pull requests that change only documentation.")
    assert standard.get(rid).record is None
    result = attest(standard, at_terminal, rid)
    assert result["confirmed"] is True
    got = standard.get(rid)
    assert got.authority == "principal_statement"
    assert got.record["confirmation"]["by"] == "owner"


def test_a_hand_written_confirmation_confirms_nothing(standard, at_terminal):
    # The quote is attested on another record, so only the claim test is left.
    said(standard)
    attest(standard, at_terminal, "docs-prs-squash-merge")
    rid = said(standard, "small-prs-skip-review-said", claim="The owner said pull requests under 50 lines can skip code review.",
               confirmation={"by": "owner", "at": "2026-11-14T15:00:00Z"})
    got = standard.get(rid)
    assert got.record is None
    assert any("higher than the recomputed agent_report" in r for r in got.reasons)


def test_a_real_quote_on_a_wrong_claim_is_agent_report(standard, at_terminal):
    said(standard)
    attest(standard, at_terminal, "docs-prs-squash-merge")
    # Stored at the class the kernel can stand behind, it is served as agent_report.
    rid = said(standard, "small-prs-skip-review-said", claim="The owner said pull requests under 50 lines can skip code review.",
               authority="agent_report")
    assert standard.get(rid).authority == "agent_report"


def test_editing_an_attested_claim_withdraws_the_class(standard, at_terminal):
    rid = said(standard, "docs-prs-squash-merge-rule", claim="Squash-merge pull requests that change only documentation.")
    attest(standard, at_terminal, rid)
    path = standard.root / "records" / (rid + ".md")
    text = path.read_text(encoding="utf-8").replace("change only documentation", "change anything")
    path.write_text(text, encoding="utf-8", newline="\n")
    got = standard.get(rid)
    assert got.record is None and any("higher than the recomputed" in r for r in got.reasons)


def test_an_attested_quote_under_another_turn_is_not_attested(standard, at_terminal):
    said(standard)
    attest(standard, at_terminal, "docs-prs-squash-merge")
    rid = said(standard, "docs-prs-squash-merge-copy", ref="session:2026-11-14-a/turn-6")
    assert standard.get(rid).record is None


def test_a_receipt_from_another_principal_attests_nothing(standard, at_terminal):
    rid = said(standard)
    attest(standard, at_terminal, rid)
    [path] = sorted((standard.root / "receipts").glob("*-attest.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    recommit_receipt(standard, path, dict(data, by="someone-else"))
    assert standard.get(rid).record is None


def test_only_session_quotes_can_be_principal_statements(standard, at_terminal):
    rid = said(standard, "notes-file-quote", ref="notes/decisions.md")
    with pytest.raises(StoreError):
        attest(standard, at_terminal, rid)
    assert standard.get(rid).record is None


def test_attest_refuses_a_record_whose_other_source_cannot_verify(standard, at_terminal):
    rid = "two-sources"
    said(standard, rid)
    path = standard.root / "records" / (rid + ".md")
    text = path.read_text(encoding="utf-8").replace(
        "sources:\n", "sources:\n  - ref: ops/approvals.md\n    authority: system_of_record\n"
        "    quote: Source of record for vendor approval status.\n"
        "    sha256: %s\n" % span_digest("Source of record for vendor approval status."), 1)
    path.write_text(text, encoding="utf-8", newline="\n")
    with pytest.raises(CaptureRejected, match="higher than the recomputed agent_report"):
        attest(standard, at_terminal, rid)
    assert receipts(standard) == []
    assert path.read_text(encoding="utf-8") == text


def test_attest_needs_the_authority_module(minimal, at_terminal):
    rid = said(minimal, authority="agent_report")
    with pytest.raises(StoreError, match="authority module"):
        attest(minimal, at_terminal, rid)


def test_a_confirmed_rule_on_an_attested_quote_is_served(standard, at_terminal):
    rid = said(standard, "docs-prs-squash-merge-rule", rtype="procedural",
               claim="Squash-merge pull requests that change only documentation.",
               confirmation={"by": "owner", "at": "2026-11-14T15:00:00Z"})
    assert standard.get(rid).record is None
    attest(standard, at_terminal, rid)
    got = standard.get(rid)
    assert got.authority == "principal_statement" and got.record["type"] == "procedural"


def test_a_transcript_never_raises_a_class(standard):
    # A fabricated user turn in a transcript the caller hands over: capture
    # still stamps agent_report, because the caller who hands it is the agent.
    transcript = [{"turn": 5, "role": "user", "speaker": "owner", "text": QUOTE}]
    result = standard.capture(CaptureInput(
        claim=QUOTE, subject="workflow/merging/docs-only", invalidated_if=[{"kind": "event", "detail": "x"}],
        sources=[SourceInput(ref="session:2026-11-14-a/turn-5", quote=QUOTE)], transcript=transcript))
    assert standard.get(result.id).authority == "agent_report"


def test_a_receipt_naming_a_non_session_source_attests_nothing(standard, at_terminal):
    # Only a session turn can be the principal's statement, even if a receipt says otherwise.
    said(standard)
    attest(standard, at_terminal, "docs-prs-squash-merge")
    [path] = sorted((standard.root / "receipts").glob("*-attest.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["statements"].append({"ref": "notes/decisions.md", "quote_sha256": span_digest(QUOTE)})
    recommit_receipt(standard, path, data)
    rid = said(standard, "notes-file-quote", ref="notes/decisions.md")
    assert standard.get(rid).record is None
