"""Edge cases from the 2026-12-09 nightly review: inputs that raised instead
of failing closed."""
from tendmemory import selectors
from tendmemory.store import valid_id


def test_record_id_with_a_trailing_newline_is_not_valid():
    assert valid_id("corvane-approval-pending")
    assert not valid_id("corvane-approval-pending\n")


def test_json_path_with_an_invalid_escape_is_not_a_path():
    assert selectors.parse_path('$["\\x"]') is None
    assert selectors.parse_path('$["\\u12"]') is None
    assert selectors.parse_path('$["a\\"b"]') == ['a"b']


def test_deeply_nested_source_is_a_no_match_not_a_crash():
    text = "status: " + "[" * 1000 + "]" * 1000 + "\n"
    sel = selectors.select(text, {"kind": "json_path", "path": "$.status"}, "svc.yaml")
    assert not sel.ok
