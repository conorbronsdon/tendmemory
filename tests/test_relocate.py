"""The rot curator finds cited text that moved and proposes the repair (issue 171)."""
import pytest

from conftest import ACME_ROW, REGISTER, basic_input, commit_files, git, selected_input, store_on, write_files
from tendmemory import curate, relocate, review, review_html
from tendmemory.recall import recall
from tendmemory.sdk import SourceInput
from test_apply import at_terminal  # noqa: F401 - fixture

@pytest.fixture
def standard(tmp_path, clock, src):
    return store_on(tmp_path, clock, src, "standard")


GUIDE = "# Guide\n\n## Deploy\n\nRun make ship.\nThen wait.\n\n## Test\n\nRun make test.\n"


def cite(store, *selects, ref="guide.md", **over):
    return store.capture(basic_input(claim="Ship with make.", sources=[
        SourceInput(ref=ref, select=dict(s)) for s in selects], **over)).id


def heading(name):
    return {"kind": "heading", "heading": name}


def rot(store):
    return curate.curate(store, "rot")


def accept(store, run, item):
    out = review.decide(store, run, accept=[item["id"]], confirm_as_person=True)
    assert review.apply(store, run, out["review_sha256"]).applied == [item["id"]]


@pytest.mark.parametrize("select,text,now", [
    (heading("Deploy"), GUIDE.replace("## Deploy", "### Ship it"), heading("### Ship it")),
    ({"kind": "lines", "from": 5, "to": 6}, "New first line.\n" + GUIDE, {"kind": "lines", "from": 6, "to": 7}),
])
def test_text_that_moved_inside_a_file_is_repaired_after_review(standard, src, at_terminal, select, text, now):
    commit_files(src, {"guide.md": GUIDE})
    rid = cite(standard, select)
    write_files(src, {"guide.md": text})
    result = rot(standard)
    [item] = result.items
    assert item["action"] == "amend" and [e["select"] for e in item["evidence"]] == [now]
    assert "is now" in item["reasoning"] and not result.rejected
    assert standard.load(rid)[1]["sources"][0]["select"] == select
    accept(standard, result.run, item)
    assert [s["select"] for s in standard.load(rid)[1]["sources"]] == [now]
    assert recall(standard, "ship").entries[0]["read_state"] == "verified"


@pytest.mark.parametrize("steps", ["staged", "committed", "twice"])
def test_a_renamed_file_is_followed(standard, src, at_terminal, steps):
    rid = standard.capture(selected_input()).id
    git(src, "mv", "ops/approvals.md", "ops/register.md")
    if steps != "staged":
        git(src, "commit", "-q", "-m", "rename")
    last = "ops/register.md"
    if steps == "twice":
        last = "register.md"
        git(src, "mv", "ops/register.md", last)
        git(src, "commit", "-q", "-m", "again")
    result = rot(standard)
    [item] = result.items
    assert item["moves"] == [["ops/approvals.md", last]]
    accept(standard, result.run, item)
    assert [s["ref"] for s in standard.load(rid)[1]["sources"]] == [last]


def test_several_places_are_listed_and_nothing_is_proposed(standard, src):
    commit_files(src, {"guide.md": GUIDE})
    cite(standard, heading("Deploy"))
    body = "\n\nRun make ship.\nThen wait.\n\n"
    write_files(src, {"guide.md": "## One" + body + "## Two" + body})
    [item] = rot(standard).items
    assert item["action"] == "flag" and '"## One"' in item["reasoning"] and '"## Two"' in item["reasoning"]


def test_two_files_with_the_old_content_are_two_places(standard, src):
    standard.capture(selected_input())
    (src / "ops/approvals.md").unlink()
    commit_files(src, {"a.md": REGISTER, "b.md": REGISTER})
    [item] = rot(standard).items
    assert item["action"] == "flag" and "a.md" in item["reasoning"] and "b.md" in item["reasoning"]


@pytest.mark.parametrize("change", ["deleted", "rewritten", "not in git"])
def test_a_missing_file_with_no_match_is_flagged(standard, src, change):
    standard.capture(selected_input())
    (src / "ops/approvals.md").unlink()
    if change == "rewritten":
        commit_files(src, {"ops/register.md": REGISTER.replace("Pending", "Approved")})
    elif change == "not in git":
        write_files(src, {"ops/register.md": REGISTER})
    [item] = rot(standard).items
    assert item["action"] == "flag" and "missing" in item["reasoning"]


def test_changed_text_is_still_flagged_as_changed(standard, src):
    standard.capture(selected_input())
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    [item] = rot(standard).items
    assert item["action"] == "flag" and "differs from its stored digest" in item["reasoning"]


def test_the_repair_replaces_the_source_that_moved(standard, src, at_terminal):
    commit_files(src, {"guide.md": GUIDE})
    rid = cite(standard, heading("Deploy"), heading("Test"))
    write_files(src, {"guide.md": GUIDE.replace("## Test", "## Check")})
    result = rot(standard)
    accept(standard, result.run, result.items[0])
    assert [s["select"]["heading"] for s in standard.load(rid)[1]["sources"]] == ["Deploy", "## Check"]


def test_two_sources_follow_one_renamed_file(standard, src, at_terminal):
    commit_files(src, {"guide.md": GUIDE})
    rid = cite(standard, heading("Deploy"), heading("Test"))
    git(src, "mv", "guide.md", "manual.md")
    result = rot(standard)
    accept(standard, result.run, result.items[0])
    assert [(s["ref"], s["select"]["heading"]) for s in standard.load(rid)[1]["sources"]] == [
        ("manual.md", "Deploy"), ("manual.md", "Test")]


def test_a_waiting_repair_is_not_proposed_twice(standard, src):
    standard.capture(selected_input())
    git(src, "mv", "ops/approvals.md", "ops/register.md")
    assert len(rot(standard).items) == 1 and not rot(standard).items


def test_a_long_line_range_is_not_searched():
    source = {"ref": "x.md", "select": {"kind": "lines", "from": 1, "to": 1000}, "sha256": "0" * 64}
    assert relocate.in_text("line\n" * 5000, source) == []
    assert relocate.in_text(REGISTER, dict(source, select=dict(ACME_ROW))) == []


TWINS = "# A\n\nSame words.\n\n# B\n\nSame words.\n"


def test_two_sources_with_one_text_follow_a_renamed_file(standard, src, at_terminal):
    commit_files(src, {"guide.md": TWINS})
    rid = cite(standard, heading("A"), heading("B"))
    git(src, "mv", "guide.md", "manual.md")
    result = rot(standard)
    accept(standard, result.run, result.items[0])
    assert [(s["ref"], s["select"]["heading"]) for s in standard.load(rid)[1]["sources"]] == [
        ("manual.md", "A"), ("manual.md", "B")]


def test_which_of_two_sources_with_one_text_moved_is_left_to_a_person(standard, src):
    commit_files(src, {"guide.md": TWINS})
    cite(standard, heading("A"), heading("B"))
    write_files(src, {"guide.md": "# A\n\nOther words.\n\n# C\n\nSame words.\n"})
    items = rot(standard).items
    assert len(items) == 2 and all(i["action"] == "flag" and "which one moved" in i["reasoning"] for i in items)


def test_an_ambiguous_repair_adds_a_source_and_replaces_none(standard, src):
    commit_files(src, {"guide.md": TWINS})
    record = standard.load(cite(standard, heading("A"), heading("B")))[1]
    new = {"ref": "guide.md", "select": heading("C"), "sha256": record["sources"][0]["sha256"]}
    updated, moves = review.amend_sources(standard, record, [new])
    assert [s["select"]["heading"] for s in updated["sources"]] == ["A", "B", "C"] and not moves


def test_a_pass_with_no_reads_left_does_not_say_the_text_is_gone(standard, src):
    standard.config_change("curation.source_reads", 1)
    standard.capture(selected_input())
    git(src, "mv", "ops/approvals.md", "ops/register.md")
    [item] = rot(standard).items
    assert item["action"] == "flag" and "no source reads left" in item["reasoning"]


def test_a_rename_made_only_in_a_merge_commit_is_flagged(standard, src):
    commit_files(src, {"a[12].md": GUIDE})
    cite(standard, heading("Deploy"), ref="a[12].md")
    git(src, "checkout", "-q", "-b", "side")
    commit_files(src, {"other.md": "x"})
    git(src, "checkout", "-q", "-")
    commit_files(src, {"more.md": "y"})
    git(src, "merge", "-q", "--no-commit", "--no-ff", "side")
    git(src, "mv", "a[12].md", "b.md")
    git(src, "commit", "-q", "-m", "merge")
    [item] = rot(standard).items
    assert item["action"] == "flag" and "missing" in item["reasoning"]


def test_a_committed_rename_of_a_name_with_brackets(standard, src):
    commit_files(src, {"a[12].md": GUIDE})
    cite(standard, heading("Deploy"), ref="a[12].md")
    git(src, "mv", "a[12].md", "b.md")
    git(src, "commit", "-q", "-m", "rename")
    [item] = rot(standard).items
    assert item["moves"] == [["a[12].md", "b.md"]]


@pytest.mark.parametrize("other", ["renamed", "deleted", "kept"])
def test_two_files_with_one_text_are_told_apart_only_while_one_is_left(standard, src, at_terminal, other):
    commit_files(src, {"a.md": GUIDE, "b.md": GUIDE})
    sources = [SourceInput(ref=ref, select={"kind": "whole"}) for ref in ("a.md", "b.md")]
    rid = standard.capture(basic_input(claim="Ship with make.", sources=sources)).id
    git(src, "mv", "a.md", "c.md")
    git(src, "commit", "-q", "-m", "first")
    if other == "renamed":
        git(src, "mv", "b.md", "d.md")
    elif other == "deleted":
        git(src, "rm", "-q", "b.md")
    result = rot(standard)
    if other == "kept":
        accept(standard, result.run, result.items[0])
        assert [s["ref"] for s in standard.load(rid)[1]["sources"]] == ["c.md", "b.md"]
    else:
        assert result.items and all(i["action"] == "flag" for i in result.items)


def test_the_same_text_in_an_untouched_file_does_not_stop_a_repair(standard, src):
    commit_files(src, {"a.md": "# A\n\nSame words.\n", "b.md": "# B\n\nSame words.\n"})
    standard.capture(basic_input(claim="Ship with make.", sources=[
        SourceInput(ref="a.md", select=heading("A")), SourceInput(ref="b.md", select=heading("B"))]))
    write_files(src, {"a.md": "# C\n\nSame words.\n"})
    [item] = rot(standard).items
    assert item["action"] == "amend" and item["evidence"][0]["select"] == heading("# C")


def moved_guide(store, src, now, select=None):
    commit_files(src, {"guide.md": GUIDE})
    rid = cite(store, select or heading("Deploy"))
    commit_files(src, {"guide.md": now})
    return rid, rot(store)


def test_the_review_shows_what_surrounded_the_text_before_and_now(standard, src):
    now = "# Guide\n\n## Retired steps\n\nDo not use these.\n\n### Old deploy\n\nRun make ship.\nThen wait.\n"
    _, result = moved_guide(standard, src, now)
    shown = review.show(standard, result.run)
    assert """  Before, the section under heading "Deploy" in guide.md:
    | Under: Guide > Deploy
    | # Guide
    | ## Deploy
    | [the cited text]
    | ## Test
    | Run make test.
  Now, the section under heading "### Old deploy" in guide.md:
    | Under: Guide > Retired steps > Old deploy
    | Do not use these.
    | ### Old deploy
    | [the cited text]
""" in shown
    page = review_html.render(standard, result.run)
    assert "Guide &gt; Retired steps &gt; Old deploy" in page and "Under: Guide &gt; Deploy" in page


def test_surroundings_of_a_row_in_a_renamed_file(standard, src):
    standard.capture(selected_input())
    git(src, "mv", "ops/approvals.md", "ops/register.md")
    shown = review.show(standard, rot(standard).run)
    assert shown.count("[the cited text]") == 2 and "in ops/approvals.md:" in shown and "in ops/register.md:" in shown


def test_surroundings_hide_a_file_that_holds_a_credential(standard, src):
    secret = "api_key = " + "abcd1234" * 3
    _, result = moved_guide(standard, src, GUIDE.replace("## Deploy", "## Ship") + "\n" + secret + "\n")
    shown = review.show(standard, result.run)
    assert secret not in shown and "shaped like a credential" in shown and "| ## Test" in shown


def test_surroundings_say_when_the_old_text_is_not_in_git(standard, src):
    write_files(src, {"loose.md": GUIDE})
    cite(standard, heading("Deploy"), ref="loose.md")
    write_files(src, {"loose.md": GUIDE.replace("## Deploy", "## Ship")})
    assert "not found in the file's recent Git history" in review.show(standard, rot(standard).run)


@pytest.mark.parametrize("problem", ["link", "outside"])
def test_old_text_is_not_read_through_a_link(standard, src, monkeypatch, problem):
    _, result = moved_guide(standard, src, GUIDE.replace("## Deploy", "## Ship"))
    root = standard.source_root(remote_sources=False)
    source = {"ref": "guide.md", "select": heading("Deploy"), "sha256": result.items[0]["evidence"][0]["sha256"]}
    assert relocate.text_before(root, source) == GUIDE
    if problem == "link":
        monkeypatch.setattr(type(root), "link_problem", lambda self, ref: "a link")
    else:
        monkeypatch.setattr(type(root), "path_for", lambda self, ref: (None, "outside"))
    assert relocate.text_before(root, source) is None


def test_a_failure_to_place_the_text_never_stops_the_review(standard, src, monkeypatch):
    _, result = moved_guide(standard, src, GUIDE.replace("## Deploy", "## Ship"))

    def broken(*args):
        raise KeyError("heading")
    monkeypatch.setattr(relocate, "surroundings", broken)
    assert "is now" in review.show(standard, result.run) and "## Ship" in review_html.render(standard, result.run)


def test_surroundings_are_for_open_repairs_only(standard, src, at_terminal):
    _, result = moved_guide(standard, src, GUIDE.replace("## Deploy", "## Ship"))
    assert "[the cited text]" in review.show(standard, result.run)
    accept(standard, result.run, result.items[0])
    assert "[the cited text]" not in review.show(standard, result.run)


@pytest.mark.parametrize("select,first,last", [
    (heading("##  Deploy"), 4, 6), (heading("Deploy"), 4, 6), ({"kind": "lines", "from": 5, "to": 5}, 4, 5),
    ({"kind": "regex", "pattern": "Run make (ship)"}, 4, 5), ({"kind": "regex", "pattern": "## (Test)"}, 7, 8)])
def test_where_the_cited_text_sits(select, first, last):
    assert relocate._extent(GUIDE, select, "guide.md") == (first, last)


def test_text_found_twice_has_no_single_place():
    text = "one two\ntwo\n"
    assert "no single place" in relocate.surroundings(text, {"kind": "regex", "pattern": "one (two)"}, "a.txt")[0]
    assert relocate.surroundings("x" * 500 + "\nhere\n", {"kind": "lines", "from": 2, "to": 2}, "a.txt") == [
        "x" * 160 + "...", "[the cited text]"]


def test_every_proposed_repair_replaces_the_source_that_moved(standard, src, at_terminal):
    """Two sources with one text, each kept, edited, moved inside its file,
    renamed, renamed with a new heading, or deleted, in one file or two. A
    proposal leaves no source pointing at a place its text has left."""
    def change(text, name, how):
        return text.replace(name, name + "2") if how in ("moved", "both") else (
            text.replace("Same", "Other") if how == "edited" else text)

    hows = ("kept", "edited", "moved", "renamed", "both", "deleted")
    for n, (one, two) in enumerate((a, b) for a in hows for b in hows):
        names = ["f%da.md" % n, "f%db.md" % n]
        texts = ["# %s\n\nSame words %d.\n" % (h, n) for h in "AB"]
        commit_files(src, dict(zip(names, texts)))
        rid = standard.capture(basic_input(
            subject="x/n%d" % n, claim="Fact %d." % n,
            sources=[SourceInput(ref=f, select=heading(h)) for f, h in zip(names, "AB")])).id
        for name, text, head, how in zip(names, texts, "AB", (one, two)):
            if how in ("renamed", "both"):
                git(src, "mv", name, "new-" + name)
                git(src, "commit", "-q", "-m", "rename")
                name = "new-" + name
            if how == "deleted":
                git(src, "rm", "-q", name)
                git(src, "commit", "-q", "-m", "delete")
            else:
                write_files(src, {name: change(text, "# " + head, how)})
        record = standard.load(rid)[1]
        entry = {"id": rid, "base_sha256": "0" * 64, "record": record, "reads": curate._read_sources(standard, record)}
        root = curate.gt.PassReads(standard)
        for item in curate._rot_proposals(standard, {"selected": [entry]}, root):
            if item["action"] != "amend":
                continue
            evidence = [dict(e, sha256=record["sources"][0]["sha256"]) for e in item["evidence"]]
            after = review.amend_sources(standard, record, evidence)[0]["sources"]
            assert len(after) == 2, (one, two)
            changed = [i for i in (0, 1) if after[i] != record["sources"][i]]
            assert len(changed) == len(evidence), (one, two)
            for i in changed:   # its own file, renamed or not, and its own heading
                assert after[i]["ref"] in (names[i], "new-" + names[i]), (one, two)
                assert after[i]["select"]["heading"] in ("AB"[i], "# %s2" % "AB"[i]), (one, two)
                assert (one, two)[i] in ("moved", "renamed", "both"), (one, two)
