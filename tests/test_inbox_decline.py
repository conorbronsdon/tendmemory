"""A decline is a person-reviewed, receipt-only decision on one draft."""
import json

import pytest

from conftest import basic_input, git, selected_input, store_on
from tendmemory import cli, inbox, person, sidecar
from tendmemory.export import export_store
from tendmemory.store import StoreError


@pytest.fixture
def several(tmp_path, clock, src):
    return store_on(tmp_path, clock, src, writers="several")


@pytest.fixture
def terminal(monkeypatch):
    shown = []
    monkeypatch.setattr(person, "show", shown.append)
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", phrase)
    return shown


def phrase(prompt):
    return prompt.rsplit("Type ", 1)[1].split(" to confirm")[0]


def test_decline_closes_only_that_draft_with_a_counted_receipt(several, terminal):
    draft = several.capture(selected_input(body="Private discussion"))
    other = several.capture(selected_input())
    name = draft.path.stem
    original = draft.path.read_bytes()
    plan = inbox.show(several, name)
    preview = inbox.status(several, draft.path.name)
    confirm = preview["decline_sha256"]
    assert preview == {"draft": name, "state": "pending", "decline_sha256": confirm}
    assert confirm not in (plan["draft_sha256"], plan["review_sha256"])
    assert inbox.history(several) == []
    for wrong in (plan["draft_sha256"], plan["review_sha256"], inbox.status(several, other.path.stem)["decline_sha256"]):
        with pytest.raises(StoreError, match="decline digest"):
            inbox.decline(several, name, wrong, True)
    assert not terminal

    receipt = inbox.decline(several, name, confirm, True)
    assert confirm in terminal[0] and name in terminal[0]
    assert draft.path.read_bytes() == original
    assert inbox.pending(several) == [other.path.stem]
    assert not several.get(draft.id).record
    assert name not in json.dumps(export_store(several))
    assert not git(several.root, "status", "--porcelain")
    assert git(several.root, "diff", "--name-only", "HEAD~1", "HEAD").strip() == "receipts/" + receipt.name
    loaded, problems = several.counted_receipts()
    assert not problems
    audit = dict(loaded)[receipt]
    assert audit == {"kind": "decline", "draft": name, "review_sha256": confirm, "by": several.runtime,
                     "approver": "owner", "at": "2026-12-07T12:00:00Z", "seq": audit["seq"]}
    row = inbox.status(several, name)
    assert row == {"draft": name, "state": "declined", "at": audit["at"],
                   "receipt": receipt.name, "review_sha256": confirm}
    assert inbox.history(several) == [row]
    assert not several.lint().errors
    for action in (lambda: inbox.decline(several, name, confirm, True),
                   lambda: inbox.apply(several, name, plan["review_sha256"], True),
                   lambda: inbox.show(several, name)):
        with pytest.raises(StoreError, match="already declined"):
            action()
    assert len(terminal) == 1
    assert inbox.show(several, other.path.stem)["record"]["id"] == other.id


def test_mixed_history_keeps_original_apply_and_blocks_reversal(several, terminal):
    first = several.capture(selected_input()).path.stem
    second = several.capture(selected_input()).path.stem
    old = inbox.status(several, first)["decline_sha256"]
    plan = inbox.show(several, first)
    receipt = inbox.apply(several, first, plan["review_sha256"], True)
    assert inbox.status(several, first)["receipt"] == receipt.name
    with pytest.raises(StoreError, match="already applied"):
        inbox.decline(several, first, old, True)
    # The second draft now conflicts with the active subject.
    inbox.decline(several, second, inbox.status(several, second)["decline_sha256"], True)
    assert not inbox.pending(several)
    assert [(r["draft"], r["state"]) for r in inbox.history(several)] == [(first, "applied"), (second, "declined")]


@pytest.mark.parametrize("source", ["sensitive", "session", "invalid", "missing"])
def test_unavailable_drafts_close_without_any_content_disclosure(several, source, monkeypatch, terminal, capsys, src):
    private = "Do not disclose these words."
    if source == "session":
        draft = several.capture(basic_input(claim=private))
    else:
        draft = several.capture(selected_input(claim=private, sensitive=source == "sensitive"))
    if source == "invalid":
        draft.path.write_bytes(b"\xff malformed " + private.encode())
        several._commit([draft.path], "manually edited draft")
    if source == "missing":
        (src / "ops/approvals.md").unlink()
    name = draft.path.stem
    with pytest.raises(StoreError):
        inbox.show(several, name)

    monkeypatch.setattr(sidecar, "open_entry", lambda *a: pytest.fail("opened sidecar"))
    monkeypatch.setattr(several, "source_root", lambda *a, **kw: pytest.fail("opened sources"))
    monkeypatch.setattr(cli, "_store", lambda args: several)
    assert cli.main(["inbox", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == [name]
    assert cli.main(["inbox", "status", name]) == 0
    preview = capsys.readouterr().out
    assert "Decline SHA256" in preview
    confirm = preview.split()[-1]
    assert cli.main(["inbox", "decline", name, "--confirm", confirm, "--confirm-as-person"]) == 0
    assert cli.main(["inbox", "status", name]) == 0
    assert cli.main(["inbox", "history"]) == 0
    output = capsys.readouterr().out
    assert name in output and "declined" in output
    assert cli.main(["inbox", "status", name, "--json"]) == 0
    row = json.loads(capsys.readouterr().out)
    assert cli.main(["inbox", "history", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == [row]
    receipt = several.root / "receipts" / row["receipt"]
    all_text = preview + output + terminal[0] + json.dumps(row) + receipt.read_text(encoding="utf-8")
    all_text += git(several.root, "log", "-1", "--format=%B")
    for value in (private, draft.id, "Acme Hosting", "ops/approvals.md", "session:"):
        assert value not in all_text
    assert draft.path.exists() and not inbox.pending(several)


def test_requires_exact_typed_phrase_and_flag(several, monkeypatch, terminal):
    name = several.capture(selected_input()).path.stem
    confirm = inbox.status(several, name)["decline_sha256"]
    with pytest.raises(person.PersonRequired):
        inbox.decline(several, name, confirm)
    monkeypatch.setattr(person, "is_interactive", lambda: False)
    with pytest.raises(person.PersonRequired):
        inbox.decline(several, name, confirm, True)
    assert not terminal
    monkeypatch.setattr(person, "is_interactive", lambda: True)

    def decline_prompt(prompt):
        assert phrase(prompt) == "decline " + name
        return "apply " + name

    monkeypatch.setattr(person, "ask", decline_prompt)
    with pytest.raises(person.PersonRequired):
        inbox.decline(several, name, confirm, True)
    assert inbox.pending(several) == [name] and not inbox.history(several)


@pytest.mark.parametrize("change", ["config", "draft", "staged", "committed"])
def test_recheck_after_prompt(several, monkeypatch, terminal, change):
    draft = several.capture(selected_input())
    name = draft.path.stem
    confirm = inbox.status(several, name)["decline_sha256"]

    def change_while_reading(prompt):
        if change == "config":
            path = several.root / "config.yaml"
            path.write_bytes(path.read_bytes() + b"# changed\n")
        else:
            old = draft.path.read_bytes()
            draft.path.write_bytes(b"edited")
            if change == "staged":
                git(several.root, "add", "--", "inbox")
                draft.path.write_bytes(old)
            if change == "committed":
                several._commit([draft.path], "edited during decision")
        return phrase(prompt)

    monkeypatch.setattr(person, "ask", change_while_reading)
    with pytest.raises(StoreError, match="config|committed|pending store changes|digest"):
        inbox.decline(several, name, confirm, True)
    assert inbox.pending(several) == [name] and not inbox.history(several)


def test_config_change_and_ordinary_lock_gate(several, terminal):
    name = several.capture(selected_input()).path.stem
    confirm = inbox.status(several, name)["decline_sha256"]
    several.config_change("modules.ui", False)
    with pytest.raises(StoreError, match="digest"):
        inbox.decline(several, name, confirm, True)
    with several._lock(), pytest.raises(StoreError, match="locked"):
        inbox.decline(several, name, confirm, True)
    with pytest.raises(StoreError, match="draft name"):
        inbox.status(several, "../inbox/" + name)
    assert not terminal


def test_decline_rollback_keeps_unrelated_staged_work(several, terminal, monkeypatch):
    name = several.capture(selected_input()).path.stem
    confirm = inbox.status(several, name)["decline_sha256"]
    (several.root / "notes.txt").write_text("keep", encoding="utf-8")
    git(several.root, "add", "notes.txt")
    before = several.counted_receipts()

    def fail(paths, *args, **kwargs):
        git(several.root, "add", "receipts")
        raise StoreError("commit failed")

    monkeypatch.setattr(several, "_commit", fail)
    with pytest.raises(StoreError, match="commit failed"):
        inbox.decline(several, name, confirm, True)
    assert several.counted_receipts() == before
    assert git(several.root, "status", "--porcelain").strip() == "A  notes.txt"
    assert inbox.pending(several) == [name]


def test_a_handmade_decline_does_not_hide_a_draft(several):
    name = several.capture(selected_input()).path.stem
    payload = {"kind": "decline", "draft": name, "review_sha256": "0" * 64,
               "approver": "owner", "by": "test"}
    receipt = several._write_receipt(payload)
    assert inbox.pending(several) == [name]
    several._commit([receipt], "manual receipt")
    assert not inbox.history(several)
    assert inbox.pending(several) == [name]
    # Decline is a receipt-only operation. It cannot authorize other changes.
    extra = several.root / "notes.txt"
    extra.write_text("extra", encoding="utf-8")
    second = several._write_receipt(payload)
    several._commit([second, extra], "tendmem decline: inbox " + name)
    assert second.name in several.counted_receipts()[1]
    assert inbox.pending(several) == [name]


def test_untracked_and_linked_drafts_cannot_be_declined(several, terminal, tmp_path):
    draft = several.capture(selected_input())
    name = draft.path.stem
    confirm = inbox.status(several, name)["decline_sha256"]
    copy = draft.path.with_name("20261207T120000Z-abcdef-another.json")
    copy.write_bytes(draft.path.read_bytes())
    with pytest.raises(StoreError, match="committed"):
        inbox.status(several, copy.stem)
    several._commit([copy], "copy draft")
    assert inbox.status(several, copy.stem)["decline_sha256"] != confirm
    moved = tmp_path / "moved"
    draft.path.rename(moved)
    try:
        draft.path.symlink_to(moved)
    except OSError:
        pytest.skip("symlinks unavailable")
    assert name not in inbox.pending(several)
    with pytest.raises(StoreError, match="plain inbox"):
        inbox.decline(several, name, confirm, True)
    assert not terminal and not inbox.history(several)


def test_closed_state_survives_migration_and_an_unrelated_erase(sstore, terminal, monkeypatch):
    from tendmemory import migrate
    from test_migrate import _register

    _register(monkeypatch)
    secret = sstore.capture(basic_input(sensitive=True))
    draft = sstore.capture(selected_input(), proposal_only=True)
    name = draft.path.stem
    receipt = inbox.decline(sstore, name, inbox.status(sstore, name)["decline_sha256"], True)
    sstore.erase(secret.id, confirm_as_person=True)
    batch = migrate.plan(sstore, "1.1")
    migrate.apply(sstore, batch["run"], batch["batch_sha256"], True)
    assert not inbox.pending(sstore) and draft.path.exists()
    assert inbox.status(sstore, name)["state"] == "declined"
    assert receipt in sstore.kernel_receipts()[0]
