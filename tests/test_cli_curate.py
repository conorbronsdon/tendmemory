"""`tendmem curate`, `review`, `apply`, `retract` and `budget`, end to end."""
import json

import pytest

from tendmemory import person
from tendmemory.cli import main
from tendmemory.proposals import record_digest

from conftest import ACME_ROW, REGISTER, basic_input, selected_input, store_on, write_files

APPROVED = REGISTER.replace("| Acme Hosting | Pending | 2026-10-05 |", "| Acme Hosting | Approved | 2026-11-30 |")


def run(*args):
    return main(list(args))


@pytest.fixture
def at_terminal(monkeypatch):
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0])


@pytest.fixture
def mstore(tmp_path, clock, src):
    return store_on(tmp_path, clock, src, "minimal")


def test_cli_curate_plan_prints_the_prompt_digest_and_writes_nothing(mstore, capsys):
    mstore.capture(selected_input())
    assert run("--store", str(mstore.root), "curate", "rot", "--plan") == 0
    plan = json.loads(capsys.readouterr().out)
    assert len(plan["prompt_sha256"]) == 64 and plan["selection"]
    assert not [p for p in (mstore.root / "proposals").glob("*") if p.is_dir()]


def test_cli_curate_review_apply(mstore, src, tmp_path, capsys, at_terminal):
    rid = mstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    proposals = tmp_path / "p.json"
    proposals.write_text(json.dumps([{
        "action": "supersede", "target": rid, "base_sha256": record_digest(mstore, rid),
        "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}], "valid_to": "2026-12-07",
        "successor": {"claim": "The Acme Hosting migration was approved on 2026-11-30."}}]), encoding="utf-8")
    s = str(mstore.root)
    assert run("--store", s, "--runtime", "rt", "curate", "rot", "--proposals", str(proposals),
               "--model", "some-model", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    run_id = out["run"]
    sid = [i["id"] for i in out["items"] if i["action"] == "supersede"][0]
    assert run("--store", s, "review", run_id) == 0
    assert "supersede" in capsys.readouterr().out
    assert run("--store", s, "review", run_id, "--format", "diff") == 0
    assert "Approved" in capsys.readouterr().out
    assert run("--store", s, "review", run_id, "--accept", sid, "--confirm-as-person") == 0
    text = capsys.readouterr().out
    digest = text.split("review-sha256 ", 1)[1].split()[0]
    assert run("--store", s, "apply", run_id, "--confirm", "f" * 64) == 1
    capsys.readouterr()
    assert run("--store", s, "apply", run_id, "--confirm", digest) == 0
    assert "applied %s" % sid in capsys.readouterr().out
    assert mstore.load(rid)[0] == "history"


def test_cli_review_decisions_need_a_person(mstore, capsys):
    rid = mstore.capture(basic_input()).id
    s = str(mstore.root)
    assert run("--store", s, "retract", rid, "--withdrawn") == 0
    out = capsys.readouterr().out
    run_id = out.split("run ", 1)[1].split(":")[0]
    said = ["--statement", "retract-001=Forget it."]
    assert run("--store", s, "review", run_id, "--accept", "retract-001", *said, "--confirm-as-person") == 4
    assert run("--store", s, "review", run_id, "--accept", "retract-001", *said) == 4


def test_cli_retract_needs_exactly_one_kind(mstore, capsys):
    rid = mstore.capture(basic_input()).id
    with pytest.raises(SystemExit):
        run("--store", str(mstore.root), "retract", rid)
    with pytest.raises(SystemExit):
        run("--store", str(mstore.root), "retract", rid, "--withdrawn", "--never-true")


def test_cli_retract_flow(mstore, capsys, at_terminal):
    rid = mstore.capture(basic_input()).id
    s = str(mstore.root)
    assert run("--store", s, "retract", rid, "--never-true", "--reason", "Misheard.") == 0
    run_id = capsys.readouterr().out.split("run ", 1)[1].split(":")[0]
    assert run("--store", s, "review", run_id, "--accept", "retract-001", "--statement",
               "retract-001=I never said that.", "--confirm-as-person") == 0
    digest = capsys.readouterr().out.split("review-sha256 ", 1)[1].split()[0]
    assert run("--store", s, "apply", run_id, "--confirm", digest) == 0
    assert mstore.load(rid)[1]["status"] == "retracted"
    assert run("--store", s, "get", rid) == 3


def test_cli_budget_shows_the_caps(mstore, capsys):
    s = str(mstore.root)
    assert run("--store", s, "budget") == 0
    out = capsys.readouterr().out
    assert "records 40" in out and "flag-only" not in out


def test_cli_curate_refuses_an_unknown_curator(mstore, capsys):
    with pytest.raises(SystemExit):
        run("--store", str(mstore.root), "curate", "nonsense")
    assert run("--store", str(mstore.root), "curate", "pattern") == 1
    assert "curators.pattern" in capsys.readouterr().err
    assert run("--store", str(mstore.root), "curate", "contradiction") == 1
    assert "curators.contradiction" in capsys.readouterr().err


def test_cli_a_successor_without_a_statement_is_refused_and_confirm_successor_records_the_wording(
        mstore, capsys, at_terminal):
    from tendmemory import curate

    mstore.config_change("curators.contradiction", "on")
    a = mstore.capture(basic_input(id="squash-always", subject="git/merge/squash",
                                   claim="Always squash commits before merging.")).id
    b = mstore.capture(basic_input(id="squash-never", subject="git/history/keep",
                                   claim="Never squash commits before merging.")).id
    flag = {"action": "flag", "target": a, "base_sha256": record_digest(mstore, a), "reasoning": "They clash.",
            "cites": [{"id": i, "sha256": record_digest(mstore, i)} for i in (a, b)]}
    result = curate.curate(mstore, "contradiction", proposals=[flag], model="m")
    run_id, fid = result.run, result.items[0]["id"]
    s, claim = str(mstore.root), "Squash only feature branches before merging."
    base = ["--store", s, "review", run_id, "--resolve", fid + "=supersede@" + a, "--successor", fid + "=" + claim]
    assert run(*base, "--confirm-as-person") != 0            # Codex's case: no statement
    assert "own words" in capsys.readouterr().err
    assert run(*base, "--statement", fid + "=Feature branches only.", "--confirm-as-person") != 0
    assert "verbatim" in capsys.readouterr().err
    assert run(*base, "--statement", fid + "=Feature branches only.", "--confirm-successor", fid,
               "--confirm-as-person") == 0
    digest = capsys.readouterr().out.split("review-sha256 ", 1)[1].split()[0]
    assert run("--store", s, "apply", run_id, "--confirm", digest) == 0
    assert mstore.load(a)[0] == "history"
