"""A value changing type must not silently renew a memory (#17)."""
import hashlib
import json

import pytest

from conftest import commit_files, selected_input
from tendmemory import checks, curate, inbox, selectors
from tendmemory.checking import check_since
from tendmemory.reader import Read
from tendmemory.restore import _digest_checked
from tendmemory.spans import span_digest
from tendmemory.store import SourceInput, StoreError

SELECT = {"kind": "json_path", "path": "$.state"}


def pick(value):
    return selectors.select(json.dumps({"state": value}), SELECT, "state.json")


@pytest.mark.parametrize("value", [True, False, 0, -4, 2.5, 1e-9, None, [1, "a"], {"a": "café"}])
def test_display_text_stays_the_same_but_type_is_bound(value):
    parsed = pick(value)
    string = pick(parsed.span)
    assert parsed.value == parsed.span == string.value == string.span
    assert len({parsed.sha256, string.sha256, span_digest(parsed.span)}) == 3
    for result in (parsed, string):
        source = {"select": SELECT, "quote": result.span, "sha256": result.sha256}
        assert _digest_checked({"sources": [source]})
        assert not _digest_checked({"sources": [dict(source, quote="other")]})


def test_hand_computed_and_legacy_checks():
    assert pick(True).sha256 == hashlib.sha256(b"\xfftend-json-1:v\x00true").hexdigest()
    assert pick("true").sha256 == hashlib.sha256(b"\xfftend-json-1:s\x00true").hexdigest()
    assert pick("true  ").sha256 == pick("true").sha256
    assert pick("pending").sha256 == span_digest("pending")
    assert selectors.select("true", {"kind": "whole"}).sha256 == span_digest("true")
    old = {"select": SELECT, "ref": "state.json", "quote": "true", "sha256": span_digest("true")}
    assert not _digest_checked({"sources": [old]})
    for value in [True, "true"]:
        check = checks.compare(old, Read(json.dumps({"state": value})))
        assert check.outcome == "failed" and "type" in check.reason
        assert pick(value).legacy_digest(old["sha256"])


def test_type_only_change_is_detected_everywhere(sstore, src):
    commit_files(src, {"state.yml": "state: true\n"})
    source = SourceInput("state.yml", quote="true", select=SELECT)
    item = sstore.capture(selected_input(sources=[source]))
    draft = sstore.capture(selected_input(subject="other/subject", sources=[source]), proposal_only=True)
    found = sstore.get(item.id).record["sources"][0]
    assert found["sha256"] == pick(True).sha256
    assert checks.compare(found, Read("state: yes\n")).outcome == checks.VERIFIED
    assert inbox.show(sstore, draft.path.stem)["selected_spans"] == ["true"]
    commit_files(src, {"state.yml": "state: 'true'\n"})
    assert checks.compare(found, Read("state: 'true'\n")).outcome == checks.CHANGED
    assert check_since(sstore, "HEAD~1").affected[0].state == checks.CHANGED
    assert sstore.renew()["renewed"] == []
    assert curate.plan(sstore, "rot")["selection"][0]["reads"][0]["outcome"] == "changed"
    with pytest.raises(StoreError, match="changed"):
        inbox.show(sstore, draft.path.stem)


def test_selected_mapping_cannot_mask_duplicate_keys():
    assert not selectors.select('{"state":{"x":1,"x":2}}', SELECT).ok
    assert not selectors.select("state: {a: 1, a: 2}", SELECT, "state.yaml").ok
    assert not selectors.select("state: { ? !!merge [a, b] : {x: 1} }", SELECT, "state.yaml").ok
    assert selectors.select('{"state":"ready","other":{"x":1,"x":2}}', SELECT).ok


@pytest.mark.parametrize("source", ["[" * 8000 + "]" * 8000, '"\\ud800"', '{"a":"\\udfff"}'])
def test_unreadable_structured_values_are_reported(source):
    result = selectors.select(source, {"kind": "json_path", "path": "$"})
    # JSON recursion limits vary with Python version. A successful deep
    # parse must round trip exactly. Surrogates can never be a UTF-8 span.
    if result.ok:
        assert source.startswith("[") and result.span == source
    else:
        assert result.reason


def test_previous_untyped_check_does_not_carry_over(sstore):
    record = {"id": "old", "sources": [{"ref": "state.json", "select": SELECT, "sha256": span_digest("true")}]}
    root = sstore.source_root()
    cache = checks.ChecksFile(sstore.root)
    key = checks.source_key(record, root)
    old = {k: v for k, v in key.items() if k != "typed_json"}
    cache.record("old", old, checks.VERIFIED, "2026-01-01")
    result = checks.read_state(record, root, checks.Budget(0), cache, "2026-01-02")
    assert result.last_check is None and result.state == checks.NEVER


def test_capture_binds_reviewed_type_even_with_identical_quote(sstore, src):
    commit_files(src, {"state.json": '{"state":true}'})
    source = SourceInput("state.json", quote="true", select=SELECT, expected_sha256=pick("true").sha256)
    with pytest.raises(StoreError, match="changed since preview"):
        sstore.capture(selected_input(sources=[source]))


@pytest.mark.parametrize("quote", ["[", "1e3", "True", '{"z":1,"a":2}', '{"x":2,"x":2}', '[1, 2]'])
def test_noncanonical_text_cannot_be_a_typed_value_quote(quote):
    source = {"select": SELECT, "quote": quote, "sha256": span_digest(quote, json_string=False)}
    assert not _digest_checked({"sources": [source]})
    source["sha256"] = span_digest(quote, json_string=True)
    assert _digest_checked({"sources": [source]})
