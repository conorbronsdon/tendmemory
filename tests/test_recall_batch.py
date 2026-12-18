"""A batch visits one store snapshot and shares the caller's budgets."""
from io import BytesIO, TextIOWrapper
import json
import sys

import pytest

from conftest import basic_input, selected_input
from tendmemory import cli, recall
from tendmemory.sdk import Memory
from tendmemory.store import StoreError


def seed(store):
    store.capture(basic_input(id="test-fast", claim="Check the build with make test."))
    store.capture(basic_input(id="test-lint", subject="project/lint", claim="Lint with Ruff."))


def test_single_scan_and_query_order(standard, monkeypatch):
    seed(standard)
    scans = []
    original = standard.iter_eligible

    def counted():
        scans.append(1)
        yield from original()

    monkeypatch.setattr(standard, "iter_eligible", counted)
    results = recall.recall_many(standard, ["lint", "build", "missing", "lint"])
    assert scans == [1]
    assert [[row["id"] for row in r.entries] for r in results] == [["test-lint"], ["test-fast"], [], ["test-lint"]]
    assert [r.query for r in results] == ["lint", "build", "missing", "lint"]


def test_per_query_limits_and_shared_store_clock(sstore, monkeypatch):
    sstore.capture(selected_input())
    visits = []
    monkeypatch.setattr(recall, "record_load", lambda store, served: visits.append(served))
    results = recall.recall_many(sstore, ["acme", "acme", "acme"], read_budget=1, token_budget=2400)
    assert [r.entries[0]["read_state"] for r in results] == ["verified", "unverifiable", "unverifiable"]
    assert all(r.reads_left == 0 for r in results)
    assert len(visits) == 1 and len(visits[0]) == 3
    limited = recall.recall_many(sstore, ["acme", "acme"], token_budget=0)
    assert all(not r.entries and r.omitted == 1 for r in limited)
    assert visits[-1] == []


def test_restore_epoch_change_withholds_every_result(standard, monkeypatch):
    seed(standard)
    previous = standard._read_end
    calls = []

    def interrupted(epoch):
        previous(epoch)
        calls.append(epoch)
        if len(calls) == 2:
            raise StoreError("store changed")

    monkeypatch.setattr(standard, "_read_end", interrupted)
    monkeypatch.setattr(recall, "record_load", lambda *a: pytest.fail("no receipt for an interrupted batch"))
    with pytest.raises(StoreError):
        recall.recall_many(standard, ["build", "lint"])


@pytest.mark.parametrize("queries", [None, [], ["test", 0], ["test", "!?!"], ["x"] * 33,
                                     ["\ud800"], ["word" * 1025], "a"])
def test_reject_the_whole_batch_before_lookup(standard, queries, monkeypatch):
    monkeypatch.setattr(standard, "iter_eligible", lambda: pytest.fail("lookup before validation"))
    with pytest.raises(ValueError):
        recall.recall_many(standard, queries)


def test_cli_sdk_and_filter_equivalence(standard, monkeypatch, capsys):
    seed(standard)
    args = ["--store", str(standard.root), "recall", "--batch", "--json", "--subject", "project", "--match", "all"]
    queries = ["build make", "lint ruff", "build ruff", ""]
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(json.dumps(queries).encode())))
    assert cli.main(args) == 0
    data = json.loads(capsys.readouterr().out)
    assert [len(r["results"]) for r in data] == [1, 1, 0, 2]
    sdk = Memory(standard.root).recall_many(queries, subject="project", match="all")
    assert [[e["id"] for e in r.entries] for r in sdk] == [[e["id"] for e in r["results"]] for r in data]


def test_cli_never_echoes_bad_stdin(standard, capsys, monkeypatch):
    base = ["--store", str(standard.root), "recall", "--batch"]
    for options in [[], ["--json", "--hot"], ["--json", "words"], ["--json"]]:
        monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(b'["PRIVATE",null]')))
        assert cli.main(base + options) == 1
        out = capsys.readouterr()
        assert "PRIVATE" not in out.err + out.out
