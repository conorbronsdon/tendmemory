"""A record the profile check passes is not checked against the core schema
again, and every other record gets both checks in full."""
import json
import random
from datetime import date

import pytest

from conftest import NOW, basic_input, hand_write
from test_quickcheck import CASES, CRITERIA, _mutate
from tendmemory import schema
from tendmemory import store as store_module
from tendmemory.eligibility import eligibility_reasons
from tendmemory.store import Store

TODAY = date(2026, 12, 7)


def _records():
    rng = random.Random(20261226)
    keys = sorted(k for k in schema._KNOWN if "$" not in k)
    yield from (c["record"] for c in CASES)
    for _ in range(600):
        yield _mutate(rng.choice(CASES)["record"], rng, keys)


@pytest.mark.parametrize("profile, authority", CRITERIA)
def test_every_profile_requires_the_whole_core_schema(profile, authority):
    """So a record no sample here resembles is covered too: follow what the
    profile requires outright until it names the record schema itself."""
    wrapper, root = schema._profile_schema(schema.RECORD_SCHEMA, profile, authority)
    whole = root["$id"]
    required, seen = [wrapper], set()
    while required:
        part = required.pop()
        if part is root:
            seen.add(whole)
        ref = part.get("$ref", "")
        if ref in ("#", whole):
            seen.add(whole)
        elif "#/$defs/" in ref:
            required.append(root["$defs"][ref.rpartition("/")[2]])
        if part is not root:
            required += part.get("allOf", [])
    assert whole in seen

    def core(whole):
        """The core schema, with every definition it can use."""
        return dict(whole, **{"$defs": {k: v for k, v in whole["$defs"].items() if not k.startswith("profile_")}})

    assert core(root) == core(schema.RECORD_SCHEMA) and '"$ref": "#/$defs/profile_' not in json.dumps(core(root))


@pytest.mark.parametrize("profile, authority", CRITERIA)
def test_a_record_that_passes_a_profile_passes_the_core_schema(profile, authority):
    """The full validator is the judge, so neither fast check vouches for the other."""
    core, passed = schema.record_validator("minimal", False), 0
    for record in _records():
        if schema.surely_valid(record, profile, authority):
            passed += 1
            assert core.is_valid(record)
    assert passed > 20


@pytest.mark.parametrize("profile, authority", CRITERIA)
def test_every_record_gets_the_reasons_both_checks_gave(profile, authority):
    on = schema.AUTHORITY_PRESET[profile] if authority is None else authority
    refused = 0
    for record in _records():
        valid = schema.surely_valid(record, profile, authority)
        now = eligibility_reasons(record, TODAY, lambda _: None, on, _valid=valid)
        assert now == eligibility_reasons(record, TODAY, lambda _: None, on)
        refused += "fails the core schema" in now
    assert refused > 100


@pytest.fixture(params=schema.PROFILES)
def store(request, tmp_path, src):
    return Store.init(tmp_path / "s", profile=request.param, source_root=str(src),
                      clock=lambda: NOW)[0]


def _judge(store, rid):
    return store.eligible(rid, store._record_path(rid)[1])


def _captured(store):
    readers = ["owner"] if store.config["profile"] == "strict" else None
    rid = store.capture(basic_input(readers=readers)).id
    directory, record, _ = store.load(rid)
    assert _judge(store, rid).eligible and _judge(store, rid).labels == []
    return rid, directory, record


def test_a_record_that_fails_the_core_schema_is_still_withheld(store):
    rid, directory, record = _captured(store)
    hand_write(store, directory, dict(record, mode="no such mode"))
    assert "fails the core schema" in _judge(store, rid).reasons
    assert rid not in dict(store.iter_eligible())


def test_a_record_below_its_profile_is_still_labelled(store):
    rid, directory, record = _captured(store)
    if store.config["profile"] == "minimal":
        pytest.skip("minimal asks for nothing beyond the core schema")
    record.pop("invalidated_if")
    assert schema.record_errors(record, "minimal", False) == []
    hand_write(store, directory, record)
    found = dict(store.iter_eligible())[rid]
    assert found.eligible and "below profile" in found.labels


def test_a_valid_record_is_checked_against_one_schema(standard, monkeypatch):
    rid = standard.capture(basic_input()).id
    checks, original = [], schema.surely_valid

    def counted(record, profile, authority=None):
        checks.append(profile)
        return original(record, profile, authority)

    monkeypatch.setattr(schema, "surely_valid", counted)
    monkeypatch.setattr(store_module, "surely_valid", counted)
    assert _judge(standard, rid).eligible
    assert checks == ["standard"]
