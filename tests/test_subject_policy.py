"""Only an approved subject registry can constrain new memories."""
import pytest

from conftest import basic_input, selected_input
from test_apply import at_terminal, mstore
from tendmemory import config, inbox, person
from tendmemory.spans import file_digest
from tendmemory.store import CaptureRejected, StoreError

RULE = b"- prefix: project/**\n  types: [semantic]\n  mode: value\n"
KEY = "subject_registry_sha256"


def request(store, text=RULE):
    store.config_change("modules.subject-registry", "on")
    path = store.root / "subjects.yaml"
    path.write_bytes(text)
    out = store.config_change(KEY, file_digest(text))
    assert out["status"] == "pending"
    return out["request_id"]


def test_subject_registry_applies_only_after_review(mstore, at_terminal):
    req = request(mstore)
    prior = mstore.capture(basic_input(subject="other/project")).id
    mstore.config_confirm(req, True)
    assert file_digest(RULE) in at_terminal["prompt"]
    assert mstore.get(prior).record
    assert any("subject registry" in w for w in mstore.lint().warnings)
    for change in [{"subject": "other/path"}, {"type": "episodic", "event_stage": "done"}]:
        with pytest.raises(CaptureRejected, match="subject registry"):
            mstore.capture(basic_input(**change))
    assert mstore.capture(basic_input()).id


def test_approval_rechecks_registry_and_config_after_prompt(mstore, monkeypatch):
    req = request(mstore)

    def alter(prompt):
        (mstore.root / "subjects.yaml").write_bytes(RULE.replace(b"project", b"other"))
        return req

    monkeypatch.setattr(person, "ask", alter)
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    with pytest.raises(StoreError, match="subjects.yaml"):
        mstore.config_confirm(req, True)
    assert KEY not in mstore.config


def test_mismatch_holds_writes_and_removal_requires_review(mstore, at_terminal):
    mstore.config_confirm(request(mstore), True)
    path = mstore.root / "subjects.yaml"
    path.write_bytes(RULE.replace(b"\n", b"\r\n"))
    assert not mstore.doctor().errors
    path.unlink()
    assert any("subjects.yaml" in err for err in mstore.doctor().errors)
    req = mstore.config_change(KEY, "none")
    assert req["status"] == "pending"
    with pytest.raises(CaptureRejected, match="subjects.yaml"):
        mstore.capture(basic_input())
    mstore.config_confirm(req["request_id"], True)
    assert mstore.capture(basic_input()).id


def test_inbox_cannot_activate_outside_reviewed_policy(sstore, at_terminal):
    draft = sstore.capture(basic_input(subject="other/path"), proposal_only=True)
    sstore.config_confirm(request(sstore), True)
    with pytest.raises(StoreError, match="subject registry"):
        inbox.show(sstore, draft.path.stem)
    assert inbox.pending(sstore) == [draft.path.stem]


def test_bad_config_digest_and_accidental_activation(mstore):
    assert config.shape_problems(dict(mstore.config, subject_registry_sha256="abc"))
    with pytest.raises(StoreError, match="modules.subject-registry"):
        mstore.config_change(KEY, file_digest(RULE))


def test_rule_change_while_prompt_is_open_holds_existing_draft(sstore, monkeypatch, at_terminal):
    sstore.config_confirm(request(sstore), True)
    draft = sstore.capture(selected_input(subject="project/release"), proposal_only=True)
    name = draft.path.stem
    preview = inbox.show(sstore, name)

    def change(_):
        (sstore.root / "subjects.yaml").write_text("[]", encoding="utf-8")
        return "apply " + name

    monkeypatch.setattr(person, "ask", change)
    with pytest.raises(StoreError, match="subjects.yaml"):
        inbox.apply(sstore, name, preview["review_sha256"], True)
    assert not sstore.get(draft.id).record


def test_restore_rejects_uncovered_active_subject_before_writing(sstore, tmp_path, clock, at_terminal):
    from tendmemory.export import export_store
    from tendmemory.restore import restore
    from tendmemory.store import Store

    rid = sstore.capture(basic_input(subject="other/path")).id
    dest, _ = Store.init(tmp_path / "dest", clock=clock)
    dest.config_confirm(request(dest), True)
    with pytest.raises(StoreError, match="subject registry"):
        restore(dest, export_store(sstore), True)
    assert not dest.get(rid).record


def test_changed_config_is_not_overwritten_while_confirming(mstore, monkeypatch):
    req = request(mstore)

    def alter(_):
        with (mstore.root / "config.yaml").open("ab") as f:
            f.write(b"# preserve this edit\n")
        return req

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", alter)
    with pytest.raises(StoreError, match="config.yaml changed"):
        mstore.config_confirm(req, True)
    assert b"preserve this edit" in (mstore.root / "config.yaml").read_bytes()
