"""A json_path span carries its value's type (issue 17).

The span of every json_path value is its JSON encoding, strings included,
so a value that changes between a boolean and the string "true" (or 1 and
"1", null and "null", a mapping and a string holding its JSON text) changes
the span digest and no longer reads as verified."""
import json

import pytest

from tendmemory import selectors as sel
from tendmemory.spans import span_digest


def _span(doc, path="$.v", hint="cfg/x.yaml"):
    found = sel.select(doc, {"kind": "json_path", "path": path}, hint)
    assert found.ok, found.reason
    return found


@pytest.mark.parametrize("typed, text", [
    ("v: 1\n", "v: '1'\n"),
    ("v: true\n", "v: 'true'\n"),
    ("v: null\n", "v: 'null'\n"),
    ("v: 1.5\n", "v: '1.5'\n"),
    ("v: {a: 1}\n", "v: '{\"a\":1}'\n"),
    ("v: [1, 2]\n", "v: '[1,2]'\n"),
])
def test_a_value_and_the_string_of_its_text_differ(typed, text):
    assert span_digest(_span(typed).span) != span_digest(_span(text).span)


@pytest.mark.parametrize("typed, text", [
    ('{"v": 1}', '{"v": "1"}'),
    ('{"v": true}', '{"v": "true"}'),
    ('{"v": null}', '{"v": "null"}'),
])
def test_the_same_holds_for_json(typed, text):
    assert span_digest(_span(typed, hint="x.json").span) != span_digest(_span(text, hint="x.json").span)


def test_a_string_span_is_its_json_text_and_the_value_stays_the_string():
    found = _span("v: open\n")
    assert found.span == '"open"'
    assert found.value == "open"  # what a pointer returns is unchanged
    found = _span('{"v": "café"}', hint="x.json")
    assert found.span == '"caf\\u00e9"' and found.value == "café"


@pytest.mark.parametrize("a, b", [
    ("v: 0x10\n", "v: 16\n"),
    ("v: 1_000\n", "v: 1000\n"),
    ("v: yes\n", "v: true\n"),
    ("v: ~\n", "v: null\n"),
])
def test_scalars_still_hash_as_their_canonical_value(a, b):
    assert _span(a).span == _span(b).span


def test_crlf_and_lf_copies_of_a_block_scalar_give_one_digest():
    lf = "v: |\n  line one\n  line two\n"
    assert span_digest(_span(lf).span) == span_digest(_span(lf.replace("\n", "\r\n")).span)


def test_a_date_and_its_quoted_string_still_share_a_span():
    """Choice 27: a YAML date is the string the file gives it."""
    assert _span("v: 2026-12-08\n").span == _span("v: '2026-12-08'\n").span == '"2026-12-08"'


def test_a_merge_reads_as_the_merged_mapping():
    """A merge key with an inline mapping (no alias) is read as YAML defines
    it: the merged mapping. It shares a span with the same mapping written
    out, as 0x10 shares one with 16: the value is the same."""
    merged = _span("v: {<<: {a: 1}, b: 2}\n").span
    assert merged == _span("v: {a: 1, b: 2}\n").span == json.dumps({"a": 1, "b": 2}, separators=(",", ":"))


def test_a_pointer_still_returns_the_plain_string(sstore, src):
    """recall's resolved text is Selection.value, which is unchanged."""
    from conftest import commit_files
    from tendmemory.recall import recall
    from tendmemory.store import CaptureInput, SourceInput

    commit_files(src, {"cfg/release.yaml": "state: open\n"}, "release state")
    sstore.capture(CaptureInput(
        claim="Whether release 2.4 ships is decided by the release state file; read it.",
        subject="project/infra/release-2-4/state-pointer", mode="pointer",
        sources=[SourceInput(ref="cfg/release.yaml", select={"kind": "json_path", "path": "$.state"})],
        pointer={"ref": "cfg/release.yaml", "select": {"kind": "json_path", "path": "$.state"}},
        invalidated_if=[{"kind": "event", "detail": "The release file moves."}]))
    entry = recall(sstore, "release state", resolve_pointers=True).entries[0]
    assert entry["resolved"]["text"] == "open"
    record = sstore.load(entry["id"])[1]
    assert record["sources"][0]["sha256"] == span_digest('"open"')
