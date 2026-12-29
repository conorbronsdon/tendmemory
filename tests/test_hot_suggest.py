"""Suggest startup lines, and add one only through a person's review."""
import json
from datetime import timedelta

import pytest

from conftest import basic_input, git, hand_write
from test_apply import at_terminal  # noqa: F401
from tendmemory import cli, curate, hot_budget, hotset, review, review_html, status
from tendmemory.proposals import record_digest
from tendmemory.store import SourceInput, StoreError


def served(store, sessions, *ids):
    folder = store.root / ".local" / "reads"
    folder.mkdir(parents=True, exist_ok=True)
    for n in range(sessions):
        with open(folder / ("session-%d.jsonl" % n), "a", encoding="ascii", newline="\n") as fh:
            fh.writelines(json.dumps({"id": rid}) + "\n" for rid in ids * 2)


def add(store, n, **kw):
    return store.capture(basic_input(id="item-%d" % n, subject="team/item-%d" % n,
                                     claim="Fact number %d is recorded." % n, **kw)).id


def hint(store, rid, **retrieval):
    directory, record, body = store.load(rid)
    record["retrieval"] = retrieval
    hand_write(store, directory, record, body, commit=True)


def test_suggestions_rank_by_use_and_give_reasons(standard):
    ids = [add(standard, n) for n in range(5)]
    served(standard, 3, ids[1])
    served(standard, 1, ids[0], ids[2])       # one session is not a pattern
    hint(standard, ids[2], importance=5)
    hint(standard, ids[3], importance=3)
    hint(standard, ids[4], hot=True, importance=5)  # already loads
    head = git(standard.root, "rev-parse", "HEAD")
    report = hot_budget.suggest(standard)
    assert [(r["id"], r["reasons"]) for r in report["suggestions"]] == [
        (ids[1], ["served in 3 local sessions"]), (ids[2], ["importance 5 of 5"])]
    assert report["current"]["lines"] == 1
    assert git(standard.root, "rev-parse", "HEAD") == head and not git(standard.root, "status", "--porcelain")


def test_suggestions_are_bounded_and_say_when_there_are_none(standard, capsys):
    ids = [add(standard, n) for n in range(hot_budget.MAX_SUGGESTIONS + 2)]
    args = ["--store", str(standard.root), "hot", "--suggest"]
    assert cli.main(args) == 0
    assert "No record stands out yet" in capsys.readouterr().out
    served(standard, 2, *ids)
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "10 of 12" in out and "Fact number" not in out
    assert cli.main(args + ["--propose"]) == 1


def test_an_expired_record_is_never_suggested_or_added(standard):
    rid = add(standard, 1)
    served(standard, 2, rid)
    directory, record, body = standard.load(rid)
    record["review"]["next_review"] = "2020-01-01"
    hand_write(standard, directory, record, body, commit=True)
    assert not hot_budget.suggest(standard)["suggestions"]
    with pytest.raises(StoreError, match="default read does not return"):
        hot_budget._request(standard, rid, "promote_hot")


def propose(store, rid, capsys):
    capsys.readouterr()
    assert cli.main(["--store", str(store.root), "hot", "--promote", rid, "--propose", "--json"]) == 0
    reply = json.loads(capsys.readouterr().out)
    return reply["run"], reply["item"]


def accept(store, run, iid):
    return review.decide(store, run, accept=[iid], statements={iid: "Everyone needs this first."},
                         confirm_as_person=True)["review_sha256"]


def test_a_person_adds_a_line(standard, capsys, at_terminal):
    rid = add(standard, 1)
    hint(standard, rid, importance=4)
    before = standard.load(rid)[1]
    args = ["--store", str(standard.root), "hot", "--promote", rid]
    digest = record_digest(standard, rid)
    assert cli.main(args) == 0
    assert "After adding item-1 · 1/100 lines" in capsys.readouterr().out
    run, iid = propose(standard, rid, capsys)
    item, = review.show(standard, run, fmt="json")["items"]
    assert item["review_tier"] == 3 and item["held_for_person"] and item["promote_hot"] is True
    assert "every new session" in review.show(standard, run)
    assert "Add a startup line" in review_html.render(standard, run)
    with pytest.raises(StoreError, match="statement"):
        review.decide(standard, run, accept=[iid], confirm_as_person=True)
    sha = accept(standard, run, iid)
    assert record_digest(standard, rid) == digest and rid not in hotset.load(standard).text
    assert review.apply(standard, run, sha).applied == [iid]
    before["retrieval"]["hot"] = True
    assert standard.load(rid)[1] == before
    assert rid in hotset.load(standard).text
    with pytest.raises(StoreError, match="already has a startup line"):
        hot_budget._request(standard, rid, "promote_hot")


def test_the_limit_holds_at_request_and_at_apply(standard, capsys, monkeypatch, at_terminal):
    first, second = add(standard, 1), add(standard, 2)
    monkeypatch.setattr(hotset, "MAX_LINES", 1)
    runs = [propose(standard, rid, capsys) for rid in (first, second)]
    shas = [accept(standard, run, iid) for run, iid in runs]
    assert review.apply(standard, runs[0][0], shas[0]).applied == [runs[0][1]]
    late = review.apply(standard, runs[1][0], shas[1])
    assert not late.applied and late.refused
    assert hotset.load(standard).ok
    with pytest.raises(StoreError, match="over its budget"):
        hot_budget._request(standard, second, "promote_hot")


def test_a_label_counts_toward_the_byte_limit(standard, capsys, monkeypatch, at_terminal):
    rid = add(standard, 1)
    directory, record, body = standard.load(rid)
    record["review"]["last_verified"] = {"at": "2026-12-01T00:00:00Z", "basis": "export"}
    hand_write(standard, directory, record, body, commit=True)
    assert standard.eligible(rid, standard._record_path(rid)[1]).labels == ["checked at export"]
    size = hot_budget.inspect(standard, promote=rid)["after"]["bytes"]
    found = standard.eligible(rid, standard._record_path(rid)[1])
    room = []
    hotset.lines(standard, extra=(rid, found.record, found.authority, found.labels), room=room)
    monkeypatch.setattr(hotset, "MAX_BYTES", size + sum(room) - 1)
    assert "over its budget" in hotset.promotion_problem(standard, rid)
    monkeypatch.setattr(hotset, "MAX_BYTES", size + sum(room))
    run, iid = propose(standard, rid, capsys)
    assert review.apply(standard, run, accept(standard, run, iid)).applied == [iid]
    loaded = hotset.load(standard)
    assert loaded.ok and "checked at export" in loaded.text and len(loaded.text.encode()) == size


def test_a_rejected_request_is_not_repeated_and_blocks_nothing_else(standard, at_terminal):
    rid = add(standard, 1)
    request = hot_budget._request(standard, rid, "promote_hot")
    review.decide(standard, request.run, reject=[request.items[0]["id"]], confirm_as_person=True)
    with pytest.raises(StoreError, match="repeats a rejected"):
        hot_budget._request(standard, rid, "promote_hot")
    hint(standard, rid, hot=True)
    assert hot_budget._request(standard, rid).items[0]["demote_hot"] is True


@pytest.mark.parametrize("extra", [{"promote_hot": False}, {"promote_hot": 1}, {"demote_hot": True},
                                   {"depends_on": []}, {"action": "confirm"}, {"evidence": [{"ref": "example.md"}]}])
def test_adding_a_line_is_a_single_operation(standard, extra):
    rid = add(standard, 1)
    with pytest.raises(StoreError):
        curate.write_request_run(standard, "propose", {
            "target": rid, "action": "amend", "promote_hot": True, "evidence": [],
            "base_sha256": record_digest(standard, rid), **extra})


def snapshot(store):
    return {p.relative_to(store.root).as_posix(): p.read_bytes() for p in store.root.rglob("*") if p.is_file()}


def test_suggesting_writes_nothing_not_even_ignored_files(standard, capsys):
    served(standard, 2, add(standard, 1))
    before = snapshot(standard)
    assert cli.main(["--store", str(standard.root), "hot", "--suggest"]) == 0
    assert "item-1" in capsys.readouterr().out
    assert snapshot(standard) == before


def test_real_untrusted_and_sensitive_records_are_refused(standard, capsys):
    quoted = SourceInput(ref="https://example.com/post", quote="Ship on Friday.", channel="external")
    planted = add(standard, 1, sources=[quoted])
    secret = standard.capture(basic_input(subject="team/private", claim="Hidden.", sensitive=True)).id
    assert standard.get(planted).authority == "untrusted"
    served(standard, 3, planted, secret)
    assert not hot_budget.suggest(standard)["suggestions"]
    for rid in (planted, secret):
        # Straight to the gate as well, without the preview in front of it.
        for request in (lambda: hot_budget._request(standard, rid, "promote_hot"),
                        lambda: curate.write_request_run(standard, "propose", {
                            "target": rid, "action": "amend", "promote_hot": True, "evidence": [],
                            "base_sha256": record_digest(standard, rid)})):
            with pytest.raises(StoreError, match="never load at startup|is a sensitive stub"):
                request()
        # And through the command, which stages nothing.
        before = snapshot(standard)
        assert cli.main(["--store", str(standard.root), "hot", "--promote", rid, "--propose"]) != 0
        said = capsys.readouterr()
        assert "never load at startup" in said.err or "is a sensitive stub" in said.err
        assert snapshot(standard) == before


def test_a_record_that_expires_after_review_is_refused_at_apply(standard, capsys, clock, at_terminal):
    rid = add(standard, 1)
    run, iid = propose(standard, rid, capsys)
    sha, digest = accept(standard, run, iid), record_digest(standard, rid)
    clock.state["now"] += timedelta(days=3650)
    assert not standard.eligible(rid, standard._record_path(rid)[1]).eligible
    result = review.apply(standard, run, sha)
    assert not result.applied and result.refused
    assert record_digest(standard, rid) == digest


def test_status_points_at_an_empty_startup_list(standard, monkeypatch):
    monkeypatch.setattr(status, "MANY_RECORDS", 2)
    add(standard, 1)
    assert "hot --suggest" not in status.render(status.overview(standard))
    rid = add(standard, 2)
    data = status.overview(standard)
    assert "hot --suggest" in status.render(data) and not data["attention"]
    hint(standard, rid, hot=True)
    data = status.overview(standard)
    assert data["records"]["hot"] == 1 and "hot --suggest" not in status.render(data)
