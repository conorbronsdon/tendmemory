"""Repairing the source of a file that moved, and a replaced claim coming back."""
import pytest

from conftest import ACME_ROW, REGISTER, basic_input, selected_input, store_on, write_files
from tendmemory import curate, inbox, review
from tendmemory.proposals import load_run, record_digest
from tendmemory.recall import recall
from tendmemory.review_html import _after
from test_apply import APPROVED, at_terminal, item_ids, mstore, supersede_run  # noqa: F401


# ------------------------------------------------------------ a moved file


def move(store, src, text=REGISTER, keep_old=False, names=("ops/register.md",), **over):
    rid = store.capture(selected_input(**over)).id
    if not keep_old:
        (src / "ops/approvals.md").unlink()
    write_files(src, dict.fromkeys(names, text))
    run = curate.curate(store, "rot", proposals=[{
        "action": "amend", "target": rid, "base_sha256": record_digest(store, rid),
        "evidence": [{"ref": name, "select": dict(ACME_ROW)} for name in names]}]).run
    [aid] = item_ids(store, run, "amend")
    return rid, run, aid


def accept(store, run, aid):
    out = review.decide(store, run, accept=[aid], confirm_as_person=True)
    assert review.apply(store, run, out["review_sha256"]).applied == [aid]


def test_an_amend_replaces_the_path_of_a_moved_file(mstore, src, at_terminal):
    rid, run, aid = move(mstore, src, invalidated_if=[{"kind": "source_changed", "detail": "The row changes."}])
    item = next(i for i in load_run(mstore, run)["items"] if i["id"] == aid)
    assert item["moves"] == [["ops/approvals.md", "ops/register.md"]]
    preview = _after(item, {rid: mstore.load(rid)[1]})
    assert "ops/approvals.md" in preview and "ops/register.md" in preview
    assert "ops/approvals.md is gone, so ops/register.md replaces it" in review.show(mstore, run)
    accept(mstore, run, aid)
    record = mstore.load(rid)[1]
    assert [s["ref"] for s in record["sources"]] == ["ops/register.md"]
    assert record["invalidated_if"][0]["ref"] == "ops/register.md"
    assert recall(mstore, "acme").entries[0]["read_state"] == "verified"


@pytest.mark.parametrize("change", [{"text": APPROVED}, {"keep_old": True}])
def test_other_text_or_a_file_still_there_adds_a_source(mstore, src, at_terminal, change):
    rid, run, aid = move(mstore, src, **change)
    assert "is gone" not in review.show(mstore, run)
    accept(mstore, run, aid)
    assert [s["ref"] for s in mstore.load(rid)[1]["sources"]] == ["ops/approvals.md", "ops/register.md"]


def test_a_file_deleted_after_review_is_not_replaced(mstore, src, at_terminal):
    rid, run, aid = move(mstore, src, keep_old=True)
    out = review.decide(mstore, run, accept=[aid], confirm_as_person=True)
    (src / "ops/approvals.md").unlink()
    assert review.apply(mstore, run, out["review_sha256"]).applied == [aid]
    assert [s["ref"] for s in mstore.load(rid)[1]["sources"]] == ["ops/approvals.md", "ops/register.md"]


def test_a_file_that_came_back_after_review_refuses_the_replacement(mstore, src, at_terminal):
    rid, run, aid = move(mstore, src)
    out = review.decide(mstore, run, accept=[aid], confirm_as_person=True)
    write_files(src, {"ops/approvals.md": REGISTER})
    result = review.apply(mstore, run, out["review_sha256"])
    assert not result.applied and "is back" in result.refused[0]["reasons"][0]
    assert [s["ref"] for s in mstore.load(rid)[1]["sources"]] == ["ops/approvals.md"]


def test_one_old_file_is_replaced_once(mstore, src, at_terminal):
    rid, run, aid = move(mstore, src, names=("ops/register.md", "ops/copy.md"))
    shown = review.show(mstore, run)
    assert shown.count("is gone") == 1 and "so ops/register.md replaces it" in shown
    accept(mstore, run, aid)
    assert [s["ref"] for s in mstore.load(rid)[1]["sources"]] == ["ops/register.md", "ops/copy.md"]


def test_a_runtime_cannot_name_the_replacement_itself(mstore, src):
    rid = mstore.capture(selected_input()).id
    write_files(src, {"ops/register.md": REGISTER})
    result = curate.curate(mstore, "rot", proposals=[{
        "action": "amend", "target": rid, "base_sha256": record_digest(mstore, rid),
        "moves": [["ops/approvals.md", "ops/register.md"]],
        "evidence": [{"ref": "ops/register.md", "select": dict(ACME_ROW)}]}])
    assert result.rejected and not any(i["action"] == "amend" for i in result.items)


# ------------------------------------------------------------ a replaced claim returns


def replaced(store, src):
    rid, run = supersede_run(store, src)
    claim = store.load(rid)[1]["claim"]
    accept(store, run, item_ids(store, run, "supersede")[0])
    return rid, store.get(rid).id, claim


def test_a_replaced_claim_is_captured_with_a_warning(mstore, src, at_terminal):
    old, new, claim = replaced(mstore, src)
    again = mstore.capture(basic_input(subject="vendor/other", claim="  " + claim.upper()))
    [note] = [w for w in again.warnings if "replaced record" in w]
    assert old in note and new in note and mstore.get(again.id).record
    fresh = mstore.capture(basic_input(subject="vendor/third", claim="Something else entirely."))
    assert not any("replaced record" in w for w in fresh.warnings)


def test_an_inbox_reviewer_sees_the_warning(tmp_path, clock, src, at_terminal):
    store = store_on(tmp_path, clock, src, "minimal", writers="several")
    draft = store.capture(selected_input()).path.stem
    assert "warning" not in inbox.show(store, draft)
    store.superseded_claim_note = lambda claim: "a replaced record held this claim"
    assert inbox.show(store, draft)["warning"] == "a replaced record held this claim"
