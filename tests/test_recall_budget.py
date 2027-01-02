"""Recall fills the token budget past a memory that does not fit (issue 173)."""
import pytest

from conftest import basic_input, selected_input
from tendmemory import checks as chk
from tendmemory.recall import _tokens, recall, recall_many, render, render_result
from test_recall_hints import _set_retrieval

LONG = "x" * 490   # about 125 tokens, near the limit on a claim


def seed(store, *claims):
    """One memory per claim, ranked in order by importance."""
    rows = []
    for n, text in enumerate(claims):
        rows.append(store.capture(basic_input(id="test-%d" % n, subject="project/n%d" % n, claim="Acme " + text)).id)
        _set_retrieval(store, rows[-1], {"importance": 5 - n})
    return rows


def ids(result):
    return [entry["id"] for entry in result.entries]


@pytest.mark.parametrize("indexed", [False, True])
def test_a_long_memory_does_not_hide_shorter_ones(standard, indexed):
    if indexed:
        standard.config_change("modules.hybrid-index", True)
    first, long, last = seed(standard, "one.", LONG, "three.")
    result = recall(standard, "acme", token_budget=140)
    assert ids(result) == [first, last]
    assert (result.omitted, result.skipped) == (1, 1)
    assert result.omitted_matches == [{"id": long, "subject": "project/n1", "read_state": "not checked"}]
    data = result.as_json()
    assert data["skipped"] == 1 and data["omitted_matches"] == result.omitted_matches
    text = render_result(result)
    assert "skipped 1 match that ranks above some shown here" in text
    assert "%s | subject project/n1 | not checked" % long in text and "xxxx" not in text


def test_nothing_above_the_results_is_called_skipped(standard):
    first, long = seed(standard, "one.", LONG)
    result = recall(standard, "acme", token_budget=140)
    assert ids(result) == [first] and (result.omitted, result.skipped) == (1, 0)
    assert "ranks above" not in render_result(result)


def test_a_claim_too_long_by_itself_costs_no_read(sstore):
    sstore.capture(selected_input(id="test-long", claim="Acme " + LONG))
    result = recall(sstore, "acme", token_budget=120, read_budget=5)
    assert result.reads_left == 5 and result.omitted == 1


def test_checking_ends_after_three_that_did_not_fit(standard, monkeypatch):
    rows = seed(standard, *["same."] * 5)
    cost = _tokens(render(recall(standard, "acme").entries[0]))
    checked = []
    original = chk.read_state
    monkeypatch.setattr(chk, "read_state", lambda *a, **k: checked.append(1) or original(*a, **k))
    result = recall(standard, "acme", token_budget=cost - 1)
    assert not result.entries and result.omitted == len(rows) and len(checked) == 3


def test_frames_and_names_stay_inside_the_budget(standard):
    seed(standard, "a" * 300, "b" * 480, "c" * 100, "d" * 400, "e.")
    for budget in range(0, 460, 23):
        result = recall(standard, "acme", token_budget=budget)
        assert len(result.entries) + result.omitted == 5
        names = ["  %(id)s | subject %(subject)s | %(read_state)s\n" % m for m in result.omitted_matches]
        assert sum(map(_tokens, [render(e) for e in result.entries] + names)) <= budget


def test_a_batch_counts_the_names_it_lists(standard):
    seed(standard, LONG)
    first, second = recall_many(standard, ["acme", "acme"], token_budget=240)
    line = "  test-0 | subject project/n0 | not checked\n"
    assert first.omitted_matches and second.token_budget == 240 - _tokens(line)
