"""Exercise the public Python API against real git stores."""
import hashlib
import json
from datetime import timedelta

import pytest

from conftest import ACME_ROW, REGISTER, REPO, basic_input, commit_files, git, selected_input, write_files
from tendmemory import person, remote, sdk


@pytest.fixture
def client(tmp_path, src, clock):
    return sdk.Memory.create(tmp_path / "memory", source_root=src, clock=clock)


@pytest.fixture
def terminal(monkeypatch):
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0])


def test_format_conformance():
    cases = json.loads((REPO / "conformance/record-cases.json").read_text(encoding="utf-8"))["cases"]
    assert cases
    for case in cases:
        if case["schema"] == "file":
            errors = sdk.file_errors(case["file"])
        elif case["schema"] == "record":
            errors = sdk.record_errors(case["record"], case["profile"])
        else:
            assert case["schema"] == "sidecar"
            errors = sdk.sidecar_errors(case["record"])
        assert bool(errors) == (case["expect"] == "reject"), case["name"]
    profiles = {"fast-test-command": "minimal", "billing-event-sourcing-declined": "strict"}
    stubs = {}
    for path in (REPO / "examples").rglob("*.md"):
        if path.name == "README.md":
            continue
        text = path.read_text(encoding="utf-8")
        assert not sdk.file_errors(text)
        record, _ = sdk.split_record_file(text)
        assert record["id"] == path.stem
        assert not sdk.record_errors(record, profiles.get(path.stem, "standard"))
        if record.get("sensitive"):
            stubs[path.stem] = record
    assert stubs
    for path in (REPO / "examples/sidecar").glob("*.json"):
        entry = json.loads(path.read_text(encoding="utf-8"))
        assert not sdk.sidecar_errors(entry)
        assert len(stubs[entry["id"]]["sources"]) == len(entry["sources"])


def test_reads_follow_source_changes_and_expiry(client, src, clock):
    saved = client.capture(selected_input(hot=True))
    unrelated = client.capture(basic_input())
    before = saved.path.read_bytes(), unrelated.path.read_bytes()
    assert client.get(saved.id, read_budget=0).sha256 == hashlib.sha256(before[0]).hexdigest()
    assert client.get(saved.id, read_budget=0).entry["read_state"] == "never checked"
    assert client.get(saved.id).entry["read_state"] == "verified"
    assert saved.id in client.hot().text
    assert client.check().states[saved.id].state == "verified"
    base = git(src, "rev-parse", "HEAD").strip()
    commit_files(src, {"ops/approvals.md": REGISTER.replace("Nimbrel", "Other")})
    assert not client.impact(base).affected
    commit_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    assert [a.id for a in client.impact(base).affected] == [saved.id]
    assert client.check(since=base).wrote_checks
    result = client.recall("acme")
    assert "source changed" in sdk.render_result(result)
    assert client.get(saved.id).entry == result.entries[0]
    assert client.get(saved.id, read_budget=0).entry["read_state"] == "unverifiable"
    assert client.plan("rot")["selection"][0]["id"] == saved.id
    assert client.renew(saved.id)["renewed"] == []
    assert before == (saved.path.read_bytes(), unrelated.path.read_bytes())
    clock.state["now"] += timedelta(days=500)
    assert client.get(saved.id).render() == ""
    assert client.get(saved.id).reasons
    assert client.get(saved.id).sha256 is None
    assert client.recall("acme").entries == []
    assert saved.id not in client.hot().text
    assert client.history(saved.id)["records"][0]["id"] == saved.id
    assert "not evidence" in client.why(saved.id)["notice"]
    write_files(src, {"ops/approvals.md": REGISTER})
    assert client.renew(saved.id)["renewed"] == [saved.id]
    assert client.get(saved.id).entry["id"] == saved.id


def test_pointer_uses_current_span_or_no_value(client, src):
    rid = client.capture(selected_input(mode="pointer", claim="Read the Acme Hosting register.",
        pointer={"ref": "ops/approvals.md", "select": dict(ACME_ROW, columns=["Status"])})).id
    assert "resolved" not in client.get(rid).entry
    value = client.get(rid, resolve=True)
    assert value.entry["claim_role"] == "label"
    assert value.entry["resolved"]["class"] == "untrusted"
    assert "> Status: Pending" in value.render()
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    assert "Status: Approved" in sdk.render_result(client.recall("acme", resolve=True))
    write_files(src, {"ops/approvals.md": "gone"})
    assert client.get(rid, resolve=True).entry["resolved"]["status"] == "unreadable"


def test_fresh_search_shares_read_budget_and_preserves_normal_output(client, src):
    saved = client.capture(selected_input())
    first, second = client.recall_many(["Acme", "Acme"], fresh=True, read_budget=1)
    assert first.entries[0]["id"] == saved.id and first.withheld == 0
    assert second.entries == [] and second.withheld == 1 and second.reads_left == 0
    limited = client.recall("Acme", fresh=True, token_budget=1)
    assert limited.omitted == 1 and limited.withheld == 0
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    blocked = client.recall(subject="vendor", fresh=True)
    assert blocked.entries == [] and blocked.withheld == 1
    assert saved.id in sdk.checks.ChecksFile(client.root).queue
    ordinary = client.recall("Acme").as_json()
    assert "withheld" not in ordinary and ordinary["results"][0]["id"] == saved.id


def test_fresh_value_requires_all_direct_sources_on_this_read(client, src):
    saved = client.capture(selected_input())
    original = saved.path.read_bytes()
    assert client.get(saved.id, fresh=True, read_budget=0).entry is None
    assert client.get(saved.id, fresh=True).entry["class"] == "agent_report"
    assert client.get(saved.id, fresh=True, read_budget=0).entry is None
    write_files(src, {"ops/approvals.md": REGISTER.replace("Nimbrel", "Other")})
    assert client.get(saved.id, fresh=True).entry["read_state"] == "verified"
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    stale = client.get(saved.id, fresh=True)
    assert stale.entry is stale.sha256 is None and stale.render() == ""
    assert "source changed" in stale.reasons[0]
    assert saved.id in sdk.checks.ChecksFile(client.root).queue
    (src / "ops/approvals.md").unlink()
    assert "unverifiable" in client.get(saved.id, fresh=True).reasons[0]
    assert saved.path.read_bytes() == original


def test_fresh_multi_source_read_requires_budget_for_both(client, src):
    write_files(src, {"ops/account.txt": "Active"})
    req = selected_input()
    req.sources.append(sdk.SourceInput(ref="ops/account.txt", select={"kind": "whole"}))
    rid = client.capture(req).id
    assert client.get(rid, fresh=True, read_budget=2).entry is not None
    assert client.get(rid, fresh=True, read_budget=1).entry is None
    write_files(src, {"ops/account.txt": "Inactive"})
    assert client.get(rid, fresh=True, read_budget=2).entry is None


def test_fresh_does_not_treat_partial_evidence_as_complete(client):
    note = client.capture(basic_input())
    assert not client.get(note.id, fresh=True).entry
    req = selected_input()
    req.sources.append(sdk.SourceInput(ref="session:example/turn-1"))
    rid = client.capture(req).id
    assert client.get(rid).entry["read_state"] == "verified"
    assert "incomplete evidence" in client.get(rid, fresh=True).reasons[0]
    assert client.recall("Acme", fresh=True).withheld == 1


def test_fresh_pointer_needs_a_live_target_even_when_its_evidence_matches(client, src):
    rid = client.capture(selected_input(mode="pointer", claim="Read the Acme approval.",
        sources=[sdk.SourceInput(ref="ops/approvals.md", select={"kind": "lines", "from": 1, "to": 1})],
        pointer={"ref": "ops/approvals.md", "select": dict(ACME_ROW, columns=["Status"])})).id
    assert client.get(rid, fresh=True, read_budget=1).entry is None
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    current = client.get(rid, fresh=True)
    assert current.entry["resolved"]["class"] == "untrusted"
    assert "Status: Approved" in current.render() and "Pending" not in current.render()
    assert client.recall("Acme", fresh=True, read_budget=1).withheld == 1
    live = client.recall("Acme", fresh=True).entries[0]["resolved"]
    assert live["class"] == "untrusted" and "Status: Approved" in live["text"]
    write_files(src, {"ops/approvals.md": REGISTER.splitlines()[0] + "\n"})
    assert client.get(rid).entry["read_state"] == "verified"
    assert client.get(rid, fresh=True).entry is None


def test_capture_switch_precedes_reading_transcript(client, monkeypatch):
    client.capture_off()
    monkeypatch.setenv("TENDMEM_TRANSCRIPT", "not-a-file")
    before = git(client.root, "rev-parse", "HEAD")
    with pytest.raises(sdk.StoreError, match="capture is off"):
        client.capture(basic_input())
    with pytest.raises(sdk.StoreError, match="capture is off"):
        client.curate("rot")
    assert git(client.root, "rev-parse", "HEAD") == before


def test_configuration_and_visibility_across_clients(client, clock):
    peer = sdk.Memory(client.root, clock=clock)
    result = client.request_config("import.mode", "active_labeled")
    assert peer.get_config()["import"]["mode"] == "propose"
    assert peer.pending_config()[0]["id"] == result["request_id"]
    with pytest.raises(sdk.PersonRequired):
        peer.confirm_config(result["request_id"])
    assert not client.doctor().errors
    assert not client.lint().errors
    peer.request_config("profile", "strict")
    assert client.get_config()["profile"] == "strict"
    with pytest.raises(sdk.CaptureRejected):
        client.capture(basic_input())


def test_frames_and_flag_labels(client):
    a = client.capture(basic_input(claim="Use quick tests\u202e for staging."))
    assert "\\u202e" in client.get(a.id).render()
    plan = client.plan("rot")
    target, = plan["selection"]
    flag = {"action":"flag", "target":a.id, "base_sha256":target["base_sha256"],
            "reasoning":"Check this.", "evidence":[{"ref":"https://forum.example.com/t/1","quote":"x"}]}
    run = client.curate("rot", proposals=[flag], model="test")
    assert run.receipt.is_file()
    assert client.review(run.run, fmt="json")["items"]
    lookup = client.get(a.id)
    assert "lower-authority claim pending review" in lookup.entry["labels"]
    assert lookup.entry == client.recall("quick").entries[0]
    assert "Check this." not in lookup.render()


def test_review_and_apply_are_separate(client, terminal):
    saved = client.capture(basic_input(hot=True))
    run = client.retract(saved.id, kind="withdrawn").run
    item, = client.review(run, fmt="json")["items"]
    assert item["id"] in client.review(run)
    assert run in client.review(run, fmt="html")
    args = dict(accept=[item["id"]], statements={item["id"]: "Forget this record."})
    with pytest.raises(sdk.PersonRequired):
        client.decide(run, **args)
    decision = client.decide(run, confirm_as_person=True, **args)
    with pytest.raises(sdk.StoreError, match="digest"):
        client.apply(run, confirm="0" * 64)
    assert saved.id in client.hot().text
    assert client.apply(run, confirm=decision["review_sha256"]).applied == [item["id"]]
    assert client.get(saved.id).entry is None
    assert saved.id not in client.hot().text
    assert not client.recall("quick").entries
    with pytest.raises(sdk.CaptureRejected, match="retracted"):
        client.capture(basic_input())


def test_sidecar_erase_and_restore(client, tmp_path, clock, terminal):
    secret = client.capture(basic_input(sensitive=True, claim="An unreleased feature."))
    public = client.capture(selected_input())
    assert b"unreleased" not in secret.path.read_bytes()
    assert b"unreleased" not in client.export()
    assert "unreleased" in client.get(secret.id).render()
    with pytest.raises(sdk.PersonRequired):
        client.erase(secret.id)
    client.erase(secret.id, confirm_as_person=True)
    assert not client.get(secret.id).entry
    assert not client.recall("unreleased").entries
    data = client.export(tmp_path / "bundle")
    restored = sdk.Memory.create(tmp_path / "restored", clock=clock)
    with pytest.raises(sdk.PersonRequired):
        restored.restore(data)
    restored.restore(data, confirm_as_person=True)
    assert not restored.get(secret.id).entry
    assert restored.get(public.id).entry["claim"] == client.get(public.id).entry["claim"]


def test_remote_is_opt_in(client, clock, terminal):
    from test_remote_readers import freeze_pointer, ISSUE, REGISTRY, write_result

    root = client.root.parent / "recorded"
    path = write_result(root, "github:example-org/infra/issues/431", ISSUE)
    connected = sdk.Memory(client.root, remote=remote.recorded(root), clock=clock)
    (client.root / "sources.yaml").write_text(REGISTRY, encoding="utf-8")
    request = connected.request_registry_approval()
    connected.confirm_config(request["request_id"], confirm_as_person=True)
    rid = connected.capture(freeze_pointer()).id
    value = connected.get(rid, resolve=True).entry["resolved"]
    assert value["text"] == "open" and value["class"] == "system_of_record"
    assert client.get(rid, resolve=True).entry["resolved"]["status"] == "unreadable"
    path.unlink()
    assert connected.get(rid, resolve=True).entry["resolved"]["text"] is None


@pytest.mark.parametrize("changed", [False, True])
def test_supersession_follows_reviewed_evidence(tmp_path, src, clock, terminal, changed):
    client = sdk.Memory.create(tmp_path / "memory", profile="minimal", source_root=src, clock=clock)
    rid = client.capture(selected_input()).id
    other = client.capture(basic_input())
    before = other.path.read_bytes()
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    target = next(row for row in client.plan("rot")["selection"] if row["id"] == rid)
    proposal = {
        "action": "supersede", "target": rid, "base_sha256": target["base_sha256"],
        "reasoning": "The register shows Approved.", "confidence": "high",
        "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW),
                      "quote": "| Acme Hosting | Approved | 2026-10-05 |"}],
        "valid_to": "2026-12-07", "successor": {"claim": "The Acme Hosting migration was approved."},
    }
    run = client.curate("rot", proposals=[proposal])
    sid, = [item["id"] for item in run.items if item["action"] == "supersede"]
    decision = client.decide(run.run, accept=[sid], confirm_as_person=True)
    if changed:
        write_files(src, {"ops/approvals.md": REGISTER})
    result = client.apply(run.run, confirm=decision["review_sha256"])
    current = client.get(rid)
    assert other.path.read_bytes() == before
    if changed:
        assert result.stale and not result.applied
        assert current.entry["id"] == rid
    else:
        assert result.applied == [sid]
        assert current.entry["id"] != rid
        assert client.get(rid, fresh=True).entry == current.entry
        assert current.entry == client.recall("acme").entries[0]
        assert "pending" not in current.render().lower()
        assert len(client.history(rid)["records"]) == 2


def test_untrusted_copies_never_outrank_local_records(client):
    client.capture(basic_input())
    client.capture(selected_input(claim="Acme quick check."))
    order = [row["id"] for row in client.recall("quick").entries]
    sources = [sdk.SourceInput(ref=f"https://forum.example.com/{n}", channel="external",
                               quote="Use the quick target.") for n in range(8)]
    with pytest.raises(sdk.CaptureRejected):
        client.capture(basic_input(subject="quick/target", sources=sources, hot=True))
    rid = client.capture(basic_input(subject="quick/target", sources=sources)).id
    hits = client.recall("quick").entries
    assert [row["id"] for row in hits] == order + [rid]
    assert hits[-1]["class"] == hits[-1]["section"] == "untrusted"


def test_validity_and_belief_have_distinct_dates(client):
    rid = client.capture(basic_input(valid_from="2026-10-15")).id
    assert client.history(valid_at="2026-10-16")["records"][0]["id"] == rid
    assert not client.history(believed_at="2026-10-16")["records"]


def test_profile_change_preserves_eligible_reads(tmp_path, clock):
    client = sdk.Memory.create(tmp_path / "memory", profile="minimal", clock=clock)
    rid = client.capture(basic_input(invalidated_if=[])).id
    client.request_config("profile", "strict")
    assert "below profile" in client.get(rid).entry["labels"]
    assert "below profile" in client.recall("quick").entries[0]["labels"]


def test_git_scrub_requires_explicit_history_rewrite(client, terminal):
    rid = client.capture(basic_input()).id
    other = client.capture(selected_input())
    before = other.path.read_bytes()
    with pytest.raises(sdk.StoreError, match="rewrite-history"):
        client.scrub([rid], confirm_as_person=True)
    result = client.scrub([rid], rewrite_history=True, confirm_as_person=True)
    assert f"records/{rid}.md" in result.paths
    assert client.get(rid).entry is None
    assert not git(client.root, "log", "--all", "--", f"records/{rid}.md").strip()
    assert other.path.read_bytes() == before


def test_staging_is_separate_from_integration(client):
    staged = client.capture(basic_input(), proposal_only=True)
    assert staged.inbox and staged.path.parent.name == "inbox"
    assert client.get(staged.id).entry is None
    saved = client.capture(selected_input())
    initial = saved.path.read_bytes()
    proposal = {"action": "flag", "target": saved.id, "base_sha256": client.get(saved.id).sha256,
                "reasoning": "Verify this source.",
                "evidence": [{"ref": "https://forum.example.com/t/1", "quote": "Issue reopened."}]}
    result = client.propose(proposal)
    assert client.review(result.run, fmt="json")["items"][0]["target"] == saved.id
    assert saved.path.read_bytes() == initial


def test_keyword_search_and_subject_browsing(client):
    saved = client.capture(selected_input())
    client.capture(basic_input())
    assert client.recall(subject="vendor").entries == [client.get(saved.id).entry]
    assert client.recall("hosting pending", subject="vendor", match="all").entries[0]["id"] == saved.id
    assert not client.recall("hosting quick", match="all").entries


def test_decline_pending_draft_with_separate_digest(client, terminal):
    saved = client.capture(selected_input(), proposal_only=True)
    draft = saved.path.stem
    assert client.draft_history() == []
    row = client.draft_status(draft)
    assert row["state"] == "pending"
    with pytest.raises(sdk.PersonRequired):
        client.decline_draft(draft, confirm=row["decline_sha256"])
    receipt = client.decline_draft(draft, confirm=row["decline_sha256"], confirm_as_person=True)
    decision = client.draft_status(draft)
    assert decision["state"] == "declined" and decision["receipt"] == receipt.name
    assert client.draft_history() == [decision]
    assert not client.pending_drafts() and not client.get(saved.id).entry


def test_review_draft_before_publication(client, terminal):
    saved = client.capture(selected_input(), proposal_only=True)
    draft, = client.pending_drafts()
    assert draft == saved.path.stem and not client.get(saved.id).entry
    plan = client.review_draft(draft)
    with pytest.raises(sdk.PersonRequired):
        client.apply_draft(draft, confirm=plan["review_sha256"])
    receipt = client.apply_draft(draft, confirm=plan["review_sha256"], confirm_as_person=True)
    assert receipt.is_file() and not client.pending_drafts()
    assert client.draft_status(draft)["state"] == "applied"
    assert client.get(saved.id).entry["read_state"] == "verified"


def test_rebuild_hot_set_and_refuse_stale_cache(client, monkeypatch):
    from tendmemory import hotset

    saved = client.capture(basic_input(hot=True))
    first = client.hot()
    assert first.ok
    (client.root / ".derived" / "INDEX.md").unlink()
    assert client.hot().text == first.text
    monkeypatch.setattr(hotset, "MAX_LINES", 0)
    assert client.hot().text is None
    assert client.get(saved.id).entry


def test_attestation_needs_a_person(client, terminal):
    claim = "Use the quick target."
    saved = client.capture(basic_input(claim=claim, sources=[sdk.SourceInput(ref="session:q", quote=claim)]))
    assert client.get(saved.id).entry["class"] == "agent_report"
    with pytest.raises(sdk.PersonRequired):
        client.attest(saved.id)
    client.attest(saved.id, confirm_as_person=True)
    assert client.get(saved.id).entry["class"] == "principal_statement"
