"""Synthetic regressions from issue #7. Measure delivery to a caller only.

No external records, models, graded answers or held-out fixtures are used.
"""
import json

import pytest

from conftest import basic_input, git, make_repo, store_on
from tendmemory import checks, cli, curate, hotset, inbox, person, review
from tendmemory.export import bundle_from_texts
from tendmemory.proposals import record_digest
from tendmemory.recall import recall, render
from tendmemory.recordfile import render_record_file
from tendmemory.store import CaptureRejected, SourceInput, Store


@pytest.fixture
def terminal(monkeypatch, capsys):
    """Run user-facing commands on the scenario store's fixed clock."""
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "show", lambda text: None)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.rsplit("Type ", 1)[1].split(" to confirm")[0])

    def run(store, *args, code=0):
        monkeypatch.setattr(cli, "_store", lambda args: store)
        status = cli.main(list(args))
        output = capsys.readouterr()
        assert status == code, (args, output)
        return output

    return run


def line(number):
    return {"kind": "lines", "from": number, "to": number}


def pointer(name, number, ref="releases.md"):
    return basic_input(
        id="release-" + name, subject="project/release/" + name,
        claim="Read the release checklist for the %s step." % name,
        sources=[SourceInput(ref, select=line(1))], mode="pointer", hot=True,
        pointer={"ref": ref, "select": line(number), "read_before": "act"},
    )


def delivered(store, terminal):
    prefix = terminal(store, "adapter", "session-start").out
    memory = [row for row in prefix.splitlines() if row.startswith("- ")]
    assert all(hotset.line_digest_ok(row) for row in memory)
    return {row.split()[1] for row in memory}


@pytest.mark.parametrize("approve", [False, True], ids=["reject-merge", "apply-merge"])
def test_distinct_release_steps_survive_only_if_the_lossy_merge_is_rejected(tmp_path, clock, terminal, approve, monkeypatch):
    actions = ["Archive the signed manifest.", "Notify the translation team."]
    repo = make_repo(tmp_path / "project", {"releases.md": "Release checklist\n" + "\n".join(actions)
                                            + "\nBoth tasks belong to the release coordinator.\n"})
    store = store_on(tmp_path, clock, repo, "minimal")
    kept = store.capture(pointer("archive", 2)).id
    lost = store.capture(pointer("notification", 3)).id
    required = {kept: actions[0], lost: actions[1]}

    def answers():
        entries = recall(store, "release checklist", resolve_pointers=True).entries
        return {e["id"]: e["resolved"]["text"] for e in entries}

    assert delivered(store, terminal) == set(required)
    assert answers() == required
    proposal = {"action": "merge", "target": lost, "base_sha256": record_digest(store, lost),
                "survivor": kept, "survivor_sha256": record_digest(store, kept),
                "evidence": [{"ref": "releases.md", "select": line(4)}]}
    result = curate.curate(store, "rot", proposals=[proposal])
    item, = result.items
    assert item["action"] == "merge"
    from tendmemory import review_html

    store.config_change("modules.ui", True)
    warning = "Startup impact: applying this change retires hot record " + lost
    for preview in (review.show(store, result.run), review.show(store, result.run, fmt="diff"),
                    review_html.render(store, result.run)):
        assert warning in preview and "survivor keeps its own settings" in preview
    shown = []
    monkeypatch.setattr(person, "show", shown.append)
    choice = {"accept" if approve else "reject": [item["id"]]}
    decision = review.decide(store, result.run, confirm_as_person=True, **choice)
    assert (warning in " ".join(shown)) is approve
    assert delivered(store, terminal) == set(required)  # Review alone cannot drop a line.
    assert answers() == required
    if approve:
        assert review.apply(store, result.run, decision["review_sha256"]).applied == [item["id"]]
        assert store.get(lost).id == kept  # The redirect works, but loses a distinct step.
    assert not store.lint().errors
    remaining = delivered(store, terminal)
    assert remaining == ({kept} if approve else set(required))
    assert answers() == ({kept: actions[0]} if approve else required)
    if approve:
        # Recover the lost delivery path explicitly, preserving the history.
        replacement = pointer("notification", 3)
        replacement.id = "release-notification-restored"
        fresh = store.capture(replacement).id
        assert delivered(store, terminal) == {kept, fresh}
        assert answers() == {kept: actions[0], fresh: actions[1]}


def test_large_foreign_index_requires_an_explicit_import_selection(sstore, src, terminal):
    kept = sstore.capture(basic_input(hot=True)).id
    count = 2 * hotset.MAX_LINES
    notes = [{"text": "Notebook section %03d lists its editing checks." % n, "hot": True}
             for n in range(count, 0, -1)]
    (src / "index.json").write_text(json.dumps(notes), encoding="utf-8")
    before = git(sstore.root, "rev-parse", "HEAD")
    preview = json.loads(terminal(sstore, "import", "index.json", "--json").out)
    assert preview["ready"] == count and preview["held"] == 0
    assert [item["claim"] for item in preview["items"]] == [note["text"] for note in notes]
    args = ("import", "index.json", "--stage", preview["sha256"])
    refusal = terminal(sstore, *args, code=1)
    assert "at most 20" in refusal.err and "--item" in refusal.err
    assert not inbox.pending(sstore) and git(sstore.root, "rev-parse", "HEAD") == before
    staged = json.loads(terminal(sstore, *args, "--item", "1", "--item", str(count), "--json").out)["staged"]
    assert [d["item"] for d in staged] == [1, count]
    assert len(inbox.pending(sstore)) == 2
    for draft in staged:
        plan = inbox.show(sstore, draft["draft"])
        record = plan["record"]
        assert record["claim"] == notes[draft["item"] - 1]["text"]
        assert record["authority"] == "untrusted" and not record.get("retrieval")
        inbox.apply(sstore, draft["draft"], plan["review_sha256"], True)
        applied = sstore.get(record["id"])
        assert applied.authority == "untrusted" and not applied.record.get("retrieval")
    assert delivered(sstore, terminal) == {kept}
    again = json.loads(terminal(sstore, "import", "index.json", "--json").out)
    assert again["ready"] == count - 2
    assert [i["item"] for i in again["items"] if i["state"] == "duplicate"] == [1, count]


@pytest.mark.parametrize("limit", ["lines", "bytes"])
def test_oversize_native_restore_preserves_records_and_refuses_the_whole_prefix(
        standard, tmp_path, clock, terminal, limit, monkeypatch):
    # Build a native bundle without weakening the hot budget even in the test.
    seed, _ = Store.init(tmp_path / "seed", clock=clock)
    template = seed.get(seed.capture(basic_input(hot=True)).id).record
    count = 2 * hotset.MAX_LINES if limit == "lines" else hotset.MAX_LINES // 2
    files = []
    for n in range(count, 0, -1):
        rid = "check-%03d" % n
        claim = "Editing check %03d. " % n + ("海" * 98 if limit == "bytes" else "")
        record = dict(template, id=rid, subject="project/editing/" + rid, claim=claim)
        files.append(("records/" + rid + ".md", render_record_file(record, "")))
    stale = hotset.load(standard).text
    bundle = bundle_from_texts(files)
    estimate = standard.preview_restore(bundle)["startup_estimate"]
    assert not estimate["fits"] and estimate["lines"] == count
    seen = []
    monkeypatch.setattr(person, "show", seen.append)
    result = standard.restore(bundle, confirm_as_person=True)
    assert "Startup estimate exceeds" in " ".join(seen)
    assert len(result.restored) == count == len(list(standard.iter_eligible()))
    assert standard.get("check-001").record and standard.get("check-%03d" % count).record
    refusal = terminal(standard, "recall", "--hot", code=1)
    assert not refusal.out and "over its budget" in refusal.err and limit in refusal.err
    if limit == "lines":
        assert "%d lines" % count in refusal.err
    else:
        assert str(hotset.MAX_BYTES) in refusal.err
    assert hotset.index_path(standard).read_text(encoding="utf-8") == stale
    adapter = terminal(standard, "adapter", "session-start", code=1)
    assert not adapter.out and "nothing loaded" in adapter.err


def test_sibling_repository_is_not_a_fallback_source(tmp_path, clock, terminal, monkeypatch):
    answer = "Record the draft number in the handover log."
    here = make_repo(tmp_path / "here", {"local.md": "Only local material.\n"})
    other = make_repo(tmp_path / "elsewhere", {"releases.md": "Release checklist\n" + answer + "\n"})
    original, _ = Store.init(tmp_path / "original", source_root=str(other), clock=clock)
    rid = original.capture(pointer("handover", 2)).id
    entry, = recall(original, "handover", resolve_pointers=True).entries
    assert entry["read_state"] == checks.VERIFIED and entry["resolved"]["text"] == answer
    store = store_on(tmp_path, clock, here)
    assert store.restore(original.export(), confirm_as_person=True).restored == [rid]
    monkeypatch.chdir(other)  # Even a shell inside the sibling does not change source_root.
    entry, = recall(store, "handover", resolve_pointers=True).entries
    assert entry["read_state"] == checks.UNVERIFIABLE
    assert entry["resolved"]["status"] == "unreadable" and entry["resolved"]["text"] is None
    assert answer not in render(entry) and "Say the value is unknown" in render(entry)
    with pytest.raises(CaptureRejected):
        store.capture(pointer("bypass", 2, "../elsewhere/releases.md"))
    frame = terminal(store, "recall", "handover", "--resolve").out
    assert answer not in frame and "unverifiable" in frame and "unreadable" in frame
    # A file of the same name in the configured tree is read on its own terms.
    local = "Send the draft to the local editor."
    (here / "releases.md").write_text("Local checklist\n" + local + "\n", encoding="utf-8")
    entry, = recall(store, "handover", resolve_pointers=True).entries
    assert entry["read_state"] == checks.CHANGED and entry["resolved"]["text"] == local
    assert answer not in render(entry)


@pytest.mark.parametrize("parent_hot", [False, True])
def test_retiring_an_ancestor_warns_without_exposing_derived_reminders(
        standard, terminal, monkeypatch, parent_hot):
    from tendmemory import reader, review_html, sidecar_capture

    standard.config_change("modules.access-inheritance", "on")
    parent = standard.capture(basic_input(id="schedule", readers=["ops"], hot=parent_hot)).id
    middle = standard.capture(basic_input(id="rollout", subject="project/plan", derived_from=[parent])).id
    claim = "Archive the signed manifest."
    leaf = standard.capture(basic_input(id="archive-step", subject="project/archive", claim=claim,
                                        derived_from=[middle], hot=True)).id
    private = standard.capture(basic_input(subject="private/notes", sensitive=True)).id
    assert leaf in delivered(standard, terminal)
    run = curate.retract(standard, parent, "withdrawn").run
    shown = []
    with monkeypatch.context() as patch:
        patch.setattr(person, "show", shown.append)
        patch.setattr(sidecar_capture, "hydrate", lambda *_: pytest.fail("opened a sidecar"))
        patch.setattr(reader.SourceRoot, "read", lambda *_: pytest.fail("read unrelated evidence"))
        previews = [review.show(standard, run), review.show(standard, run, fmt="diff"),
                    review_html.render(standard, run)]
        decision = review.decide(standard, run, accept=["retract-001"], confirm_as_person=True,
                                 statements={"retract-001": "Withdraw the old schedule."})
    for output in [*previews, " ".join(shown)]:
        assert "Hot reminders derived from this record may disappear" in output
        assert ("retires hot record " + parent in output) is parent_hot
        assert not any(value in output for value in (leaf, middle, private, claim))
    assert leaf in delivered(standard, terminal)
    assert review.apply(standard, run, decision["review_sha256"]).applied == ["retract-001"]
    assert leaf not in delivered(standard, terminal)


def test_startup_warning_traces_only_derivations_and_scans_once(standard, monkeypatch):
    calls = []

    def records(store):
        calls.append(store)
        yield "hot", {"retrieval": {"hot": True}, "derived_from": ["first"],
                      "depends_on": [{"record": "other"}]}, "", ""
        yield "first", {"derived_from": ["second"]}, "", ""
        yield "second", {"derived_from": ["first"]}, "", ""  # malformed cycle
        yield "cold", {"derived_from": ["other"]}, "", ""

    monkeypatch.setattr(curate, "_active", records)
    assert not review.startup_ancestors(standard, [{"action": "amend", "target": "first"}])
    assert not calls
    items = [{"action": "merge", "target": "other"}, {"action": "supersede", "target": "first"},
             {"action": "repoint", "target": "second"}]
    assert review.startup_ancestors(standard, items) == {"first", "second"}
    assert calls == [standard]


def test_withheld_reminder_cannot_trigger_an_indirect_warning(standard):
    from conftest import hand_write

    standard.config_change("modules.access-inheritance", "on")
    parent = standard.capture(basic_input(id="schedule", readers=["ops"])).id
    child = standard.capture(basic_input(id="reminder", hot=True, subject="project/notice",
                                         derived_from=[parent])).id
    directory, record, body = standard.load(child)
    hand_write(standard, directory, dict(record, access={"readers": []}), body, commit=True)
    assert standard.get(child).record is None
    run = curate.retract(standard, parent, "withdrawn").run
    assert "Startup impact" not in review.show(standard, run)
