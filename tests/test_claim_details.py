"""A note names what a claim states that its cited text does not contain
(claim_details.py). It informs a person; it never refuses."""
import time
from pathlib import Path

import pytest

from conftest import ACME_ROW, REGISTER, hand_write, selected_input, store_on, write_files
from tendmemory import claim_details, curate, inbox, proposals, review, review_html
from tendmemory.claim_details import LEAD, missing, note
from tendmemory.recordfile import split_record_file
from tendmemory.store import StoreError

ROOT = Path(__file__).resolve().parents[1]


def gap(claim, *texts, ref="docs/ops.md", select=None, valid_from=None):
    return missing(claim, [(t, ref, select) for t in texts], valid_from)


@pytest.mark.parametrize("claim, text, expected", [
    # numbers
    ("The limit is 600 requests per minute.", "Limit: 60 requests per minute.", ["600"]),
    ("The limit is 60 requests per minute.", "Limit: 600 requests per minute.", ["60"]),
    ("The quota is 1000 rows.", "Quota: 1,000 rows", []),
    ("The quota is 1,000 rows.", "Quota: 10000 rows", ["1,000"]),
    ("Retries stop after 3 attempts.", "Give up after three attempts.", []),
    ("The timeout is 30s.", "timeout=30", []),
    ("The timeout is 30s.", "timeout=300", ["30"]),
    ("Keep 05 backups.", "Keep 5 backups.", []),
    ("Uploads go to s3 as utf8.", "Uploads are stored in a bucket.", []),
    # versions
    ("CI runs Python 3.12.", "python-version: 3.11", ["3.12"]),
    ("CI needs version 3.", "python-version: 3.11", []),
    ("CI needs v3.", "python-version: 3.11", []),
    ("Allow 3 retries.", "python-version: 3.11", ["3"]),
    ("The limit is 60.", "limit: 60.0", []),
    ("Allow 3 retries.", "Requires package 3.0.0.", ["3"]),
    ("Allow 3.0 retries.", "Requires package 3.0.0.", ["3.0"]),
    ("The limit is 60.0.", "limit: 60", []),
    ("Use REV-2.0.", "rev2x0 is required", ["2.0"]),
    ("Use UTF-8.", "Save logs as utf8.", []),
    ("Use SHA-512.", "Digests are sha256.", ["512"]),
    ("CI runs Python 3.11.", "image: python3.11", []),
    ("Pin v2.10.", "version: 2.1", ["v2.10"]),
    ("Pin v2.10.", "version: 2.10", []),
    # dates
    ("The freeze starts on 5 October 2026.", "Freeze: 2026-10-05", []),
    ("The freeze starts on October 5th, 2026.", "Freeze: 2026-10-05", []),
    ("The freeze starts on 2026-10-06.", "Freeze: Oct 5, 2026", ["2026-10-06"]),
    ("The freeze starts on October 5.", "Freeze: 2026-10-05", []),
    ("The freeze starts on 5 October 2027.", "Freeze: 2026-10-05", ["5 October 2027"]),
    ("The freeze starts on October 5, 2026.", "Freeze: October 5", ["October 5, 2026"]),
    ("The freeze starts on October 5, 2026.", "2026 plan. Freeze: October 5", []),
    ("The freeze starts in 2026.", "Freeze: 2026-10-05", []),
    # a word or a date is not evidence for another number
    ("Keep 2 backups.", "Store the second copy offline.", ["2"]),
    ("Allow 1 retry.", "Retry once the queue drains.", ["1"]),
    ("Keep 1 replica.", "Use one of the buckets.", ["1"]),
    ("Retry 10 times.", "Retry one often.", ["10"]),
    ("Use 8 workers.", "Save logs as utf_8.", ["8"]),
    ("Fix issue 412.", "See issue-412.", []),
    ("Keep 3 copies.", "Upload to s3.", ["3"]),
    ("Use 8 workers.", "Save logs as utf8.", ["8"]),
    ("Retry 10 times.", "Freeze starts 2026-10-05.", ["10"]),
    # names from code
    ("Call `read`.", "def read_config():", ["read"]),
    ("Set `CACHE` to 90.", "CACHE_TTL: 90", ["CACHE"]),
    ("Run `make test`.", "make test-fast", ["make test"]),
    ("Edit deploy.yaml.", "See conf/deploy.yaml.", []),
    ("Edit deploy.yaml.", "See deploy.yaml.bak.", ["deploy.yaml"]),
    ("See example.com.", "See example.com.au for prices.", ["example.com"]),
    ("Override __init_sub__ here.", "class A:", ["__init_sub__"]),
    ("Set `CACHE_TTL` to 90.", "CACHE_TTL: 90", []),
    ("Set MAX_ROWS to 90.", "CACHE_TTL: 90", ["MAX_ROWS"]),
    ("Run `make test-fast`.", "Run make test.", ["make test-fast"]),
    ("Pass --dry-run first.", "Pass --force first.", ["--dry-run"]),
    ("The parser calls readConfig.", "def read_config():", ["readConfig"]),
    ("Edit deploy.yaml.", "Edit the deploy file.", ["deploy.yaml"]),
    # ordinary words are a paraphrase
    ("Nobody deploys on Fridays, e.g. before a holiday.", "No releases at the end of the week.", []),
    ("GitHub and macOS are supported.", "Works everywhere.", []),
])
def test_what_is_named(claim, text, expected):
    assert gap(claim, text) == expected


def test_the_file_name_and_selector_count_as_cited():
    select = {"kind": "json_path", "path": "$.limits.max_rows"}
    assert gap("max_rows in limits-2.json is 90.", "90", ref="conf/limits-2.json", select=select) == []


def test_any_one_source_is_enough_and_the_records_own_date_counts():
    assert gap("Two regions, 4 replicas.", "regions: two", "replicas: 4") == []
    assert gap("As of 2026-10-05 the limit is 60.", "limit 60", valid_from="2026-10-05") == []


def test_nothing_is_said_when_a_source_has_no_text_to_compare():
    assert note("The limit is 60.", []) is None
    assert note("The limit is 60.", [("limit 50", "a.md", None), (None, "https://example.com", None)]) is None


def test_the_note_is_short_and_printable():
    text = note("Use " + " ".join(str(n) for n in range(100, 110)) + " and `a\x1b[31mb" + "c" * 90 + "`.",
                [("nothing", "a.md", None)])
    assert text.startswith(LEAD) and "and 6 more" in text and text.isprintable() and len(text) < 300


@pytest.mark.parametrize("unit", ["x", "a_", "x.", "a/", "9", "1,000", "aB", "_", "1.", "http://", "--a", "May "])
def test_long_input_is_quick(unit):
    claim = unit * (100_000 // len(unit))
    start = time.perf_counter()
    gap(claim, claim[::-1])
    assert time.perf_counter() - start < 5


@pytest.mark.parametrize("text", ["Freeze: 5 apr\u0131l 2026", "Freeze: apr\u0131l 5, 2026"])
def test_a_month_matched_only_by_case_folding_is_no_date(text):
    # re.IGNORECASE matches a dotless i to i, and str.lower does not.
    assert gap(text, text) == []
    assert gap("The freeze starts on 2026-04-05.", text) == ["2026-04-05"]


def test_a_date_that_is_not_text_is_left_to_the_validator():
    assert note("The limit is 60.", [("limit 60", "a.md", None)], 20261005) is None


# the Acme row reads: migration, Pending, 2026-10-05
WRONG = "The Acme Hosting migration covers 40 servers."


def details(warnings):
    return [w for w in warnings if w.startswith(LEAD)]


def test_capture_warns_and_still_writes(sstore):
    result = sstore.capture(selected_input(claim=WRONG))
    assert details(result.warnings) == [LEAD + "40. Check them against the source"]
    assert result.path.exists()
    assert sstore.get(result.id).record["claim"] == WRONG


def test_todays_date_by_default_is_not_evidence(sstore):
    today = sstore.today().isoformat()
    claim = "The Acme Hosting migration stopped on %s." % today
    assert details(sstore.capture(selected_input(claim=claim)).warnings) == [
        LEAD + today + ". Check them against the source"]
    given = sstore.capture(selected_input(claim=claim, valid_from=today, subject="vendor/other"))
    assert not details(given.warnings)


def test_capture_is_silent_when_the_text_agrees(sstore):
    assert not details(sstore.capture(selected_input()).warnings)


def test_a_sensitive_capture_names_no_detail(sstore):
    found = details(sstore.capture(selected_input(claim=WRONG, sensitive=True)).warnings)
    assert found == [LEAD + "(withheld: sensitive record)"]


def test_a_pointer_is_not_compared(sstore):
    """A pointer's claim says where to look, not what is there."""
    result = sstore.capture(selected_input(
        claim="Read the register for the 40 server migration.", mode="pointer",
        pointer={"ref": "ops/approvals.md", "select": dict(ACME_ROW), "deref": "required", "max_tokens": 200}))
    assert not details(result.warnings)


def test_the_inbox_shows_no_sensitive_draft(tmp_path, clock, src):
    """So its note has nothing to withhold."""
    several = store_on(tmp_path, clock, src, writers="several")
    draft = several.capture(selected_input(claim=WRONG, sensitive=True))
    assert details(draft.warnings) == [LEAD + "(withheld: sensitive record)"]
    with pytest.raises(StoreError):
        inbox.show(several, draft.path.name)


def test_the_inbox_shows_no_pointer_draft(tmp_path, clock, src):
    """So its note has no pointer to skip."""
    several = store_on(tmp_path, clock, src, writers="several")
    draft = several.capture(selected_input(
        claim="Read the register for the 40 server migration.", mode="pointer",
        pointer={"ref": "ops/approvals.md", "select": dict(ACME_ROW), "deref": "required", "max_tokens": 200}))
    with pytest.raises(StoreError):
        inbox.show(several, draft.path.name)


def test_the_inbox_shows_it_and_the_review_digest_covers_it(tmp_path, clock, src):
    several = store_on(tmp_path, clock, src, writers="several")
    draft = several.capture(selected_input(claim=WRONG))
    plan = inbox.show(several, draft.path.name)
    assert plan["claim_details"] == LEAD + "40. Check them against the source"
    bare = {k: v for k, v in plan.items() if k not in ("claim_details", "review_sha256")}
    assert inbox.digest(bare) != plan["review_sha256"]


def test_the_inbox_does_not_count_a_default_date_either(tmp_path, clock, src):
    several = store_on(tmp_path, clock, src, writers="several")
    today = several.today().isoformat()
    draft = several.capture(selected_input(claim="The Acme Hosting migration stopped on %s." % today))
    assert details(draft.warnings) == [inbox.show(several, draft.path.name)["claim_details"]]


def _superseded(store, claim):
    rid = store.capture(selected_input()).id
    return curate.curate(store, "rot", proposals=[{
        "action": "supersede", "target": rid, "base_sha256": proposals.record_digest(store, rid),
        "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}], "valid_to": "2026-12-07",
        "successor": {"claim": claim}}], model="example").run


@pytest.mark.parametrize("claim, named", [(WRONG, True), ("The Acme Hosting migration was approved.", False)])
def test_review_shows_it_beside_a_proposed_claim(tmp_path, clock, src, claim, named, capsys):
    store = store_on(tmp_path, clock, src, "minimal")
    store.config_change("modules.ui", True)
    write_files(src, {"ops/approvals.md": REGISTER})
    first = store.capture(selected_input(subject="vendor/other"))
    assert first.path.exists()
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    run = _superseded(store, claim)
    for text in (review.show(store, run), review.show(store, run, "diff"), review_html.render(store, run)):
        assert (LEAD in text) is named, text


def test_a_sensitive_note_names_nothing():
    text = claim_details.withheld(LEAD + "600. Check them against the source")
    assert "600" not in text and "withheld" in text
    assert claim_details.withheld("another warning 600") == "another warning 600"


def test_review_says_nothing_about_a_span_it_withholds(tmp_path, clock, src):
    """A note on a hidden span would tell the reader what it contains."""
    store = store_on(tmp_path, clock, src, "minimal")
    write_files(src, {"ops/whole.md": "The limit is 600.\n"})
    evidence = {"ref": "ops/whole.md", "select": {"kind": "whole"}}
    evidence["sha256"] = store._capture_selection(
        "source 1", evidence["ref"], evidence["select"], store.source_root()).sha256
    assert review_html.span_view(store, evidence)[0] == "withheld"
    for claim in ("The limit is 600.", "The limit is 700."):
        item = {"action": "supersede", "evidence": [evidence], "successor": {"claim": claim}}
        assert review.claim_note(store, item) is None


@pytest.mark.parametrize("claim, warned", [
    ("No: changes merged without review.", True),
    ("Do not merge a change without review.", False),
    ("No change merges without review.", False),
])
def test_lint_notes_a_rule_that_opens_with_a_bare_no(standard, claim, warned):
    """Rules are written by hand: capture cannot make one."""
    rule, _ = split_record_file((ROOT / "examples/records/cross-family-code-review.md").read_text(encoding="utf-8"))
    assert rule["type"] == "procedural"
    hand_write(standard, "records", dict(rule, claim=claim))
    assert any('bare "No:"' in w for w in standard.lint().warnings) is warned


def test_only_a_rule_gets_the_wording_note():
    assert claim_details.rule_note("No: the vendor declined.", "semantic") is None


def test_the_published_rate_is_the_measured_one():
    import importlib.util
    spec = importlib.util.spec_from_file_location("measure", ROOT / "eval/tools/claim_details.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    named, compared = tool.measure()
    text = " ".join((ROOT / "docs/INBOX.md").read_text(encoding="utf-8").split())
    assert "%d of %d" % (len(named), compared) in text
