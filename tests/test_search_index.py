"""An optional single-call index changes relevance, never eligibility."""
from datetime import timedelta

import pytest

from conftest import basic_input, git, selected_input
from tendmemory.recall import _Search, recall, recall_many
from tendmemory.search_index import SearchIndex
from tendmemory.store import Eligibility, SourceInput


def row(rid, claim="", **fields):
    return rid, Eligibility(dict(claim=claim, **fields), None, [], authority="agent_report")


def scores(rows, query="", subject=None, match="any"):
    search = _Search(query, subject, match)
    hits = SearchIndex(rows).matches(search, rows)
    return {rid: score for rid, _, score in hits}


@pytest.mark.parametrize("match", ["any", "all"])
@pytest.mark.parametrize("query,subject", [
    ("", "ops"), ("ops/ac", None), ("CAFÉ", "ops/acme"), ("failed", "ops"),
    ("OPS/ACME/", None), ("Straße 東京", None), ("first café", "ops"),
    ("unknown", None), ("cafe", None), ("first 東京", "ops/acme"),
    ("東京", None), ("café STRASSE", None), ("OPS", "ops-one"), ("the/foo", None), ("planes planned", None), ("use", None), ("din dine", None),
])
def test_postings_preserve_all_and_only_lexical_matches(query, subject, match):
    rows = [
        row("one", "First Cafe\u0301 visit", subject="ops/acme", entities=["Straße"]),
        row("two", "Second visit", subject="ops/acme/asia", entities=["東京"]),
        row("three", "CAFÉ", subject="ops/acme-hosting", entities=["東京 Straße"]),
        row("four", "first 東京", subject="ops/acme/other", sensitive=True),
        row("five", "failed", subject="ops-one", entities=["search"]),
        row("six", "The planned visit", subject="the/foobar"),
        row("seven", "A plane used for dining", subject="ops-one"),
    ]
    search = _Search(query, subject, match)
    expected = [rid for rid, found in rows if search.score(found.record) > 0]
    assert list(scores(rows, query, subject, match)) == expected
    if query == "the/foo" and match == "any":
        assert "six" in expected


def test_phrase_boundaries_normalization_and_entity_match():
    rows = [
        row("separate", "Café by the river"),
        row("together", "See Café, River and the park"),
        row("reverse", "River café"),
        row("partial", "Café riverfront and a river"),
        row("exact", entities=["CAFÉ river"]),
        row("repeated", entities=["café river", "CAFÉ river"]),
        row("longer", entities=["café river terminal"]),
        row("cross", entities=["café", "river"]),
    ]
    ranks = scores(rows, "cafe\u0301 RIVER")
    assert ranks["exact"] == ranks["repeated"] > ranks["longer"] > ranks["cross"]
    assert ranks["together"] > ranks["separate"] == ranks["reverse"] == ranks["partial"]
    assert scores(rows, "cafe river")["exact"] == scores(rows, "river")["exact"]


def test_stage_and_date_are_only_tie_breakers_for_episodic_hits():
    def event(rid, stage, date):
        return row(rid, "Release briefing", type="episodic", valid_from=date, event_stage=stage)

    rows = [
        event("plan", "planned", "2026-09-01"), event("done", "done", "2026-08-01"),
        event("cancel", "cancelled", "2026-07-01"), event("idea", "considered", "2026-06-01"),
        row("semantic", "Release briefing", type="semantic", valid_from="2026-08-01"),
    ]
    assert len(set(scores(rows, "release").values())) == 1
    assert len(set(scores(rows, "release planned completed").values())) == 1
    for cue, winner in [("upcoming", "plan"), ("completed", "done"), ("canceled", "cancel"),
                        ("considered", "idea"), ("upcoming 2026-08-01", "done")]:
        ranks = scores(rows, cue + " release")
        assert max(ranks, key=ranks.get) == winner
    assert not scores(rows, "2026-08-01")
    assert not scores(rows, "upcoming release", match="all")
    rows.append(row("more", "Upcoming release briefing"))
    ranks = scores(rows, "upcoming release 2026-09-01")
    assert ranks["more"] > ranks["plan"]


def test_no_sensitive_ineligible_or_query_tokens_retained():
    private = row("opaque", "privatecanary", subject="sensitive/name", entities=["privateword"],
                  sensitive=True)
    blocked = row("blocked", "expiredcanary")
    blocked[1].reasons.append("expired")
    rows = [private, blocked, row("open", "public")]
    index = SearchIndex(rows)
    assert set(index._postings) == {"public"}
    assert [rid for rid, _, _ in index.matches(_Search("privatecanary querycanary"), rows)] == ["opaque"]
    assert not list(index.matches(_Search("expiredcanary"), rows))
    assert not list(index.matches(_Search("", subject="sensitive/no"), rows))
    assert all(s not in repr(vars(index)) for s in (
        "privatecanary", "privateword", "expiredcanary", "opaque", "sensitive", "querycanary",
    ))
    with pytest.raises(ValueError, match="same eligible snapshot"):
        list(index.matches(_Search("public"), list(reversed(rows))))


def test_sparse_postings_prune_candidates_and_never_consume_a_lookup():
    rows = [row(str(i), f"release {i}") for i in range(10_000)]
    index = SearchIndex(rows)

    class Probe(_Search):
        count = 0

        def score(self, record):
            self.count += 1
            return super().score(record)

    for query, match in [("release 8888", "all"), ("8888", "any"), ("release 8888", "all")]:
        probe = Probe(query, match=match)
        assert [rid for rid, _, _ in index.matches(probe, rows)] == ["8888"]
        assert probe.count == 1


def ids(result):
    return [entry["id"] for entry in result.entries]


def test_index_off_then_on_then_off_and_untrusted_independence(standard):
    other = standard.capture(basic_input(id="aaa", subject="area/one", claim="Lane or river."))
    exact = standard.capture(basic_input(id="zzz", subject="area/two", claim="River lane."))
    assert ids(recall(standard, "river lane")) == [other.id, exact.id]
    standard.config_change("modules.hybrid-index", True)
    assert ids(recall(standard, "river lane")) == [exact.id, other.id]
    external = standard.capture(basic_input(
        subject="river/lane", entities=["river lane"], claim="River lane.",
        sources=[SourceInput(ref="https://forum.example.com/t/1", channel="external")]))
    result = recall(standard, "river lane")
    assert ids(result) == [exact.id, other.id, external.id]
    assert result.entries[-1]["section"] == "untrusted"
    standard.config_change("modules.hybrid-index", False)
    assert ids(recall(standard, "river lane")) == [other.id, exact.id, external.id]


def test_batch_builds_once_with_shared_budgets(sstore, monkeypatch):
    sstore.config_change("modules.hybrid-index", True)
    match = sstore.capture(selected_input())
    sstore.capture(selected_input(subject="other/acme", hot=True))
    original = SearchIndex.__init__
    sizes = []

    def counted(self, eligible):
        original(self, eligible)
        sizes.append(len(eligible))

    monkeypatch.setattr(SearchIndex, "__init__", counted)
    head = git(sstore.root, "rev-parse", "HEAD")
    results = recall_many(sstore, ["absent", "acme pending", "", "pending acme"],
                          subject="vendor", match="all", token_budget=2400, read_budget=1)
    assert sizes == [2]
    assert [ids(result) for result in results] == [[], [match.id], [match.id], [match.id]]
    assert [result.reads_left for result in results] == [1, 0, 0, 0]
    assert [result.entries[0]["read_state"] for result in results[1:]] == [
        "verified", "unverifiable", "unverifiable",
    ]
    assert results[1].token_budget == 800
    limited = recall_many(sstore, ["acme", "pending"], token_budget=0)
    assert all(not result.entries and result.omitted == 2 for result in limited)
    assert sizes == [2, 2]
    assert git(sstore.root, "rev-parse", "HEAD") == head


def test_batch_rechecks_locked_and_expired_records(standard, monkeypatch, tmp_path, clock):
    standard.config_change("modules.hybrid-index", True)
    private = standard.capture(basic_input(subject="ops/secret", claim="Visit the 北口 gate.", sensitive=True))
    other = standard.capture(basic_input(subject="ops/ordinary", volatility="fast"))
    original = SearchIndex.__init__
    indexed = []

    def inspect(self, eligible):
        original(self, eligible)
        indexed.append(set(self._postings))

    monkeypatch.setattr(SearchIndex, "__init__", inspect)
    hits, = recall_many(standard, ["北口"], subject="ops")
    assert ids(hits) == [private.id]
    assert "北口" not in indexed[0] and "secret" not in indexed[0] and "ordinary" in indexed[0]
    monkeypatch.setenv("TENDMEM_KEY_DIR", str(tmp_path / "other-keys"))
    locked, scope = recall_many(standard, ["北口", ""], subject="ops")
    assert ids(locked) == [] and ids(scope) == [other.id]
    clock.state["now"] += timedelta(days=40)
    expired = recall(standard, "ordinary", token_budget=0)
    assert not expired.entries and not expired.omitted
    assert indexed == [indexed[0], indexed[0], set()]
