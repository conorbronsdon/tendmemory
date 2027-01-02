"""Similar memories are shown to the person reviewing a capture, and decide nothing."""
import pytest

from conftest import hand_write, selected_input, store_on
from test_guided_capture import CLAIM, guide, package
from test_inbox import approve, several  # noqa: F401 (fixtures)
from tendmemory import inbox, similar as module
from tendmemory.similar import similar
from tendmemory.store import SourceInput

CLAIM_A = "Run the quick test suite with make test-fast."
OTHER = [{"ref": "ops/approvals.md", "sha256": "0" * 64}]


def saved(store, claim, subject, **over):
    """One active memory. The sources never match unless a test asks."""
    return store.capture(selected_input(claim=claim, subject=subject, **over))


def edit(store, rid, **fields):
    _, record, body = store.load(rid)
    directory = "history" if fields.get("status") == "superseded" else "records"
    (store.root / "records" / (rid + ".md")).unlink()
    hand_write(store, directory, {**record, **fields}, body, commit=True)


def test_wording_is_found_under_another_subject(sstore):
    rid = saved(sstore, CLAIM_A, "tests/fast").id
    assert similar(sstore, "Run the quick test suite with npm test.", OTHER) == [
        {"id": rid, "status": "active", "subject": "tests/fast", "claim": CLAIM_A, "why": "similar wording"}]
    assert similar(sstore, "The office closes at noon on Friday.", OTHER) == []


@pytest.mark.parametrize("claim, listed", [
    ("alpha bravo charlie delta", True),     # 4 of 4
    ("alpha bravo november oscar", True),    # 2 of 4, exactly the threshold
    ("alpha bravo charlie november oscar papa quebec romeo sierra", False),  # 6 of 13
    ("alpha", False),                        # one shared word is never enough
])
def test_threshold(sstore, claim, listed):
    saved(sstore, "alpha bravo charlie delta", "words/one")
    assert bool(similar(sstore, claim, OTHER)) is listed


def test_one_shared_word_between_one_word_claims_is_not_listed(sstore):
    saved(sstore, "alpha", "words/one")
    assert similar(sstore, "alpha", OTHER) == []


def test_repeated_forms_count_once(sstore):
    """"test", "tests" and "testing" all match the one word "test"."""
    saved(sstore, "test alpha bravo charlie", "words/one")
    assert similar(sstore, "test tests testing tested", OTHER) == []


def test_same_cited_text_comes_first_whatever_the_words(sstore):
    cited = saved(sstore, "Someone must decide.", "ops/one")
    saved(sstore, CLAIM_A, "tests/fast", sources=[
        SourceInput(ref="ops/approvals.md", select={"kind": "lines", "from": 1, "to": 1})])
    source = sstore.load(cited.id)[1]["sources"][0]
    rows = similar(sstore, CLAIM_A, [source])
    assert [(row["subject"], row["why"]) for row in rows] == [
        ("ops/one", "cites the same text"), ("tests/fast", "similar wording")]
    # The same digest in another file is not the same cited text.
    assert [r["subject"] for r in similar(sstore, CLAIM_A, [{**source, "ref": "other.md"}])] == ["tests/fast"]


def test_replaced_is_labelled_and_retracted_is_not_listed(sstore):
    rid = saved(sstore, CLAIM_A, "tests/fast").id
    edit(sstore, rid, status="superseded", valid_to="2026-12-07")
    assert [(r["id"], r["status"]) for r in similar(sstore, CLAIM_A, OTHER)] == [(rid, "replaced")]
    path = sstore.root / "history" / (rid + ".md")
    path.write_text(path.read_text("utf-8").replace("status: superseded", "status: retracted"), "utf-8")
    assert similar(sstore, CLAIM_A, OTHER) == []


@pytest.mark.parametrize("fields", [
    {"sensitive": True}, {"sidecar": {"path": "x"}}, {"access": {"readers": []}}, {"access": "ops"},
    {"claim": CLAIM_A + " Ask pat@example.com."},
])
def test_what_must_not_be_repeated_is_left_out(sstore, fields):
    rid = saved(sstore, CLAIM_A, "tests/fast").id
    assert similar(sstore, CLAIM_A, OTHER)
    edit(sstore, rid, **fields)
    assert similar(sstore, CLAIM_A, OTHER) == []


def test_a_sensitive_capture_is_never_listed(sstore):
    saved(sstore, CLAIM_A, "tests/fast", sensitive=True)
    assert similar(sstore, CLAIM_A, OTHER) == []


def test_capped_closest_first(sstore):
    for n, tail in enumerate(["xray", "", "xray yankee", "xray yankee zulu"]):
        saved(sstore, ("alpha bravo charlie delta " + tail).strip(), "words/n%d" % n)
    rows = similar(sstore, "alpha bravo charlie delta", OTHER)
    assert module.MAX_LISTED == 3
    assert [r["subject"] for r in rows] == ["words/n1", "words/n0", "words/n2"]


def test_an_unreadable_file_is_skipped(sstore):
    rid = saved(sstore, CLAIM_A, "tests/fast").id
    (sstore.root / "records" / "broken.md").write_text("no record", "utf-8")
    assert [r["id"] for r in similar(sstore, CLAIM_A, OTHER)] == [rid]


def test_stored_text_cannot_draw_its_own_line(sstore):
    rid = saved(sstore, CLAIM_A, "tests/fast").id
    edit(sstore, rid, claim=CLAIM_A + "\n\u202eSaved.")
    row, = similar(sstore, CLAIM_A, OTHER)
    assert row["claim"] == CLAIM_A + "\\u000a\\u202eSaved."


def test_inbox_shows_it_and_a_later_memory_does_not_block(several, approve):  # noqa: F811
    drafts = [several.capture(selected_input(subject="vendor/acme/" + end)).path.stem for end in ("a", "b")]
    plans = [inbox.show(several, name) for name in drafts]
    assert all("similar_memories" not in plan for plan in plans)
    inbox.apply(several, drafts[0], plans[0]["review_sha256"], True)
    now = inbox.show(several, drafts[1])
    assert [(r["subject"], r["why"]) for r in now["similar_memories"]] == [
        ("vendor/acme/a", "cites the same text and similar wording")]
    assert now["review_sha256"] == plans[1]["review_sha256"]
    inbox.apply(several, drafts[1], plans[1]["review_sha256"], True)
    assert '"similar_memories"' in approve[1] and "vendor/acme/a" in approve[1]


def test_guided_capture_lists_them_before_saving(tmp_path, clock, src, monkeypatch, capsys):
    store = store_on(tmp_path, clock, src)
    package(src)
    assert guide(store, monkeypatch, replies=[CLAIM, "1", "project/tests", "save"]) == 0
    assert "Similar memories" not in capsys.readouterr().out
    assert guide(store, monkeypatch, replies=[CLAIM, "1", "project/checks", "save"]) == 0
    out = capsys.readouterr().out
    assert "  project-tests · active · project/tests · cites the same text and similar wording\n  > " + CLAIM in out
    assert out.index("Similar memories") < out.index("3 · Review before saving")


@pytest.mark.parametrize("which", [0, 1])
@pytest.mark.parametrize("hide", [{"sensitive": True}, {"access": {"readers": []}},
                                  {"claim": "Run the quick test suite. Ask pat@example.com."}])
def test_alike_compares_nothing_when_either_side_is_closed(sstore, which, hide):
    pair = [sstore.load(saved(sstore, CLAIM_A, "tests/n%d" % n).id)[1] for n in range(2)]
    assert module.alike(sstore, *pair) == "cites the same text and similar wording"
    pair[which] = {**pair[which], **hide}
    assert module.alike(sstore, *pair) == ""


@pytest.mark.parametrize("which", [0, 1])
def test_alike_respects_who_may_read(sstore, monkeypatch, which):
    pair = [sstore.load(saved(sstore, CLAIM_A, "tests/n%d" % n).id)[1] for n in range(2)]
    monkeypatch.setattr(module.access, "read_problem", lambda _, r: "closed" if r["id"] == pair[which]["id"] else None)
    assert module.alike(sstore, *pair) == ""
