"""An inbox is append-only. Exactly one person-reviewed capture becomes active."""
import json
from datetime import timedelta

import pytest

from conftest import ACME_ROW, REGISTER, basic_input, git, selected_input, store_on, write_files
from tendmemory import cli, inbox, mcp, person, sidecar, sidecar_capture
from tendmemory.export import export_store
from tendmemory.store import StoreError, SubjectHeld


@pytest.fixture
def several(tmp_path, clock, src):
    return store_on(tmp_path, clock, src, writers="several")


@pytest.fixture
def approve(monkeypatch):
    shown = []
    monkeypatch.setattr(person, "show", shown.append)
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", phrase)
    return shown


def phrase(prompt):
    return prompt.rsplit("Type ", 1)[1].split(" to confirm")[0]


def test_apply_audited_once_and_preserves_deadline(several, approve, clock):
    draft = several.capture(selected_input(body="Review this body."))
    name = draft.path.stem
    assert inbox.pending(several) == [name] and not several.get(draft.id).record
    plan = inbox.show(several, draft.path.name)
    assert "Pending" in plan["selected_spans"][0]
    assert draft.id not in json.dumps(export_store(several))
    clock.state["now"] += timedelta(days=1)
    receipt = inbox.apply(several, name, plan["review_sha256"], True)
    assert plan["review_sha256"] in approve[0] and "Review this body." in approve[0]
    assert draft.path.exists() and not inbox.pending(several)
    loaded, problems = several.counted_receipts()
    assert not problems
    data = dict(loaded)[receipt]
    assert data["approver"] == "owner" and data["by"] == several.runtime
    assert data["review_sha256"] == plan["review_sha256"]
    assert several.get(draft.id).record == plan["record"]
    assert draft.id in json.dumps(export_store(several))
    assert name not in json.dumps(export_store(several))
    assert not several.lint().errors
    assert not git(several.root, "status", "--porcelain")
    with pytest.raises(StoreError, match="already applied"):
        inbox.apply(several, name, plan["review_sha256"], True)


def test_mcp_draft_and_cli_person_gate(sstore, monkeypatch, approve, capsys):
    args = {"claim": "Acme Hosting is pending.", "subject": "hosting/approval",
            "ref": "ops/approvals.md", "select": ACME_ROW}
    response = mcp._call(sstore, "capture", args, allow_requests=True)
    assert not response["isError"]
    name = json.loads(response["content"][0]["text"])["draft"]
    # The test clock is independent of the system wall clock.
    monkeypatch.setattr(cli, "_store", lambda args: sstore)
    assert cli.main(["inbox", "list"]) == 0 and name in capsys.readouterr().out
    assert cli.main(["inbox", "show", name]) == 0
    review = capsys.readouterr().out
    assert "Acme Hosting" in review
    command = ["inbox", "apply", name, "--confirm", review.split()[-1]]
    assert cli.main(command) == cli.EXIT_PERSON
    assert not list(sstore.iter_eligible())
    assert cli.main(command + ["--confirm-as-person"]) == 0
    assert len(list(sstore.iter_eligible())) == 1


def test_confirm_digest_and_interactive_gate(several, approve, monkeypatch):
    draft = several.capture(selected_input())
    name = draft.path.stem
    plan = inbox.show(several, name)
    with pytest.raises(StoreError, match="digest"):
        inbox.apply(several, name, plan["draft_sha256"], True)
    monkeypatch.setattr(person, "is_interactive", lambda: False)
    with pytest.raises(person.PersonRequired):
        inbox.apply(several, name, plan["review_sha256"], True)
    assert not approve
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda _: "yes")
    with pytest.raises(person.PersonRequired):
        inbox.apply(several, name, plan["review_sha256"], True)
    assert not several.get(draft.id).record


@pytest.mark.parametrize("when", ["before", "during"])
def test_evidence_change_while_reviewed(several, approve, monkeypatch, src, when):
    draft = several.capture(selected_input())
    name = draft.path.stem
    plan = inbox.show(several, name)

    def change(prompt):
        write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
        return phrase(prompt)

    if when == "before":
        change("Type x to confirm")
    else:
        monkeypatch.setattr(person, "ask", change)
    with pytest.raises(StoreError, match="changed"):
        inbox.apply(several, name, plan["review_sha256"], True)
    assert not several.get(draft.id).record and draft.path.exists()


def test_reject_session_only_and_sensitive(several, monkeypatch):
    session = several.capture(basic_input())
    secret = several.capture(selected_input(sensitive=True, claim="Invisible test data."))
    monkeypatch.setattr(sidecar, "open_entry", lambda *a: pytest.fail("opened sensitive sidecar"))
    assert set(inbox.pending(several)) == {session.path.stem, secret.path.stem}
    with pytest.raises(StoreError, match="sensitive") as exc:
        inbox.show(several, secret.path.stem)
    assert "Invisible" not in str(exc.value)
    with pytest.raises(StoreError, match="local selector"):
        inbox.show(several, session.path.stem)


def test_newly_sensitive_at_integration(several, monkeypatch):
    draft = several.capture(selected_input())
    monkeypatch.setattr(sidecar_capture, "decide", lambda *args: (True, []))
    with pytest.raises(StoreError, match="sensitive"):
        inbox.show(several, draft.path.stem)


def test_conflicting_subject_and_replay(several, approve):
    first = several.capture(selected_input())
    second = several.capture(selected_input())
    p1 = inbox.show(several, first.path.stem)
    p2 = inbox.show(several, second.path.stem)
    inbox.apply(several, first.path.stem, p1["review_sha256"], True)
    with pytest.raises(SubjectHeld):
        inbox.apply(several, second.path.stem, p2["review_sha256"], True)
    assert inbox.pending(several) == [second.path.stem]


def test_expired_or_changed_configuration(several, approve, clock):
    name = several.capture(selected_input()).path.stem
    plan = inbox.show(several, name)
    several.config_change("modules.ui", False)
    with pytest.raises(StoreError, match="digest"):
        inbox.apply(several, name, plan["review_sha256"], True)
    clock.state["now"] += timedelta(days=400)
    with pytest.raises(StoreError, match="ineligible"):
        inbox.show(several, name)


def test_lock_and_modified_draft(several):
    draft = several.capture(selected_input())
    with several._lock(), pytest.raises(StoreError, match="locked"):
        inbox.show(several, draft.path.stem)
    with pytest.raises(StoreError, match="draft name"):
        inbox.show(several, "../inbox/" + draft.path.stem)
    draft.path.write_bytes(draft.path.read_bytes() + b" ")
    with pytest.raises(StoreError, match="committed"):
        inbox.show(several, draft.path.stem)
    several._commit([draft.path], "manual draft edit")
    with pytest.raises(StoreError, match="original capture"):
        inbox.show(several, draft.path.stem)


def test_rollback_failed_commit(several, approve, monkeypatch):
    draft = several.capture(selected_input())
    plan = inbox.show(several, draft.path.stem)
    before = several.counted_receipts()

    def fail(paths, *args, **kwargs):
        git(several.root, "add", "-A")
        raise StoreError("commit failed")

    monkeypatch.setattr(several, "_commit", fail)
    with pytest.raises(StoreError, match="commit failed"):
        inbox.apply(several, draft.path.stem, plan["review_sha256"], True)
    assert not git(several.root, "status", "--porcelain")
    assert draft.path.exists() and not several.get(draft.id).record
    assert several.counted_receipts() == before


def test_migration_and_unrelated_erase_preserve_audited_state(sstore, approve, monkeypatch):
    from tendmemory import migrate
    from test_migrate import _register

    _register(monkeypatch)
    secret = sstore.capture(basic_input(sensitive=True))
    draft = sstore.capture(selected_input(), proposal_only=True)
    plan = inbox.show(sstore, draft.path.stem)
    receipt = inbox.apply(sstore, draft.path.stem, plan["review_sha256"], True)
    sstore.erase(secret.id, confirm_as_person=True)
    batch = migrate.plan(sstore, "1.1")
    assert any(i["action"] == migrate.INBOX_ACTION for i in batch["items"])
    migrate.apply(sstore, batch["run"], batch["batch_sha256"], True)
    assert not inbox.pending(sstore)
    assert receipt in sstore.kernel_receipts()[0]
    assert sstore.get(draft.id).record["claim"] == plan["record"]["claim"]


def test_hand_edit_during_prompt_refuses(several, approve, monkeypatch):
    draft = several.capture(selected_input())
    plan = inbox.show(several, draft.path.stem)

    def change(prompt):
        with (several.root / "config.yaml").open("a", encoding="utf-8") as stream:
            stream.write("# change\n")
        return phrase(prompt)

    monkeypatch.setattr(person, "ask", change)
    with pytest.raises(StoreError, match="config"):
        inbox.apply(several, draft.path.stem, plan["review_sha256"], True)
    assert not several.get(draft.id).record


def test_private_subject_cannot_be_claimed_by_mcp(sstore, approve):
    secret = sstore.capture(selected_input(sensitive=True))
    draft = sstore.capture(selected_input(), proposal_only=True)
    with pytest.raises(SubjectHeld):
        inbox.show(sstore, draft.path.stem)
    assert not sstore.get(draft.id).record and sstore.get(secret.id).record


def test_registry_approval_does_not_upgrade_pending_agent_capture(sstore, approve):
    from test_source_registry import REGISTRY, pending_claim

    first = sstore.capture(pending_claim(), proposal_only=True)
    before = inbox.show(sstore, first.path.stem)
    (sstore.root / "sources.yaml").write_text(REGISTRY, encoding="utf-8", newline="\n")
    request = sstore.registry_approve()
    sstore.config_confirm(request["request_id"], confirm_as_person=True)
    with pytest.raises(StoreError, match="policy or authority"):
        inbox.apply(sstore, first.path.stem, before["review_sha256"], True)

    draft = sstore.capture(pending_claim(), proposal_only=True)
    plan = inbox.show(sstore, draft.path.stem)
    inbox.apply(sstore, draft.path.stem, plan["review_sha256"], True)
    assert sstore.get(draft.id).authority == "system_of_record"
    receipts, problems = sstore.counted_receipts()
    assert not problems
    assert any(r["kind"] == "witness" and r["id"] == draft.id for _, r in receipts)


def test_no_unquoted_personal_or_credential_preview(several, src):
    changed = REGISTER.replace("Pending", "test@example.com")
    write_files(src, {"ops/approvals.md": changed})
    draft = several.capture(selected_input())
    with pytest.raises(StoreError, match="cannot be shown safely") as exc:
        inbox.show(several, draft.path.stem)
    assert "example.com" not in str(exc.value)
