"""Keyword search, subtree browsing and the existing read boundaries."""
import json
from datetime import timedelta

import pytest

from conftest import basic_input, selected_input
from tendmemory.cli import EXIT_REFUSED, main
from tendmemory.recall import _Search, recall, render_result, score, words
from tendmemory.store import SourceInput


def ids(result):
    return [entry["id"] for entry in result.entries]


def test_unicode_words_do_not_split_on_accents_or_combining_marks():
    assert words("make_test-fast.42") == ["make", "test", "fast", "42"]
    assert words("CAFÉ, Cafe\u0301 Straße…東京 नमस्ते κόσμος") == [
        "café", "café", "strasse", "東京", "नमस्ते", "κόσμοσ"]
    assert words("〰️ ‼️ ++") == []
    assert score({"claim": "naïve café"}, "na ve caf cafe") == 0
    assert score({"claim": "naïve café"}, "NAÏVE café Cafe\u0301") == 4


def test_query_weights_and_path_bonus():
    record = {"subject": "project/infra", "entities": ["Infra", "Infra Tools"], "claim": "Use infra tools."}
    assert score(record, "Infra infra") == 3
    assert score(record, "tools") == 2
    assert score(record, " PROJECT/INFRA ") == 16
    assert score(record, "project/in") == 13
    assert score(record, "/") == 0


@pytest.mark.parametrize("typed, stored", [
    ("commits", "commit"), ("committed", "committing"), ("policies", "policy"), ("releases", "released"),
    ("planned", "plan"), ("caching", "cached"), ("boxes", "box"), ("processes", "process"), ("called", "call"),
    ("approvals", "approval"), ("approved", "approve"), ("carried", "carry"), ("caches", "cache"), ("planes", "plane"),
    ("used", "use"), ("using", "uses"), ("hoped", "hope"), ("hopped", "hop"), ("dining", "dine"),
    ("typed", "type"), ("fixed", "fix"), ("deployed", "deploy"), ("limited", "limit"), ("scheduled", "schedule")])
def test_common_english_endings_match_both_ways(typed, stored):
    assert score({"claim": stored}, typed) == score({"claim": typed}, stored) == 2


@pytest.mark.parametrize("typed, stored", [
    ("status", "statue"), ("bus", "bu"), ("red", "r"), ("string", "str"), ("cafés", "café"),
    ("v2s", "v2"), ("approval", "approve"), ("needs", "nee"),
    ("plan", "plane"), ("news", "new"), ("evening", "even"),
    ("hoped", "hop"), ("dining", "din"), ("planed", "plan")])
def test_different_words_stay_different(typed, stored):
    assert score({"claim": stored}, typed) == 0


def test_filler_is_dropped_only_when_other_words_are_left():
    record = {"claim": "Who should review the change: the owner."}
    assert score(record, "who should the") == 6
    assert score(record, "who should approve the invoice") == 0
    assert score({"claim": "Do not deploy on Friday."}, "is it not") == 2


@pytest.mark.parametrize("word", ["before", "after", "only", "if", "not", "no", "until", "all"])
def test_words_that_change_the_meaning_still_count(word):
    assert score({"claim": f"Deploy {word} review."}, f"deploy {word} review") == 6
    assert score({"claim": "Deploy review."}, f"deploy {word} review") == 4


def test_match_all_still_requires_every_typed_word(standard):
    standard.capture(basic_input(claim="Reviews close on Friday."))
    assert recall(standard, "the review", match="any").entries
    assert not recall(standard, "the review", match="all").entries
    # Two words that look alike are still two words.
    assert score({"claim": "plan"}, "plan plane") == 2
    assert _Search("hope hop", match="all").score({"claim": "hoped"}) == 0
    assert not recall(standard, "review news close new", match="all").entries
    assert recall(standard, "review closed", match="all").entries


def test_more_of_the_question_beats_one_word_in_every_field(standard):
    everywhere = standard.capture(basic_input(subject="ops/hosting", entities=["Hosting"], claim="Hosting is paid."))
    answer = standard.capture(basic_input(subject="ops/vendors", claim="Corvane hosting contracts renew in May."))
    question = "when do the hosting contracts renew"
    assert ids(recall(standard, question)) == [answer.id, everywhere.id]
    # The question alone shares no word with the answer. Alternatives in the same search find it.
    assert not recall(standard, "who looks after our servers").entries
    assert ids(recall(standard, "who looks after our servers vendor hosting contract"))[0] == answer.id


def test_an_empty_search_suggests_other_words_but_an_empty_subtree_does_not(standard):
    assert "Try other words" in render_result(recall(standard, "zebra"))
    assert "Try other words" not in render_result(recall(standard, subject="zebra"))


def test_match_all_across_fields_preserves_original_text_and_order(standard):
    hit = standard.capture(basic_input(subject="docs/paris", entities=["Straße"],
                                       claim="Meet at Cafe\u0301 in the morning."))
    other = standard.capture(basic_input(subject="docs/london", claim="Use the café entrance."))
    query = "Paris STRASSE CAFÉ café"
    assert ids(recall(standard, query)) == [hit.id, other.id]
    result = recall(standard, query, subject="docs", match="all")
    assert ids(result) == [hit.id]
    assert result.as_json()["query"] == query
    assert "Cafe\u0301" in result.entries[0]["claim"]
    assert not recall(standard, "london paris", match="all").entries


def test_browse_by_complete_path_segments_keeps_trust_and_hint_order(standard):
    exact = standard.capture(basic_input(subject="ops/acme"))
    child = standard.capture(basic_input(subject="ops/acme/deploy", hot=True))
    standard.capture(basic_input(subject="ops/acme-hosting/deploy", hot=True))
    external = standard.capture(basic_input(
        subject="ops/acme/other", sources=[SourceInput(ref="https://forum.example.com/t/1", channel="external")],
        claim="Use quick test."))
    result = recall(standard, subject="OPS/ACME/")
    assert ids(result) == [child.id, exact.id, external.id]
    assert result.entries[-1]["section"] == "untrusted"
    assert result.query == ""
    assert ids(recall(standard, "quick test", subject="ops/acme", match="all")) == ids(result)
    assert ids(recall(standard, subject="ops/acme/deploy")) == [child.id]
    assert not recall(standard, subject="ops/ac").entries


def test_filters_before_source_comparisons_and_token_budget(sstore):
    sstore.capture(selected_input(subject="ops/acme", hot=True))
    wanted = sstore.capture(selected_input(subject="vendor/acme"))
    result = recall(sstore, "acme pending", subject="vendor", match="all", read_budget=1)
    assert ids(result) == [wanted.id]
    assert result.entries[0]["read_state"] == "verified"
    assert result.reads_left == 0
    tiny = recall(sstore, subject="vendor", token_budget=0)
    assert not tiny.entries and tiny.omitted == 1
    assert "no eligible record matched" not in render_result(tiny)
    assert "1 matching record omitted by the 0-token budget" in render_result(tiny)


def test_scope_does_not_count_locked_or_expired_records(standard, monkeypatch, tmp_path, clock):
    private = standard.capture(basic_input(subject="ops/private", claim="Use the 北口 exit.", sensitive=True))
    other = standard.capture(basic_input(subject="ops/public", volatility="fast"))
    monkeypatch.setenv("TENDMEM_SESSION", "filtered")
    assert ids(recall(standard, "北口", subject="ops")) == [private.id]
    # A filtered read of a sensitive record logs just its opaque ID.
    receipt = standard.root / ".local" / "reads" / "filtered.jsonl"
    assert json.loads(receipt.read_text(encoding="utf-8")) == {"id": private.id}
    monkeypatch.setenv("TENDMEM_KEY_DIR", str(tmp_path / "other-keys"))
    assert ids(recall(standard, subject="ops")) == [other.id]
    assert not recall(standard, "北口", subject="ops").entries
    clock.state["now"] += timedelta(days=40)
    result = recall(standard, subject="ops", token_budget=0)
    assert not result.entries and not result.omitted
    assert "no eligible record matched" in render_result(result)


def test_scoping_does_not_hide_an_open_flag_or_reveal_a_withheld_citation(sstore, clock):
    from test_open_flag import contradiction, two_rules

    a, b = two_rules(sstore, b_volatility="fast")
    contradiction(sstore, a, b)
    before = recall(sstore, "always squash", subject="git/merge", match="all")
    assert ids(before) == [a] and "open flag" in before.entries[0]["labels"]
    clock.state["now"] += timedelta(days=40)
    after = recall(sstore, subject="git/merge")
    assert ids(after) == [a] and "open flag" not in after.entries[0]["labels"]


@pytest.mark.parametrize("subject", ["", "/", "/ops", "ops//", ".", "ops/..", "vendor/*", "ops here",
                                     "foo\\bar", "a" * 161, "東京", True])
def test_invalid_scope_never_turns_into_an_unfiltered_search(subject):
    with pytest.raises(ValueError, match="subject"):
        recall(None, "hello", subject=subject)


def test_invalid_queries_never_turn_into_browsing():
    with pytest.raises(ValueError, match="at least one word"):
        recall(None, "")
    for query in (None, "  ", "!!!", "\u0301"):
        with pytest.raises(ValueError, match="at least one word"):
            recall(None, query, subject="project")
    with pytest.raises(ValueError, match="match"):
        recall(None, "hi", match="either")


def test_cli_word_and_scope_filters(standard, capsys):
    hit = standard.capture(basic_input(subject="docs/team", claim="Meet in 東京.", volatility="static"))
    standard.capture(basic_input(subject="docs/ops", claim="Meet online.", volatility="static"))
    cmd = ["--store", str(standard.root), "recall"]
    assert main(cmd + ["--subject", "docs", "--match", "all", "--json", "meet", "東京"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["query"] == "meet 東京"
    assert [r["id"] for r in data["results"]] == [hit.id]
    assert main(cmd + ["--subject", "docs/team"]) == 0
    text = capsys.readouterr().out
    assert "東京" in text and "online" not in text
    for flags in (["--hot", "--subject", "docs"], ["--hot", "--match", "all"], ["--subject", "docs/*"]):
        assert main(cmd + flags) == EXIT_REFUSED
        captured = capsys.readouterr()
        assert not captured.out and "refused:" in captured.err
