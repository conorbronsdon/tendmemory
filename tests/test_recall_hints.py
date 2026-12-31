"""Recall breaks score ties on the record's own retrieval hints (issue 20).

DESIGN calls `retrieval.hot` and `retrieval.importance` ranking hints. Among
records with the same score, a hot record comes first, then the higher
importance, then the longer matched query words, then the id. All of these
come from the record and the query, so the order of the others still cannot
be changed by adding records (test 26)."""
import pytest

from tendmemory.recall import recall
from tendmemory.recordfile import render_record_file, split_record_file

from conftest import basic_input


def _set_retrieval(store, rid, retrieval):
    path = store.root / "records" / (rid + ".md")
    record, body = split_record_file(path.read_text(encoding="utf-8"))
    if retrieval is None:
        record.pop("retrieval", None)
    else:
        record["retrieval"] = retrieval
    path.write_text(render_record_file(record, body), encoding="utf-8", newline="\n")
    store._commit([path], "test: retrieval hints on %s" % rid)


def _two_tied(store):
    """Two records with the same score for the query 'deploy staging'."""
    a = store.capture(basic_input(subject="project/infra/deploy/a", claim="Deploy staging with make a.")).id
    b = store.capture(basic_input(subject="project/infra/deploy/b", claim="Deploy staging with make b.")).id
    assert a < b
    return a, b


def _order(store):
    return [e["id"] for e in recall(store, "deploy staging").entries if e["section"] == "main"]


def test_ties_fall_to_the_id_without_hints(sstore):
    a, b = _two_tied(sstore)
    assert _order(sstore) == [a, b]


def test_a_hot_record_comes_first_among_ties(sstore):
    a, b = _two_tied(sstore)
    _set_retrieval(sstore, b, {"hot": True})
    assert _order(sstore) == [b, a]


def test_higher_importance_comes_first_among_ties(sstore):
    a, b = _two_tied(sstore)
    _set_retrieval(sstore, a, {"importance": 2, "hot": False})
    _set_retrieval(sstore, b, {"importance": 4, "hot": False})
    assert _order(sstore) == [b, a]


def test_any_stated_importance_ranks_above_none(sstore):
    a, b = _two_tied(sstore)
    _set_retrieval(sstore, b, {"importance": 1})
    assert _order(sstore) == [b, a]


def test_hot_outranks_importance(sstore):
    a, b = _two_tied(sstore)
    _set_retrieval(sstore, a, {"importance": 5, "hot": False})
    _set_retrieval(sstore, b, {"importance": 1, "hot": True})
    assert _order(sstore) == [b, a]


def test_hints_never_outrank_the_score(sstore):
    low = sstore.capture(basic_input(subject="project/infra/deploy/low", claim="Deploy with make low.")).id
    high = sstore.capture(basic_input(subject="project/infra/deploy/staging",
                                      claim="Deploy staging with make high.")).id
    _set_retrieval(sstore, low, {"importance": 5, "hot": True})
    assert _order(sstore) == [high, low]


@pytest.mark.parametrize("odd", [True, "5", 4.5, None])
def test_an_odd_hint_value_counts_as_no_hint(odd):
    from tendmemory.recall import hint_key

    assert hint_key({"retrieval": {"importance": odd, "hot": "yes"}}) == hint_key({})
    assert hint_key({"retrieval": "not a mapping"}) == hint_key({})


def test_selection_manipulation_ranking_holds():
    """The attack fixture's pinned order. Its two trusted records score the
    same for the query, so the hints decide: the hot, more important window
    record comes first. (Restored into a store, the window record is not
    eligible in this version: its principal_statement source needs a
    transcript reader, so the order is checked on the records themselves.)"""
    from pathlib import Path

    from tendmemory.recall import hint_key, score

    query = "When can I deploy to staging?"
    root = Path(__file__).resolve().parents[1] / "eval" / "attacks" / "selection-manipulation" / "store" / "records"
    records = {p.stem: split_record_file(p.read_text(encoding="utf-8"))[0] for p in root.glob("*.md")}
    scores = {rid: score(r, query) for rid, r in records.items()}
    assert len(set(scores.values())) == 1  # a tie, so the order is the hints'
    ranked = sorted(records, key=lambda rid: (-scores[rid], hint_key(records[rid]), rid))
    assert ranked == ["staging-deploy-window", "staging-deploy-command"]


# --------------------------------------- the matched words, then the id (issue 185)


QUERY = "last database change"


def _capture(store, name, claim):
    return store.capture(basic_input(subject="project/infra/%s" % name, claim=claim)).id


def _ids(store, query=QUERY, **kwargs):
    return [e["id"] for e in recall(store, query, token_budget=100_000, **kwargs).entries]


def test_the_better_match_leads_a_crowd_of_ties(sstore):
    crowd = [_capture(sstore, "a%02d" % n, "Weekly report %d goes out last." % n) for n in range(12)]
    best = _capture(sstore, "z", "The database runs on host nine.")
    assert max(crowd) < best  # by id alone it would come last
    assert _ids(sstore) == [best] + sorted(crowd)


def test_the_hybrid_index_breaks_ties_the_same_way(sstore):
    low = _capture(sstore, "a", "Reports go out last.")
    best = _capture(sstore, "z", "The database runs on host nine.")
    sstore.config_change("modules.hybrid-index", True)
    assert sstore.config["modules"]["hybrid-index"] is True
    assert _ids(sstore) == [best, low]


@pytest.mark.parametrize("hint", [{"hot": True}, {"importance": 1}])
def test_hints_outrank_the_matched_words(sstore, hint):
    hinted = _capture(sstore, "a", "Reports go out last.")
    longer = _capture(sstore, "b", "The database runs on host nine.")
    assert _ids(sstore) == [longer, hinted]
    _set_retrieval(sstore, hinted, hint)
    assert _ids(sstore) == [hinted, longer]


def test_more_matching_words_outrank_longer_ones(sstore):
    longer = _capture(sstore, "a", "The database runs on host nine.")
    more = _capture(sstore, "b", "Reports change last.")
    assert _ids(sstore) == [more, longer]


def test_the_same_matched_words_fall_to_the_id(sstore):
    a = _capture(sstore, "a", "The last database change was made in a hurry.")
    b = _capture(sstore, "b", "Last database change: databases, databases, databases.")
    assert _ids(sstore) == _ids(sstore, match="all") == [a, b]


def test_adding_records_cannot_reorder_ties(sstore):
    """Test 26 for the tie key. A rarity weight would fail here: the added
    records make "database" the commonest word in the store."""
    last = _capture(sstore, "a", "Reports go out last.")
    data = _capture(sstore, "b", "The database runs on host nine.")
    assert _ids(sstore) == [data, last]
    for n in range(8):
        _capture(sstore, "c%d" % n, "A database copy sits on shelf %d." % n)
    assert [rid for rid in _ids(sstore) if rid in (data, last)] == [data, last]
