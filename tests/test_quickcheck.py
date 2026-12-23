"""The fast schema check agrees with the full validator (quickcheck.py)."""
import copy
import json
import random

import jsonschema
import pytest

from conftest import REPO
from tendmemory import schema
from tendmemory.quickcheck import Unsupported, compile_schema, plain

CRITERIA = [(p, a) for p in schema.PROFILES for a in (None, True, False)]
CASES = [c for c in json.loads((REPO / "conformance/record-cases.json").read_text(encoding="utf-8"))["cases"]
         if c["schema"] == "record"]


def test_shipped_schemas_are_valid_schemas():
    for shipped in (schema.RECORD_SCHEMA, schema.SIDECAR_SCHEMA):
        jsonschema.Draft202012Validator.check_schema(shipped)


@pytest.mark.parametrize("profile, authority", CRITERIA)
def test_every_profile_has_a_fast_check(profile, authority):
    """Falling back for every record would be right and slow, so say so here."""
    assert schema._quick(profile, authority) is not None


def test_valid_records_never_reach_the_full_validator(monkeypatch):
    def refuse(*_):
        raise AssertionError("the full validator ran")

    monkeypatch.setattr(schema, "record_validator", refuse)
    accepted = [c for c in CASES if c["expect"] == "accept" and plain(c["record"])]
    assert accepted
    for case in accepted:
        assert schema.record_errors(case["record"], case["profile"]) == []


def _agree(record, where):
    if not plain(record):
        return 0
    for criteria in CRITERIA:
        assert schema._quick(*criteria)(record) == schema.record_validator(*criteria).is_valid(record), (where, criteria)
    return 1


def test_agrees_on_every_conformance_case():
    assert sum(_agree(c["record"], c["name"]) for c in CASES) > 250


VALUES = [None, True, False, 0, 1, 2, 6, -1, "", "x", "active", "pointer", "value", "2026-12-23", "2026-12-23\n",
          "untrusted", "principal_statement", "x" * 501, [], [1, True], [{"a": 1}, {"a": True}], {}, {"kind": "whole"}]


def _places(node, out):
    if isinstance(node, (dict, list)):
        out.append(node)
        for child in (node.values() if isinstance(node, dict) else node):
            _places(child, out)
    return out


def _mutate(record, rng, keys):
    record = copy.deepcopy(record)
    for _ in range(rng.randint(1, 2)):
        node = rng.choice(_places(record, []))
        value = copy.deepcopy(rng.choice(VALUES))
        if isinstance(node, dict):
            if node and rng.random() < 0.4:
                del node[rng.choice(sorted(node))]
            else:
                node[rng.choice(sorted(node) if node and rng.random() < 0.6 else keys)] = value
        elif node and rng.random() < 0.5:
            node.append(copy.deepcopy(rng.choice(node)))
        else:
            node.append(value)
    return record


def test_agrees_on_mutated_records():
    rng = random.Random(20261223)
    keys = sorted(k for k in schema._KNOWN if "$" not in k)
    checked = sum(_agree(_mutate(rng.choice(CASES)["record"], rng, keys), i) for i in range(400))
    assert checked > 300


def test_only_plain_json_is_checked_fast():
    shared, loop = [], []
    loop.append(loop)
    for value in ({1: "x"}, 1.0, [shared, shared], loop, {"a": (1,)}, type("Text", (str,), {})("x")):
        assert not plain(value)
    assert plain({"a": [1, True, None, "x", {}]})


def test_a_stale_answer_is_never_reused():
    record = copy.deepcopy(next(c["record"] for c in CASES if not schema.record_errors(c["record"], "standard")))
    record["schema_version"] = 1
    assert not schema.record_errors(record, "standard")
    record["schema_version"] = True  # equals 1 in Python, invalid in the schema
    assert schema.record_errors(record, "standard")
    record["schema_version"] = 1
    assert not schema.record_errors(record, "standard")


@pytest.mark.parametrize("part", [
    {"format": "date"}, {"type": "decimal"}, {"additionalProperties": {"type": "string"}}, {"const": [1]},
    {"then": False}, {"$ref": "https://example.com/other.json"}, {"contains": {}, "minContains": 2}, {"maximum": 1.5}])
def test_an_unknown_rule_is_left_to_the_full_validator(part):
    with pytest.raises(Unsupported):
        compile_schema(part, {"$id": "https://example.com/a.json"})
