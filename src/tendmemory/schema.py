"""Schema validation per profile.

The package ships byte-for-byte copies of docs/record-schema.json and
docs/sidecar-schema.json under tendmemory/schemas/. tests/test_schema_sync.py
fails if they ever differ from docs/, which stays the single source of truth.

Profiles are the presets in the schema: the root for minimal, and
#/$defs/profile_standard and #/$defs/profile_strict. When the authority module
is toggled away from its preset, the blocks whose $comment starts with
"AUTHORITY MODULE" are dropped from (or added to) the profile, as
docs/MODULES.md section 2 describes. Core blocks are never dropped.
"""
from __future__ import annotations

import copy
import json
from functools import lru_cache
from importlib import resources

import jsonschema
from referencing import Registry, Resource

PROFILES = ("minimal", "standard", "strict")
AUTHORITY_TAG = "AUTHORITY MODULE"
# Presets in which the authority module is on (docs/MODULES.md section 2).
AUTHORITY_PRESET = {"minimal": False, "standard": True, "strict": True}


def _load(name: str) -> dict:
    text = resources.files("tendmemory").joinpath("schemas", name).read_text(encoding="utf-8")
    return json.loads(text)


RECORD_SCHEMA = _load("record-schema.json")
SIDECAR_SCHEMA = _load("sidecar-schema.json")
RECORD_ID = RECORD_SCHEMA["$id"]
jsonschema.Draft202012Validator.check_schema(RECORD_SCHEMA)
jsonschema.Draft202012Validator.check_schema(SIDECAR_SCHEMA)


def _authority_blocks(schema: dict) -> list:
    blocks = schema["$defs"]["profile_standard"]["allOf"]
    return [b for b in blocks if str(b.get("$comment", "")).startswith(AUTHORITY_TAG)]


def _registry(schema: dict) -> Registry:
    return Registry().with_resource(schema["$id"], Resource.from_contents(schema))


@lru_cache(maxsize=None)
def record_validator(profile: str, authority: bool | None = None) -> jsonschema.Draft202012Validator:
    """Validator for a profile, with the authority module on or off.

    authority=None means the profile's preset.
    """
    return build_validator(RECORD_SCHEMA, profile, authority)


def build_validator(schema: dict, profile: str, authority: bool | None = None) -> jsonschema.Draft202012Validator:
    """record_validator for any record schema shaped like RECORD_SCHEMA (the
    migrate module builds one per spec version). Not cached."""
    if profile not in PROFILES:
        raise ValueError("unknown profile: %s" % profile)
    if authority is None:
        authority = AUTHORITY_PRESET[profile]
    record_id = schema["$id"]
    if profile == "minimal":
        if not authority:
            return jsonschema.Draft202012Validator(schema, registry=_registry(schema))
        wrapper = {"allOf": [{"$ref": record_id}] + copy.deepcopy(_authority_blocks(schema))}
        return jsonschema.Draft202012Validator(wrapper, registry=_registry(schema))
    if not authority:
        schema = copy.deepcopy(schema)
        std = schema["$defs"]["profile_standard"]
        std["allOf"] = [
            b for b in std["allOf"] if not str(b.get("$comment", "")).startswith(AUTHORITY_TAG)
        ]
    ref = {"$ref": record_id + "#/$defs/profile_" + profile}
    return jsonschema.Draft202012Validator(ref, registry=_registry(schema))


@lru_cache(maxsize=None)
def sidecar_validator() -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(SIDECAR_SCHEMA)


def _messages(errors) -> list:
    out = []
    for e in errors:
        where = "/".join(str(p) for p in e.absolute_path)
        out.append("%s: %s" % (where, e.message) if where else e.message)
    return out


def record_errors(record, profile: str, authority: bool | None = None) -> list:
    """Schema errors for a record's frontmatter. Empty when it validates."""
    return _messages(record_validator(profile, authority).iter_errors(record))


def sidecar_errors(entry) -> list:
    return _messages(sidecar_validator().iter_errors(entry))
