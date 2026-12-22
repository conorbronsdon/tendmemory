"""Tier 0 re-cite (DESIGN decision 52).

A pointer record whose source span covers a row that keeps growing reads
"source changed" at every new cell, though what it points to is still the
right place. `recite` lets the kernel narrow that span to a part of the same
place, with no reviewer, and refuses everything that could hide a change in
what the store reports."""
import json

import pytest

from tendmemory.checking import check_all
from tendmemory.cli import main
from tendmemory.recall import recall
from tendmemory.store import SourceInput, StoreError

from conftest import commit_files, git, make_repo, selected_input, store_on

GOALS = (
    "# Goals\n\n"
    "| Metric | Target | Jan | Feb |\n|---|---|---|---|\n"
    "| Followers | 14,000 | 10,378 | 10,470 |\n"
    "| Subscribers | 5,000 | 3,100 | 3,150 |\n"
)
ROW = {"kind": "regex", "pattern": r"(\| Followers \| 14,000 \|[^\n]*)"}
LABEL = {"kind": "regex", "pattern": r"(\| Followers \| 14,000 \|)"}


@pytest.fixture
def goals(tmp_path):
    return make_repo(tmp_path / "goals-src", {"goals.md": GOALS})


@pytest.fixture
def gstore(tmp_path, clock, goals):
    return store_on(tmp_path, clock, goals)


def _pointer(store, **over):
    data = dict(
        mode="pointer", subject="metrics/followers",
        claim="Read the Followers row in goals.md; its rightmost filled cell is the current count.",
        sources=[SourceInput(ref="goals.md", select=dict(ROW))],
        pointer={"ref": "goals.md", "select": dict(ROW)},
        invalidated_if=[{"kind": "source_changed", "detail": "The cited span changes."}],
    )
    data.update(over)
    return store.capture(selected_input(**data)).id


def _state(store, rid):
    return check_all(store).states[rid].state


def _grow(goals):
    commit_files(goals, {"goals.md": GOALS.replace("10,470 |", "10,470 | 10,557 |")})


def test_a_growing_row_reads_verified_again_after_a_recite(gstore, goals):
    rid = _pointer(gstore)
    _grow(goals)
    assert _state(gstore, rid) == "source changed"
    result = gstore.recite(rid, "goals.md", dict(LABEL))
    assert result["id"] == rid
    assert _state(gstore, rid) == "verified"
    # The answer still comes from the whole row, read live.
    entry = recall(gstore, "followers", resolve_pointers=True).entries[0]
    assert entry["id"] == rid and "10,557" in entry["resolved"]["text"]
    # Another new count no longer marks it.
    commit_files(goals, {"goals.md": GOALS.replace("10,470 |", "10,470 | 10,557 | 10,600 |")})
    assert _state(gstore, rid) == "verified"


def test_a_changed_narrowed_span_is_still_caught(gstore, goals):
    rid = _pointer(gstore)
    gstore.recite(rid, "goals.md", dict(LABEL))
    commit_files(goals, {"goals.md": GOALS.replace("| Followers | 14,000 |", "| Followers | 16,000 |")})
    assert _state(gstore, rid) != "verified"


def test_the_recite_is_one_kernel_commit_with_its_receipt_and_doctor_is_quiet(gstore, goals):
    rid = _pointer(gstore)
    _grow(goals)
    before = (gstore.root / "records" / (rid + ".md")).read_text(encoding="utf-8")
    gstore.recite(rid, "goals.md", dict(LABEL))
    after = (gstore.root / "records" / (rid + ".md")).read_text(encoding="utf-8")
    assert before.split("claim:")[1].split("\n")[0] == after.split("claim:")[1].split("\n")[0]
    assert "next_review" in after and before.count("next_review") == after.count("next_review")
    subject = git(gstore.root, "log", "-1", "--format=%s").strip()
    assert subject == "tendmem recite: %s" % rid
    changed = git(gstore.root, "show", "--name-only", "--format=", "HEAD").split()
    assert ("records/%s.md" % rid) in changed and len(changed) == 2
    receipt = json.loads((gstore.root / [c for c in changed if c.startswith("receipts/")][0]).read_text("utf-8"))
    assert receipt["kind"] == "recite" and receipt["tier"] == 0 and receipt["by"] == "kernel"
    report = gstore.doctor()
    assert not [e for e in report.errors if "receipt" in e or rid in e]


def test_a_value_record_is_refused(gstore):
    rid = gstore.capture(selected_input(
        subject="metrics/followers-target", claim="The followers target is 14,000.",
        sources=[SourceInput(ref="goals.md", select=dict(ROW))],
        invalidated_if=[{"kind": "event", "detail": "The target moves."}])).id
    with pytest.raises(StoreError, match="only a pointer record"):
        gstore.recite(rid, "goals.md", dict(LABEL))


@pytest.mark.parametrize("selector, message", [
    (dict(ROW), "unchanged"),
    ({"kind": "regex", "pattern": r"(\| Followers \| 14,000 \| 10,378 \| 10,470 \|)"}, "strictly smaller|inside"),
    ({"kind": "regex", "pattern": r"(\| Subscribers \| 5,000 \|)"}, "inside"),
    ({"kind": "regex", "pattern": r"(\| Followers \| 14,000 \|[^\n]*\n\| Subscribers)"}, "one line"),
    ({"kind": "regex", "pattern": r"(nothing here)"}, "exactly once"),
])
def test_a_span_that_is_not_a_strict_part_of_the_old_one_is_refused(gstore, selector, message):
    rid = _pointer(gstore)
    with pytest.raises(StoreError, match=message):
        gstore.recite(rid, "goals.md", selector)


def test_a_span_whose_text_repeats_elsewhere_is_refused(gstore):
    rid = _pointer(gstore)
    with pytest.raises(StoreError, match="more than once"):
        gstore.recite(rid, "goals.md", {"kind": "regex", "pattern": r"Followers \| 14,000 (\|) 10,378"})


def test_another_locator_is_refused(gstore):
    rid = _pointer(gstore)
    with pytest.raises(StoreError, match="pointer's own locator"):
        gstore.recite(rid, "other.md", dict(LABEL))


@pytest.mark.parametrize("over, message", [
    ({"consequence": "high"}, "high-consequence"),
])
def test_tier_two_records_stay_with_review(gstore, over, message):
    rid = _pointer(gstore, **over)
    with pytest.raises(StoreError, match=message):
        gstore.recite(rid, "goals.md", dict(LABEL))


def test_a_refused_recite_writes_and_commits_nothing(gstore, goals):
    rid = _pointer(gstore)
    _grow(goals)
    head = git(gstore.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError):
        gstore.recite(rid, "goals.md", {"kind": "regex", "pattern": r"(\| Subscribers \| 5,000 \|)"})
    assert git(gstore.root, "rev-parse", "HEAD") == head
    assert git(gstore.root, "status", "--porcelain", "--untracked-files=all") == ""


def test_the_cli_recites(gstore, goals, capsys):
    rid = _pointer(gstore)
    _grow(goals)
    assert main(["--store", str(gstore.root), "recite", rid, "--source", "goals.md",
                 "--select", json.dumps(LABEL)]) == 0
    assert "re-cited %s" % rid in capsys.readouterr().out
    assert main(["--store", str(gstore.root), "recite", rid, "--source", "goals.md",
                 "--select", "not json"]) == 1


# ------------------------------------------------------------ review findings


def test_overlapping_text_cannot_stretch_past_the_old_span(tmp_path, clock):
    repo = make_repo(tmp_path / "ov", {"f.md": "start\n| baaaa |\nend\n"})
    store = store_on(tmp_path, clock, repo)
    sel = {"kind": "regex", "pattern": r"(baaa)a"}
    rid = store.capture(selected_input(
        mode="pointer", subject="t/overlap", claim="Read the baaaa cell in f.md.",
        sources=[SourceInput(ref="f.md", select=dict(sel))], pointer={"ref": "f.md", "select": dict(sel)},
        invalidated_if=[{"kind": "event", "detail": "x"}])).id
    with pytest.raises(StoreError, match="more than once|inside"):
        store.recite(rid, "f.md", {"kind": "regex", "pattern": r"ba(aaa)"})


def test_a_row_moved_elsewhere_is_not_the_same_place(gstore, goals):
    rid = _pointer(gstore)
    moved = GOALS.replace("| Followers | 14,000 | 10,378 | 10,470 |\n", "") + \
        "\n## Archived\n\n| Followers | 14,000 | 10,378 | 10,470 | 10,557 |\n"
    commit_files(goals, {"goals.md": moved})
    with pytest.raises(StoreError, match="moved or was replaced"):
        gstore.recite(rid, "goals.md", dict(LABEL))


def test_a_citation_never_committed_cannot_be_tied_to_history(tmp_path, clock, goals):
    from conftest import write_files

    # The cited row as captured exists only in the working tree.
    write_files(goals, {"goals.md": GOALS.replace("10,470 |", "10,470 | 10,500 |")})
    store = store_on(tmp_path, clock, goals)
    rid = _pointer(store)
    with pytest.raises(StoreError, match="not in the last"):
        store.recite(rid, "goals.md", dict(LABEL))


def test_the_new_span_must_have_been_part_of_the_cited_text(gstore, goals):
    rid = _pointer(gstore)
    # The row gains a new label cell at its start; the narrowed span covers
    # text that was never cited.
    commit_files(goals, {"goals.md": GOALS.replace("| Followers | 14,000 |", "| Followers | 14,000 | new |")})
    with pytest.raises(StoreError, match="not part of the text"):
        gstore.recite(rid, "goals.md", {"kind": "regex", "pattern": r"(\| Followers \| 14,000 \| new \|)"})


def test_a_span_inside_the_old_one_but_outside_the_pointer_is_refused(gstore):
    rid = _pointer(gstore, pointer={"ref": "goals.md", "select": {"kind": "regex",
                                                                    "pattern": r"(\| 10,378 \| 10,470 \|)"}})
    with pytest.raises(StoreError, match="inside"):
        gstore.recite(rid, "goals.md", dict(LABEL))


def _target(**over):
    record = {"mode": "pointer", "type": "semantic", "scope": {"level": "private", "name": "owner"},
              "review": {"consequence": "low"}, "pointer": {"ref": "goals.md", "select": dict(ROW)},
              "sources": [{"ref": "goals.md", "select": dict(ROW), "sha256": "0" * 64,
                           "authority": "agent_report"}]}
    record.update(over)
    return record


@pytest.mark.parametrize("over, selector, message", [
    ({"type": "procedural"}, LABEL, "rule or a hot set"),
    ({"retrieval": {"hot": True}}, LABEL, "rule or a hot set"),
    ({"scope": {"level": "shared", "name": "team"}}, LABEL, "shared or high-consequence"),
    ({"review": {"consequence": "high"}}, LABEL, "shared or high-consequence"),
    ({"mode": "value"}, LABEL, "only a pointer record"),
    ({"sources": [{"ref": "goals.md", "select": dict(ROW), "sha256": "0" * 64, "quote": "q"}]}, LABEL,
     "stored quote"),
    ({"sources": [{"ref": "goals.md", "select": dict(ROW)}]}, LABEL, "no selector and stored digest"),
    ({"sources": []}, LABEL, "exactly one source"),
    ({"sources": [{"ref": "goals.md", "select": dict(ROW), "sha256": "0" * 64}] * 2}, LABEL, "exactly one source"),
    ({"sources": [{"ref": "goals.md", "select": dict(ROW), "sha256": "0" * 64, "authority": "system_of_record"}]},
     LABEL, "above agent_report"),
    ({"sources": [{"ref": "goals.md", "select": dict(ROW), "sha256": "0" * 64,
                   "authority": "principal_statement"}]}, LABEL, "above agent_report"),
    ({}, {"kind": "regex"}, "cannot run"),
    ({}, "not a mapping", "must be a mapping"),
])
def test_every_refusal_before_a_read(over, selector, message):
    from tendmemory.store import _recite_target_problem

    assert message in _recite_target_problem(_target(**over), "goals.md", selector)
    assert _recite_target_problem(_target(), "goals.md", dict(LABEL)) is None
    assert "locator" in _recite_target_problem(_target(), "../goals.md", dict(LABEL))


def test_a_source_root_that_holds_repositories(tmp_path, clock):
    holder = tmp_path / "sources"
    repo = make_repo(holder / "team" / "metrics", {"goals.md": GOALS})
    store = store_on(tmp_path, clock, holder)
    ref = "team/metrics/goals.md"
    rid = store.capture(selected_input(
        mode="pointer", subject="metrics/followers", claim="Read the Followers row in goals.md.",
        sources=[SourceInput(ref=ref, select=dict(ROW))], pointer={"ref": ref, "select": dict(ROW)},
        invalidated_if=[{"kind": "event", "detail": "x"}])).id
    commit_files(repo, {"goals.md": GOALS.replace("10,470 |", "10,470 | 10,557 |")})
    assert store.recite(rid, ref, dict(LABEL))["id"] == rid
    assert _state(store, rid) == "verified"


def test_a_crlf_checkout_of_an_lf_history_is_the_same_text(gstore, goals):
    rid = _pointer(gstore)
    grown = GOALS.replace("10,470 |", "10,470 | 10,557 |").replace("\n", "\r\n")
    (goals / "goals.md").write_bytes(grown.encode("utf-8"))
    assert gstore.recite(rid, "goals.md", dict(LABEL))["id"] == rid


def test_context_outside_the_span_is_not_checked_when_the_row_grows(gstore, goals):
    # Decision 52's boundary: the digest never covered the line above the
    # row, so a re-cite does not either. Without the new cell this record
    # would read verified with no re-cite at all.
    rid = _pointer(gstore)
    archived = GOALS.replace("|---|---|---|---|\n| Followers | 14,000 | 10,378 | 10,470 |",
                             "## Archived\n| Followers | 14,000 | 10,378 | 10,470 | 10,557 |")
    commit_files(goals, {"goals.md": archived})
    assert gstore.recite(rid, "goals.md", dict(LABEL))["id"] == rid


def test_a_row_moved_then_grown_can_be_recited(gstore, goals):
    rid = _pointer(gstore)
    moved = GOALS.replace("| Followers | 14,000 | 10,378 | 10,470 |\n", "") + \
        "\n## Archived\n\n| Followers | 14,000 | 10,378 | 10,470 |\n"
    commit_files(goals, {"goals.md": moved})
    assert _state(gstore, rid) == "verified"
    commit_files(goals, {"goals.md": moved.replace("10,470 |", "10,470 | 10,557 |")})
    assert _state(gstore, rid) == "source changed"
    assert gstore.recite(rid, "goals.md", dict(LABEL))["id"] == rid
    assert _state(gstore, rid) == "verified"


def test_a_new_span_across_lines_is_refused(tmp_path, clock):
    text = "# Goals\n\nFollowers\n14,000\nnotes\n"
    repo = make_repo(tmp_path / "ml", {"f.md": text})
    store = store_on(tmp_path, clock, repo)
    sel = {"kind": "regex", "pattern": r"(Followers\n14,000\nnotes)"}
    rid = store.capture(selected_input(
        mode="pointer", subject="t/multi", claim="Read the Followers block in f.md.",
        sources=[SourceInput(ref="f.md", select=dict(sel))], pointer={"ref": "f.md", "select": dict(sel)},
        invalidated_if=[{"kind": "event", "detail": "x"}])).id
    with pytest.raises(StoreError, match="one line"):
        store.recite(rid, "f.md", {"kind": "regex", "pattern": r"(Followers\n14,000)"})


def test_neighbouring_rows_that_grow_with_it_are_the_same_place(gstore, goals):
    rid = _pointer(gstore)
    commit_files(goals, {"goals.md": GOALS.replace("10,470 |", "10,470 | 10,557 |")
                         .replace("3,150 |", "3,150 | 3,200 |").replace("| Feb |", "| Feb | Mar |")
                         .replace("|---|---|---|---|", "|---|---|---|---|---|")})
    assert gstore.recite(rid, "goals.md", dict(LABEL))["id"] == rid


def test_a_source_outside_git_is_refused(tmp_path, clock):
    from conftest import write_files

    plain = tmp_path / "plain"
    write_files(plain, {"goals.md": GOALS})
    store = store_on(tmp_path, clock, plain)
    rid = _pointer(store)
    write_files(plain, {"goals.md": GOALS.replace("10,470 |", "10,470 | 10,557 |")})
    with pytest.raises(StoreError, match="not in a git repository"):
        store.recite(rid, "goals.md", dict(LABEL))


def test_a_missing_source_is_refused(gstore, goals):
    rid = _pointer(gstore)
    git(goals, "rm", "-q", "goals.md")
    git(goals, "commit", "-q", "-m", "drop")
    with pytest.raises(StoreError):
        gstore.recite(rid, "goals.md", dict(LABEL))



def test_context_changes_around_an_unchanged_span_already_read_verified(gstore, goals):
    # The boundary of decision 52: a re-cite never verifies more than the
    # stored digest already does. A row moved unchanged under a new heading,
    # or a heading written above it, still matches the stored digest, so the
    # record reads verified with no re-cite; narrowing it adds nothing.
    rid = _pointer(gstore)
    moved = GOALS.replace("| Followers | 14,000 | 10,378 | 10,470 |\n", "") + \
        "\n## Archived\n\n| Followers | 14,000 | 10,378 | 10,470 |\n"
    commit_files(goals, {"goals.md": moved})
    assert _state(gstore, rid) == "verified"


@pytest.mark.parametrize("kind", ["value", "high"])
def test_refusals_come_before_any_source_read(gstore, monkeypatch, kind):
    from tendmemory import reader

    if kind == "value":
        rid = gstore.capture(selected_input(
            subject="metrics/followers-target", claim="The followers target is 14,000.",
            sources=[SourceInput(ref="goals.md", select=dict(ROW))],
            invalidated_if=[{"kind": "event", "detail": "The target moves."}])).id
    else:
        rid = _pointer(gstore, consequence="high")

    def no_read(*a, **k):
        raise AssertionError("the source was read before a refusal")

    monkeypatch.setattr(reader.SourceRoot, "read", no_read)
    monkeypatch.setattr(reader.SourceRoot, "read_at", no_read)
    with pytest.raises(StoreError):
        gstore.recite(rid, "goals.md", dict(LABEL))


def test_only_the_cited_source_select_digest_and_time_change(gstore, goals):
    import copy

    from tendmemory.store import read_text, split_record_file

    rid = _pointer(gstore)
    _grow(goals)
    path = gstore.root / "records" / (rid + ".md")
    before, body_before = split_record_file(read_text(path))
    gstore.recite(rid, "goals.md", dict(LABEL))
    after, body_after = split_record_file(read_text(path))
    assert body_before == body_after
    expected = copy.deepcopy(before)
    [source] = expected["sources"]
    [new] = after["sources"]
    assert new["select"] == LABEL and new["sha256"] != source["sha256"]
    source.update(select=new["select"], sha256=new["sha256"], observed_at=new["observed_at"])
    assert after == expected


def test_a_cache_that_cannot_be_saved_does_not_fail_a_committed_recite(gstore, goals, monkeypatch):
    from tendmemory import checks as checks_module

    rid = _pointer(gstore)
    _grow(goals)

    def full(self, *a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(checks_module.ChecksFile, "save", full)
    assert gstore.recite(rid, "goals.md", dict(LABEL))["id"] == rid
    assert git(gstore.root, "log", "-1", "--format=%s").strip() == "tendmem recite: %s" % rid


@pytest.mark.parametrize("over, message", [
    # A rule or a shared record needs a person's confirmation at capture;
    # test_every_refusal_before_a_read covers those categories.
    ({"hot": True}, "rule or a hot set"),
    ({"consequence": "high"}, "shared or high-consequence"),
    ({"sources": [SourceInput(ref="goals.md", select=dict(ROW),
                              quote="| Followers | 14,000 | 10,378 | 10,470 |")]}, "stored quote"),
])
def test_each_protected_category_is_refused_by_recite_before_a_read(gstore, goals, monkeypatch, over, message):
    from tendmemory import reader

    rid = _pointer(gstore, **over)
    _grow(goals)
    head = git(gstore.root, "rev-parse", "HEAD").strip()
    path = gstore.root / "records" / (rid + ".md")
    before = path.read_bytes()

    def no_read(*a, **k):
        raise AssertionError("the source was read before a refusal")

    monkeypatch.setattr(reader.SourceRoot, "read", no_read)
    monkeypatch.setattr(reader.SourceRoot, "read_at", no_read)
    monkeypatch.setattr(reader, "read_at", no_read)
    with pytest.raises(StoreError, match=message):
        gstore.recite(rid, "goals.md", dict(LABEL))
    assert path.read_bytes() == before and git(gstore.root, "rev-parse", "HEAD").strip() == head


def test_a_file_in_a_subdirectory_of_one_repository(tmp_path, clock):
    repo = make_repo(tmp_path / "mono", {"analytics/goals.md": GOALS, "README.md": "x\n"})
    store = store_on(tmp_path, clock, repo)
    ref = "analytics/goals.md"
    rid = store.capture(selected_input(
        mode="pointer", subject="metrics/followers", claim="Read the Followers row in analytics/goals.md.",
        sources=[SourceInput(ref=ref, select=dict(ROW))], pointer={"ref": ref, "select": dict(ROW)},
        invalidated_if=[{"kind": "event", "detail": "x"}])).id
    commit_files(repo, {"analytics/goals.md": GOALS.replace("10,470 |", "10,470 | 10,557 |")})
    assert store.recite(rid, ref, dict(LABEL))["id"] == rid
    assert _state(store, rid) == "verified"


def test_thousands_of_repeated_lines_do_not_stall_a_recite(tmp_path, clock):
    import time

    pad = "\n" * 40000
    text = "# Goals\n" + pad + GOALS.split("# Goals\n", 1)[1] + pad
    repo = make_repo(tmp_path / "pad", {"goals.md": text})
    store = store_on(tmp_path, clock, repo)
    rid = _pointer(store)
    commit_files(repo, {"goals.md": ("-\n" * 40000) + text.replace("10,470 |", "10,470 | 10,557 |")})
    started = time.monotonic()
    # Lines inserted above the row shift it; the diff still carries it.
    assert store.recite(rid, "goals.md", dict(LABEL))["id"] == rid
    assert time.monotonic() - started < 30


def test_a_pointer_that_now_selects_another_part_of_the_row_is_not_followed(tmp_path, clock):
    text = "# Picks\n\n| pick | selected: Alice | alternative: Bob |\n"
    repo = make_repo(tmp_path / "swap", {"f.md": text})
    store = store_on(tmp_path, clock, repo)
    row = {"kind": "regex", "pattern": r"(\| pick \|[^\n]*)"}
    who = {"kind": "regex", "pattern": r"\| selected: (\w+)"}
    rid = store.capture(selected_input(
        mode="pointer", subject="t/pick", claim="Read who is selected in f.md.",
        sources=[SourceInput(ref="f.md", select=dict(row))], pointer={"ref": "f.md", "select": dict(who)},
        invalidated_if=[{"kind": "event", "detail": "x"}])).id
    commit_files(repo, {"f.md": "# Picks\n\n| pick | alternative: Alice | selected: Bob | alternative: Carol |\n"})
    with pytest.raises(StoreError, match="inside what the pointer selected"):
        store.recite(rid, "f.md", {"kind": "regex", "pattern": r"\| selected: (Bob)"})


def test_a_narrow_citation_captured_directly_detaches_the_same_way(gstore, goals):
    # Decision 52's boundary: after a re-cite the record is checked like one
    # an agent captured with that narrower source and no review. Such a
    # record also reads verified when its narrowed text later appears in
    # another row, so a re-cite reaches nothing an unreviewed capture cannot.
    narrow = {"kind": "regex", "pattern": r"(\| Followers \| 14,000 \|)"}
    rid = gstore.capture(selected_input(
        mode="pointer", subject="metrics/followers", claim="Read the Followers row in goals.md.",
        sources=[SourceInput(ref="goals.md", select=dict(narrow))], pointer={"ref": "goals.md", "select": dict(ROW)},
        invalidated_if=[{"kind": "event", "detail": "x"}])).id
    commit_files(goals, {"goals.md": GOALS.replace(
        "| Followers | 14,000 | 10,378 | 10,470 |",
        "| Followers | 16,000 | 10,378 | 10,470 |\n| Old | Followers | 14,000 |")})
    assert _state(gstore, rid) == "verified"


def test_a_file_name_with_pattern_characters_is_read_as_a_path(tmp_path, clock, monkeypatch):
    from tendmemory import store as store_module

    monkeypatch.setattr(store_module, "RECITE_HISTORY", 3)
    repo = make_repo(tmp_path / "lit", {"report[1].md": GOALS, "report1.md": "a\n"})
    store = store_on(tmp_path, clock, repo)
    ref = "report[1].md"
    rid = store.capture(selected_input(
        mode="pointer", subject="metrics/followers", claim="Read the Followers row in report[1].md.",
        sources=[SourceInput(ref=ref, select=dict(ROW))], pointer={"ref": ref, "select": dict(ROW)},
        invalidated_if=[{"kind": "event", "detail": "x"}])).id
    commit_files(repo, {"report[1].md": GOALS.replace("10,470 |", "10,470 | 10,557 |")})
    for n in range(5):
        commit_files(repo, {"report1.md": "a\n" * (n + 2)})
    assert store.recite(rid, ref, dict(LABEL))["id"] == rid


def test_rows_swapped_around_a_grown_row_go_to_review(gstore, goals):
    # The rows around the cited one were never part of its span, so no rule
    # protects them; but when they swap in the same change that grows the
    # row, the line diff no longer pairs the row with itself, and the
    # re-cite is refused, the cautious side.
    rid = _pointer(gstore)
    lines = GOALS.split("\n")
    header, subscribers = lines.index("| Metric | Target | Jan | Feb |"), lines.index(
        "| Subscribers | 5,000 | 3,100 | 3,150 |")
    followers = lines.index("| Followers | 14,000 | 10,378 | 10,470 |")
    lines[header], lines[subscribers] = lines[subscribers], lines[header]
    lines[followers] = lines[followers] + " 10,557 |"
    swapped = "\n".join(lines)
    assert swapped.split("\n")[header].startswith("| Subscribers") and swapped.split("\n")[followers].startswith(
        "| Followers")
    commit_files(goals, {"goals.md": swapped})
    with pytest.raises(StoreError, match="moved or was replaced"):
        gstore.recite(rid, "goals.md", dict(LABEL))


def test_selecting_all_of_the_first_cited_row_inside_a_grown_one_is_refused(gstore, goals):
    rid = _pointer(gstore)
    _grow(goals)
    with pytest.raises(StoreError, match="smaller than the text the record first cited"):
        gstore.recite(rid, "goals.md", {"kind": "regex", "pattern": r"(\| Followers \| 14,000 \| 10,378 \| 10,470 \|) "})
