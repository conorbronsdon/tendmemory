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
    ({"kind": "regex", "pattern": r"(\| Followers \| 14,000 \|[^\n]*\n\| Subscribers)"}, "smaller|inside"),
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
