"""A first look at maintenance, without opening a source or writing any cache."""
from datetime import timedelta
import json

import pytest

from conftest import basic_input, selected_input, write_files, REGISTER
from tendmemory import checks, cli, curate, inbox, reader, review
from tendmemory.checking import check_all
from tendmemory.sdk import Memory
from test_apply import at_terminal


def status(store, *options):
    from tendmemory.status import overview
    return overview(store, *options)


def tree(store):
    return {p.relative_to(store.root): p.read_bytes() for p in store.root.rglob("*")
            if ".git" not in p.parts and p.is_file()}


def test_new_store_gives_a_starting_point(minimal, capsys):
    assert cli.main(["--store", str(minimal.root), "status"]) == 0
    assert "tendmem capture --help" in capsys.readouterr().out
    assert status(minimal) == Memory(minimal.root, clock=minimal.clock).status()
    assert not status(minimal)["attention"]


def test_report_uses_completed_comparisons_only(sstore, src, monkeypatch):
    rid = sstore.capture(selected_input()).id
    assert status(sstore)["evidence"]["no_result"] == 1
    check_all(sstore)
    changed = REGISTER.replace("Pending", "Approved")
    write_files(src, {"ops/approvals.md": changed})
    assert status(sstore)["evidence"]["verified"] == 1
    check_all(sstore)
    monkeypatch.setattr(reader.SourceRoot, "read", lambda *a: pytest.fail("a status read opened a source"))
    before = tree(sstore)
    result = status(sstore)
    assert tree(sstore) == before
    assert result["evidence"]["changed"] == 1
    assert "tendmem check" in [row["command"] for row in result["attention"]]
    for text in [rid, "Acme", "approvals.md", "Approved", str(src)]:
        assert text not in json.dumps(result)
    cache = checks.ChecksFile(sstore.root)
    cache.data["records"][rid]["key"] = {}
    cache.save()
    assert status(sstore)["evidence"]["changed"] == 0


def test_deadlines_count_each_record_once(standard, clock):
    today = standard.today()
    standard.capture(basic_input(invalidated_if=[{"kind": "date_reached", "detail": "Check the release.", "date": (today + timedelta(days=3)).isoformat()}]))
    assert status(standard, 2)["deadlines"]["soon"] == 0
    assert status(standard, 3)["deadlines"]["soon"] == 1
    clock.state["now"] += timedelta(days=3)
    assert status(standard)["deadlines"]["reached"] == 1
    assert status(standard)["deadlines"]["soon"] == 0


def test_review_and_inbox_counts_follow_decisions(sstore, at_terminal):
    draft = sstore.capture(selected_input(), proposal_only=True)
    rid = sstore.capture(basic_input()).id
    run = curate.retract(sstore, rid, "withdrawn").run
    result = status(sstore)
    assert result["pending"] == {"drafts": 1, "reviews": 1, "config": 0}
    assert "tendmem review " + run in [row["command"] for row in result["attention"]]
    assert draft.path.stem not in json.dumps(result)
    review.decide(sstore, run, reject=["retract-001"], confirm_as_person=True)
    assert not status(sstore)["pending"]["reviews"]
    assert inbox.pending(sstore)


def test_damaged_input_is_counted_without_echo(minimal, capsys):
    (minimal.root / "records" / "sensitive-name.md").write_text("personal text", encoding="utf-8")
    assert cli.main(["--store", str(minimal.root), "status", "--json", "--fail-on-attention"]) == 1
    out = capsys.readouterr().out
    assert "personal text" not in out and "sensitive-name" not in out
    assert json.loads(out)["unreadable"]["records"] == 1


def test_untrusted_path_is_not_followed(standard, tmp_path):
    path = standard.root / "records" / "linked.md"
    try:
        path.symlink_to(tmp_path / "not-a-record")
    except OSError:
        pytest.skip("symlinks unavailable")
    assert status(standard)["unreadable"]["records"] == 1


@pytest.mark.parametrize("days", [-1, 366, True, 2.5, "3"])
def test_days_bounds(minimal, days):
    with pytest.raises(ValueError, match="days"):
        status(minimal, days)


def test_private_deadline_details_only_when_requested(sstore, clock, monkeypatch, capsys):
    from conftest import hand_write
    from tendmemory.status import overview
    today = sstore.today()
    soon = (today + timedelta(days=2)).isoformat()
    invalidate = [{"kind": "date_reached", "detail": "Recheck", "date": soon}]
    hot = sstore.capture(selected_input(id="urgent-task", invalidated_if=invalidate, hot=True)).id
    other = sstore.capture(basic_input(id="another-item", invalidated_if=invalidate)).id
    directory, record, _ = sstore.load(other)
    record["valid_to"] = (today + timedelta(days=1)).isoformat()
    hand_write(sstore, directory, record)
    monkeypatch.setattr(reader.SourceRoot, "read", lambda *_: pytest.fail("live read"))
    monkeypatch.setattr(cli, "_store", lambda _: sstore)
    before = tree(sstore)
    assert "deadline_details" not in overview(sstore)
    assert cli.main(["status", "--deadlines", "--days", "1"]) == 0
    assert hot not in capsys.readouterr().out
    assert cli.main(["status", "--days", "2", "--deadlines", "--json"]) == 0
    text = capsys.readouterr().out
    assert all(s not in text for s in ["Acme", "ops/approvals.md", "Recheck", "test-fast", "vendor/"])
    data = json.loads(text)
    assert data == Memory(sstore.root, clock=clock).status(days=2, include_deadlines=True)
    row, second = data["deadline_details"]["items"]
    assert row["id"] == hot and row["hot"] and row["boundary"]["days_left"] == 2
    assert second["id"] == other and second["boundary"]["kind"] == "valid_to"
    clock.state["now"] += timedelta(days=2)
    assert cli.main(["status", "--deadlines", "--days", "0", "--fail-on-attention"]) == 1
    text = capsys.readouterr().out
    assert hot + " · hot · expires " + soon + " (reached)" in text
    assert "valid through " + record["valid_to"] + " (reached)" in text
    assert tree(sstore) == before


def test_empty_audience_withholds_deadline_id(standard):
    from tendmemory.status import overview
    standard.config_change("modules.access-inheritance", True)
    rid = standard.capture(basic_input(id="closed-item", readers=[])).id
    data = overview(standard, days=365, include_deadlines=True)
    assert data["deadline_details"] == {"items": [], "withheld": 1}
    assert rid not in json.dumps(data)


@pytest.mark.parametrize("value", ["false", "true", 1, None])
def test_deadline_ids_require_a_boolean_opt_in(standard, value):
    with pytest.raises(ValueError, match="include_deadlines"):
        Memory(standard.root).status(include_deadlines=value)
