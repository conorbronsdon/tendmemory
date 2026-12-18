"""A startup line can be removed by reviewed amendment without retiring its record."""
import json

import pytest

from conftest import basic_input, git, hand_write
from test_apply import at_terminal  # noqa: F401
from tendmemory import cli, curate, hotset, person, review, review_html
from tendmemory.proposals import record_digest
from tendmemory.store import StoreError


def propose(store, rid, capsys):
    capsys.readouterr()
    assert cli.main(["--store", str(store.root), "hot", "--demote", rid, "--propose", "--json"]) == 0
    reply = json.loads(capsys.readouterr().out)
    return reply["run"], reply["item"]


def test_find_and_repair_oversize_set(standard, monkeypatch, capsys, at_terminal):
    from tendmemory import hot_budget
    keep = standard.capture(basic_input(id="keep-item", hot=True)).id
    rid = standard.capture(basic_input(id="remove-item", hot=True, subject="other/task",
                                       claim="Open the checklist before writing.")).id
    original = standard.load(rid)[1]
    digest = record_digest(standard, rid)
    monkeypatch.setattr(hotset, "MAX_LINES", 1)
    assert not hotset.load(standard).ok
    head = git(standard.root, "rev-parse", "HEAD")
    before = {p: p.read_bytes() for p in standard.root.rglob("*") if p.is_file() and ".git" not in p.parts}
    preview = hot_budget.inspect(standard, rid)
    assert preview["current"]["lines"] == 2 and not preview["current"]["fits"]
    assert preview["after"]["lines"] == 1 and preview["after"]["fits"]
    assert "checklist" not in json.dumps(preview)
    assert git(standard.root, "rev-parse", "HEAD") == head
    assert before == {p: p.read_bytes() for p in standard.root.rglob("*") if p.is_file() and ".git" not in p.parts}
    run, iid = propose(standard, rid, capsys)
    item, = review.show(standard, run, fmt="json")["items"]
    assert item["review_tier"] == 3 and item["held_for_person"]
    assert item["action"] == "amend" and item["demote_hot"] is True
    assert "Startup impact" in review.show(standard, run)
    assert "Startup impact" in review_html.render(standard, run)
    with pytest.raises(StoreError, match="statement"):
        review.decide(standard, run, accept=[iid], confirm_as_person=True)
    shown = []
    monkeypatch.setattr(person, "show", shown.append)
    decision = review.decide(standard, run, accept=[iid], statements={iid: "This can be looked up."},
                             confirm_as_person=True)
    assert "Startup impact" in " ".join(shown)
    assert record_digest(standard, rid) == digest
    assert review.apply(standard, run, decision["review_sha256"]).applied == [iid]
    current = standard.load(rid)[1]
    original["retrieval"]["hot"] = False
    assert current == original
    assert standard.get(rid).record["id"] == rid
    prefix = hotset.load(standard)
    assert prefix.ok and keep in prefix.text and rid not in prefix.text
    assert len(prefix.text.encode()) == preview["after"]["bytes"]


def test_demote_refuses_stale_target(standard, capsys, at_terminal):
    rid = standard.capture(basic_input(hot=True)).id
    run, iid = propose(standard, rid, capsys)
    decision = review.decide(standard, run, accept=[iid], statements={iid: "This can be looked up."},
                             confirm_as_person=True)
    directory, record, _ = standard.load(rid)
    hand_write(standard, directory, record, "More information.\n", commit=True)
    result = review.apply(standard, run, decision["review_sha256"])
    assert not result.applied and result.refused
    assert standard.load(rid)[1]["retrieval"]["hot"]


@pytest.mark.parametrize("extra", [{"demote_hot": False}, {"demote_hot": 1}, {"depends_on": []},
                                    {"action": "confirm"}, {"evidence": [{"ref": "example.md"}]}])
def test_demote_is_a_single_operation(standard, extra):
    rid = standard.capture(basic_input(hot=True)).id
    payload = {"target": rid, "action": "amend", "demote_hot": True,
               "base_sha256": record_digest(standard, rid), **extra}
    with pytest.raises(StoreError):
        curate.write_request_run(standard, "propose", payload)


def test_budget_does_not_stage_without_request(standard, capsys):
    rid = standard.capture(basic_input(hot=True)).id
    before = git(standard.root, "rev-parse", "HEAD")
    args = ["--store", str(standard.root), "hot"]
    assert cli.main(args + ["--demote", rid]) == 0
    out = capsys.readouterr().out
    assert "After" in out and rid in out and "test-fast." not in out
    assert cli.main(args + ["--propose"]) == 1
    assert cli.main(args + ["--demote", "not-found", "--propose"]) == 1
    assert git(standard.root, "rev-parse", "HEAD") == before


def test_rejected_source_amendment_does_not_block_separate_demotion(sstore, at_terminal):
    from conftest import ACME_ROW
    from tendmemory import hot_budget

    rid = sstore.capture(basic_input(hot=True)).id
    proposal = {"action": "amend", "target": rid, "base_sha256": record_digest(sstore, rid),
                "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}]}
    run = curate.curate(sstore, "rot", proposals=[proposal])
    item, = run.items
    assert item["action"] == "amend"
    review.decide(sstore, run.run, reject=[item["id"]], confirm_as_person=True)
    demote = hot_budget._request(sstore, rid)
    review.decide(sstore, demote.run, reject=[demote.items[0]["id"]], confirm_as_person=True)
    with pytest.raises(StoreError, match="repeats a rejected"):
        hot_budget._request(sstore, rid)
    directory, record, _ = sstore.load(rid)
    hand_write(sstore, directory, record, "Updated instructions.", commit=True)
    assert hot_budget._request(sstore, rid).run != demote.run


def test_below_profile_cannot_be_demoted_until_repaired(standard, at_terminal):
    from tendmemory import hot_budget
    from tendmemory.recordfile import render_record_file
    from tendmemory.export import bundle_from_texts

    record = {"id": "legacy", "claim": "Example", "subject": "test/legacy", "mode": "value", "status": "active",
              "sources": [{"ref": "session:planning"}], "review": {"next_review": "2027-03-01"},
              "retrieval": {"hot": True}, "scope": {"level": "private", "name": "owner"}}
    standard.restore(bundle_from_texts([("records/legacy.md", render_record_file(record, ""))]),
                     confirm_as_person=True)
    assert hot_budget.inspect(standard)["current"]["lines"] == 1
    with pytest.raises(StoreError, match="profile"):
        hot_budget._request(standard, "legacy")
