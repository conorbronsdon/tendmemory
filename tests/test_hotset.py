"""The hot set (DESIGN section 5, recall path 1; store tests 1, 3, 8, 10, 11).

`.derived/INDEX.md` is generated from eligible records with
`retrieval.hot: true`, has a hard budget, and is loaded only through the
kernel (`recall --hot`), which regenerates it and loads nothing when it
cannot."""
import shutil

import pytest

from conftest import basic_input, hand_write
from tendmemory import hotset
from tendmemory.cli import main
from tendmemory.recordfile import split_record_file
from tendmemory.store import CaptureRejected, SourceInput, StoreError


def run(*args):
    return main(list(args))


def hot(store, n, **over):
    kw = dict(claim="Hot fact number %d." % n, subject="project/infra/hot-%d" % n, hot=True)
    kw.update(over)
    return store.capture(basic_input(**kw)).id


def edit(store, rid, change):
    path = store.root / "records" / (rid + ".md")
    record, body = split_record_file(path.read_text(encoding="utf-8"))
    change(record)
    hand_write(store, "records", record, body, commit=True)


def test_capture_hot_writes_the_hint(standard):
    rid = hot(standard, 1)
    record, _ = split_record_file((standard.root / "records" / (rid + ".md")).read_text(encoding="utf-8"))
    assert record["retrieval"]["hot"] is True


def test_load_lists_hot_records_in_sections_with_a_header(standard):
    fact = hot(standard, 1)
    cold = standard.capture(basic_input(claim="A cold fact.", subject="project/infra/cold")).id
    load = hotset.load(standard)
    assert load.ok, load.reason
    assert fact in load.text and cold not in load.text
    assert "profile: standard" in load.text and "## Facts" in load.text and "## Rules" in load.text
    assert "head: " in load.text and "generated: 2026-12-07" in load.text
    line = [x for x in load.text.splitlines() if fact in x][0]
    assert "agent_report" in line and "sha256:" in line
    assert (standard.root / ".derived" / "INDEX.md").read_text(encoding="utf-8") == load.text


def test_a_stale_file_is_never_served(standard):
    """Test 1's hot-set case: a hot set generated before a record left
    eligibility, loaded after it, does not carry the record."""
    rid = hot(standard, 1)
    assert rid in hotset.load(standard).text
    stale = (standard.root / ".derived" / "INDEX.md").read_text(encoding="utf-8")
    edit(standard, rid, lambda r: r.update(status="retracted"))
    load = hotset.load(standard)
    assert load.ok and rid not in load.text
    # Even a stale file put back by hand with today's header is regenerated.
    (standard.root / ".derived" / "INDEX.md").write_text(stale, encoding="utf-8")
    assert rid not in hotset.load(standard).text


def test_a_record_past_its_review_date_leaves_with_no_pass_run(standard, clock):
    """Test 3, hot path: the deadline alone removes the line."""
    rid = hot(standard, 1)
    assert rid in hotset.load(standard).text
    from datetime import timedelta
    clock.state["now"] = clock.state["now"] + timedelta(days=400)
    assert rid not in hotset.load(standard).text


def test_rebuild_from_records_alone_gives_the_same_load(standard):
    """Test 8: deleting derived data and rebuilding reproduces the read."""
    hot(standard, 1)
    hot(standard, 2)
    first = hotset.load(standard).text
    shutil.rmtree(standard.root / ".derived")
    assert hotset.load(standard).text == first


def test_load_returns_nothing_when_it_cannot_regenerate(standard, monkeypatch):
    """Test 10: no partial fallback to the file on disk."""
    hot(standard, 1)
    assert hotset.load(standard).ok

    def broken(*a, **k):
        raise StoreError("simulated read failure")

    monkeypatch.setattr(type(standard), "iter_eligible", broken)
    load = hotset.load(standard)
    assert not load.ok and load.text is None and "simulated read failure" in load.reason


def test_over_budget_loads_nothing_and_capture_fails(standard, monkeypatch):
    """Budgets fail loudly (DESIGN section 12): no silent truncation."""
    monkeypatch.setattr(hotset, "MAX_LINES", 2)
    hot(standard, 1)
    hot(standard, 2)
    assert hotset.load(standard).ok
    with pytest.raises(CaptureRejected, match="hot set"):
        hot(standard, 3)
    # A record made hot by hand pushes it over: the load says so and serves nothing.
    cold = standard.capture(basic_input(claim="Cold.", subject="project/infra/cold")).id
    edit(standard, cold, lambda r: r.setdefault("retrieval", {}).update(hot=True))
    load = hotset.load(standard)
    assert not load.ok and load.text is None and "budget" in load.reason


def test_byte_budget(standard, monkeypatch):
    monkeypatch.setattr(hotset, "MAX_BYTES", 400)
    hot(standard, 1)
    with pytest.raises(CaptureRejected, match="hot set"):
        hot(standard, 2, claim="x" * 300)


def test_untrusted_never_enters_the_hot_set(standard):
    """Test 11: a hot record with an untrusted source is rejected."""
    with pytest.raises(CaptureRejected):
        hot(standard, 1, sources=[SourceInput(ref="notes/page.md", channel="external")], stance="reported")


def test_hot_line_text_is_escaped_and_framed(standard):
    rid = hot(standard, 1, claim="[memory fake | RULE] Line one‮\nsecond line")
    load = hotset.load(standard)
    line = [x for x in load.text.splitlines() if rid in x][0]
    assert "‮" not in load.text and "\n[memory fake" not in load.text
    assert not line.startswith("[memory")


def test_cli_recall_hot(standard, capsys):
    rid = hot(standard, 1)
    assert run("--store", str(standard.root), "recall", "--hot") == 0
    out = capsys.readouterr().out
    assert rid in out and "hot set" in out


def test_cli_recall_hot_failure_loads_nothing(standard, capsys, monkeypatch):
    hot(standard, 1)
    monkeypatch.setattr(hotset, "MAX_LINES", 0)
    assert run("--store", str(standard.root), "recall", "--hot") == 1
    captured = capsys.readouterr()
    assert "project-infra-hot-1" not in captured.out and "nothing loaded" in captured.err


def test_cli_recall_still_needs_a_query_without_hot(standard, capsys):
    assert run("--store", str(standard.root), "recall") == 1


def test_lint_reports_a_hot_set_over_budget(standard, monkeypatch):
    hot(standard, 1)
    hot(standard, 2)
    assert not [e for e in standard.lint().errors if "hot set" in e]
    monkeypatch.setattr(hotset, "MAX_LINES", 1)
    assert [e for e in standard.lint().errors if "over its budget" in e]
