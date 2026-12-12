"""The explorer works with the person's store, even when a sidecar is unlocked."""
import json
from datetime import timedelta

import pytest

from conftest import REGISTER, basic_input, hand_write, selected_input, write_files
from tendmemory import demo, sidecar_capture
from tendmemory.explorer import RecordUnavailable, snapshot, timeline
from tendmemory.store import StoreError


def test_demo_and_local_change(tmp_path, clock):
    example = demo.build(tmp_path / "d", clock=clock)
    store = example.store
    data = snapshot(store)
    assert data["scope"] == "project/infra" and data["profile"] == "standard"
    assert data["config"]["modules"]["ui"] is True
    assert str(example.src) not in json.dumps(data)
    assert len(data["records"]) == 3 and not data["omitted"]
    assert all(r["state"] == "verified" for r in data["records"])
    demo.mutate(example)
    changed, = [r for r in snapshot(store)["records"] if r["state"] == "source changed"]
    assert changed["id"] == demo.VALUE_IDS[0] and changed["hot"]
    source, = changed["sources"]
    assert source["selector"] == "table_row"
    assert "Pending" in source["quote"] and "Approved" in source["current"]
    assert "Nimbrel" not in source["current"]
    assert source["authority"] == changed["authority"] == "agent_report"
    pointer, = snapshot(example.pointer_store)["records"]
    assert pointer["mode"] == "pointer" and demo.REGISTER in pointer["pointer"]


def test_changed_source_preview_limits_and_no_writes(sstore, src):
    sstore.capture(selected_input())
    before = {p: p.read_bytes() for p in sstore.root.rglob("*") if p.is_file() and ".git" not in p.parts}
    for value, size in (("x" * 3000, 2000), ("password=abcdefghijk", 0)):
        write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", value)})
        record, = snapshot(sstore)["records"]
        assert record["state"] == "source changed"
        assert len(record["sources"][0]["current"] or "") == size
        assert record["sources"][0]["truncated"] is bool(size)
    write_files(src, {"ops/approvals.md": "gone"})
    record, = snapshot(sstore)["records"]
    assert record["state"] == "source changed" and record["sources"][0]["current"] is None
    (src / "ops/approvals.md").unlink()
    record, = snapshot(sstore)["records"]
    assert record["state"] == "unverifiable" and record["reason"]
    assert before == {p: p.read_bytes() for p in sstore.root.rglob("*") if p.is_file() and ".git" not in p.parts}


def test_history_and_expiry(standard, clock):
    rid = standard.capture(basic_input()).id
    _, record, _ = standard.load(rid)
    hand_write(standard, "history", dict(record, id="previous", status="superseded",
                                        valid_to=record["valid_from"], superseded_by=rid))
    data = timeline(standard, rid)
    assert [r["id"] for r in data["records"]] == ["previous", rid]
    assert "not evidence" in data["notice"]
    assert snapshot(standard)["omitted"] == 1
    with pytest.raises(RecordUnavailable):
        timeline(standard, "previous")
    clock.state["now"] += timedelta(days=500)
    assert snapshot(standard)["records"] == []
    with pytest.raises(RecordUnavailable):
        timeline(standard, rid)


def test_withheld_and_malformed(standard, monkeypatch):
    secret = standard.capture(basic_input(sensitive=True, claim="An unpublished project."))
    current = standard.capture(basic_input(subject="project/other", claim="Hello\u202e world."))
    (standard.root / "records" / "broken.md").write_text("invalid", encoding="utf-8")
    monkeypatch.setattr(sidecar_capture, "hydrate", lambda *args: pytest.fail("opened sidecar"))
    result = snapshot(standard)
    assert result["omitted"] == 2
    assert result["records"][0]["claim"] == r"Hello\u202e world."
    assert secret.id not in json.dumps(result) and "unpublished" not in json.dumps(result)
    assert len(timeline(standard, current.id)["records"]) == 1
    for rid in (secret.id, "unknown", "../outside", "broken"):
        with pytest.raises(RecordUnavailable):
            timeline(standard, rid)


def test_off_switch_is_read_again(standard, minimal):
    with pytest.raises(StoreError, match="module is off"):
        snapshot(minimal)
    standard.config_change("modules.ui", False)
    with pytest.raises(StoreError, match="module is off"):
        snapshot(standard)


def test_offline_even_with_remote_reader_configured(standard, monkeypatch):
    from tendmemory import remote
    from tendmemory.store import Store

    rid = standard.capture(basic_input()).id
    _, record, _ = standard.load(rid)
    record["authority"] = record["sources"][0]["authority"] = "untrusted"
    record["stance"] = "reported"
    record["sources"][0].update(ref="github:example-org/infra/issues/431",
                                select={"kind": "json_path", "path": "$.state"}, sha256="0" * 64)
    hand_write(standard, "records", record)
    monkeypatch.setattr(Store, "remote", remote.Remote())
    monkeypatch.setattr(remote.Remote, "reader_for", lambda *_: pytest.fail("used remote reader"))
    result, = snapshot(standard)["records"]
    assert result["state"] == "unverifiable"
    assert result["sources"][0]["current"] is None
    assert timeline(standard, rid)["records"][0]["id"] == rid


def test_unfinished_restore_blocks_both_reads(standard):
    from tendmemory.restore import marker_path

    rid = standard.capture(basic_input()).id
    marker_path(standard.root).write_text("{}", encoding="utf-8")
    with pytest.raises(StoreError, match="restore"):
        snapshot(standard)
    with pytest.raises(StoreError, match="restore"):
        timeline(standard, rid)


def test_below_profile_label_without_creating_queue(standard):
    rid = standard.capture(basic_input()).id
    _, record, _ = standard.load(rid)
    record.pop("invalidated_if")
    hand_write(standard, "records", record)
    result, = snapshot(standard)["records"]
    assert "below profile" in result["labels"]
    assert not (standard.root / ".derived" / "queue" / "below-profile.json").exists()


def test_demo_review_then_apply(tmp_path, clock, monkeypatch):
    from tendmemory import person, review

    sample, steps, text = demo.run(tmp_path / "d", clock=clock)
    run, iid = steps["review_run"], steps["flag"]
    assert "tendmem review " + run in text
    store = sample.store
    record, = [r for r in snapshot(store)["records"] if r["reviews"]]
    assert record["reviews"] == [{"run": run, "id": iid, "action": "flag"}]
    assert "pending" in record["claim"]
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: run)
    wording = "Corvane Hosting was approved by the review board."
    decision = review.decide(store, run, resolve={iid: "supersede"}, statements={iid: wording},
                             successors={iid: wording}, confirm_as_person=True)
    assert not any(r["reviews"] for r in snapshot(store)["records"])
    assert store.get(record["id"]).record["claim"] == record["claim"]
    applied = review.apply(store, run, decision["review_sha256"])
    assert applied.applied == [iid], applied
    successor = store.get(record["id"])
    assert successor.record["claim"] == wording
    assert [r["claim"] for r in timeline(store, successor.id)["records"]] == [record["claim"], wording]


def test_deadline_follows_first_eligibility_cutoff(standard, clock):
    rid = standard.capture(basic_input(invalidated_if=[
        {"kind": "date_reached", "date": "2026-12-11", "detail": "The planned handoff."},
        {"kind": "date_reached", "date": "2026-12-09", "detail": "The rehearsal."},
    ])).id
    result, = snapshot(standard)["records"]
    assert result["deadline"] == {"kind": "date_reached", "days_left": 2, "date": "2026-12-09"}
    assert result["due"] > result["deadline"]["date"]
    _, record, _ = standard.load(rid)
    # The last valid date still includes today. Tomorrow the record is hidden.
    hand_write(standard, "records", dict(record, valid_to="2026-12-07"))
    result, = snapshot(standard)["records"]
    assert result["deadline"] == {"kind": "valid_to", "days_left": 1, "date": "2026-12-07"}
    clock.state["now"] += timedelta(days=1)
    assert snapshot(standard)["records"] == []


def test_deadline_counts_to_review(standard, clock):
    standard.capture(basic_input(volatility="fast", consequence="medium"))
    result, = snapshot(standard)["records"]
    assert result["deadline"] == {"kind": "review", "days_left": 14, "date": result["due"]}
    clock.state["now"] += timedelta(days=13)
    assert snapshot(standard)["records"][0]["deadline"]["days_left"] == 1
    clock.state["now"] += timedelta(days=1)
    assert snapshot(standard)["records"] == []


def test_empty_store(standard):
    result = snapshot(standard)
    assert result["records"] == result["inbox"] == []
    assert not result["config"]["source_root_configured"]


def test_subject_registry_and_source_root(sstore):
    sstore.config_change("modules.subject-registry", True)
    settings = snapshot(sstore)["config"]
    assert settings["source_root_configured"]
    assert settings["modules"]["subject-registry"]
    assert not settings["subject_rules_approved"]


def test_inbox_names_only_even_for_unlocked_sensitive_drafts(sstore, monkeypatch):
    from tendmemory import sidecar

    sstore.config_change("writers", "several")
    public = sstore.capture(selected_input(body="Unreviewed notes."))
    secret = sstore.capture(basic_input(sensitive=True, claim="Hidden project."))
    monkeypatch.setattr(sidecar, "open_entry", lambda *a: pytest.fail("opened sidecar"))
    bad = sstore.root / "inbox" / "20261212T001122Z-xy1ab2-cli 1.json"
    bad.write_text("{}", encoding="utf-8")
    before = {p: p.read_bytes() for p in sstore.root.rglob("*") if p.is_file() and ".git" not in p.parts}
    result = snapshot(sstore)
    assert result["records"] == []
    assert result["inbox"] == sorted([public.path.stem, secret.path.stem])
    for value in [public.id, secret.id, "Hidden project", "Unreviewed", "Acme", "ops/approvals.md", bad.stem]:
        assert value not in json.dumps(result)
    assert before == {p: p.read_bytes() for p in sstore.root.rglob("*") if p.is_file() and ".git" not in p.parts}


def test_applied_draft_leaves_inbox(sstore, monkeypatch):
    from tendmemory import inbox, person

    draft = sstore.capture(selected_input(), proposal_only=True)
    name = draft.path.stem
    assert snapshot(sstore)["inbox"] == [name]
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.rsplit("Type ", 1)[1].split(" to confirm")[0])
    inbox.apply(sstore, name, inbox.show(sstore, name)["review_sha256"], True)
    result = snapshot(sstore)
    assert result["inbox"] == []
    assert result["records"][0]["id"] == draft.id
    assert name not in json.dumps(result)


def test_unavailable_inbox_keeps_records_readable(standard, monkeypatch):
    from tendmemory import inbox

    def unavailable(store):
        raise StoreError("private error details")

    rid = standard.capture(basic_input()).id
    monkeypatch.setattr(inbox, "pending", unavailable)
    result = snapshot(standard)
    assert result["records"][0]["id"] == rid
    assert result["inbox"] is None
    assert "private error" not in json.dumps(result)


def test_project_links_only_between_visible_memories(standard):
    standard.config_change("modules.access-inheritance", True)
    parent = standard.capture(basic_input(id="plan-a", readers=["ops"])).id
    child = standard.capture(basic_input(id="plan-b", subject="project/release",
                                         claim="Allow time for tests.", derived_from=[parent])).id
    missing = "hidden-plan"
    _, record, _ = standard.load(child)
    record["depends_on"] = [{"record": parent}, {"record": missing}]
    hand_write(standard, "records", record, commit=True)
    visible = {r["id"]: r for r in snapshot(standard)["records"]}
    assert visible[child]["parents"] == [parent]
    assert visible[child]["assumptions"] == []
    standard.config_change("modules.dependencies", True)
    data = snapshot(standard)
    visible = {r["id"]: r for r in data["records"]}
    assert visible[child]["assumptions"] == [parent]
    assert missing not in json.dumps(data)


def test_snapshot_parses_each_ordinary_record_once_and_reloads_edits(sstore, monkeypatch):
    from tendmemory import recordfile

    rid = sstore.capture(basic_input()).id
    path = sstore.root / "records" / (rid + ".md")
    original = recordfile._load_frontmatter
    calls = []

    def count(text):
        if rid in text:
            calls.append(text)
        return original(text)

    monkeypatch.setattr(recordfile, "_load_frontmatter", count)
    row, = snapshot(sstore)["records"]
    assert row["id"] == rid and len(calls) == 1
    path.write_text("---\nid: " + rid + "\n---\n", encoding="utf-8")
    refreshed = snapshot(sstore)
    assert refreshed["records"] == [] and refreshed["omitted"] == 1
    assert len(calls) == 2
