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
import hashlib
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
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


def _names(node, out: set) -> set:
    """Every property name the schemas declare. Only these are ever printed
    as keys: a key a record should not have is input, and may be private."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("properties", "patternProperties") and isinstance(v, dict):
                out.update(n for n in v if isinstance(n, str))
            elif k in ("required",) and isinstance(v, list):
                out.update(n for n in v if isinstance(n, str))
            _names(v, out)
    elif isinstance(node, list):
        for v in node:
            _names(v, out)
    return out


_KNOWN = frozenset(_names(RECORD_SCHEMA, set()) | _names(SIDECAR_SCHEMA, set()))

_JSON_TYPE = {dict: "an object", list: "an array", str: "a string", bool: "a boolean",
              int: "an integer", float: "a number", type(None): "null"}

_BOUND = {"maxLength": ("characters", "over the limit of"),
          "minLength": ("characters", "under the minimum of"),
          "maxItems": ("items", "over the limit of"),
          "minItems": ("items", "under the minimum of"),
          "maxProperties": ("properties", "over the limit of"),
          "minProperties": ("properties", "under the minimum of")}

_RANGE = {"minimum": "below the minimum of", "maximum": "above the maximum of",
          "exclusiveMinimum": "at or below the exclusive minimum of",
          "exclusiveMaximum": "at or above the exclusive maximum of"}


def key_label(key) -> str:
    """How a key from a record file is printed. A key some schema declares
    is printed as itself; any other key is data, so it is printed as
    `key#` and the first 8 hex digits of the SHA-256 of its text, with its
    length: enough to find it, nothing of what it says."""
    if isinstance(key, str) and key in _KNOWN:
        return key
    return fingerprint(key if isinstance(key, str) else repr(key))


def fingerprint(text: str) -> str:
    """`key#` and the first 8 hex digits of the SHA-256 of text, with its
    length: how any key that is data is printed."""
    return "key#%s(%d chars)" % (hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:8],
                                 len(text))


def _key(p) -> str:
    return str(p) if isinstance(p, int) and not isinstance(p, bool) else key_label(p)


def _describe(e) -> str:
    """What failed, built from the rule and its limit, never from the
    rejected value: jsonschema's own message quotes the instance, and that
    can be a private note. Text reports its length, never its content."""
    rule, limit, value = e.validator, e.validator_value, e.instance
    if rule in _BOUND:
        unit, how = _BOUND[rule]
        size = len(value) if isinstance(value, (str, list, dict)) else 0
        return "is %d %s, %s %d" % (size, unit, how, limit)
    if rule in _RANGE:
        return "is %s %s" % (_RANGE[rule], json.dumps(limit))
    if rule == "type":
        want = limit if isinstance(limit, str) else " or ".join(limit)
        return "is %s, not %s" % (_JSON_TYPE.get(type(value), "another type"), want)
    if rule == "enum":
        return "is not one of %s" % ", ".join(json.dumps(v, sort_keys=True) for v in limit)
    if rule == "const":
        return "is not %s" % json.dumps(limit, sort_keys=True)
    if rule == "pattern":
        return "does not match the pattern %s" % limit
    if rule == "format":
        return "is not a valid %s" % limit
    if rule == "required":
        missing = [n for n in limit if isinstance(value, dict) and n not in value]
        return "is missing %s" % ", ".join(missing or limit)
    if rule == "dependentRequired":
        return "is missing a property another property requires (%s)" % json.dumps(limit, sort_keys=True)
    if rule in ("additionalProperties", "unevaluatedProperties"):
        allowed = set(e.schema.get("properties") or {}) if isinstance(e.schema, dict) else set()
        extra = [k for k in value if k not in allowed] if isinstance(value, dict) else []
        named = sorted(key_label(k) for k in extra)
        return "has %d propert%s the schema does not allow here%s" % (
            len(extra), "y" if len(extra) == 1 else "ies", " (%s)" % ", ".join(named) if named else "")
    if rule == "propertyNames":
        return "has a property name the schema does not allow"
    if rule == "uniqueItems":
        return "has duplicate items"
    if rule in ("anyOf", "oneOf"):
        return "matches %s of the shapes the schema allows here" % ("none" if rule == "anyOf"
                                                                     else "none, or more than one,")
    if rule == "not":
        return "has a shape the schema forbids here"
    if e.schema is False:
        return "is not allowed here"
    return "fails the schema's %s rule" % rule


def _messages(errors) -> list:
    out = []
    for e in errors:
        where = "/".join(_key(p) for p in e.absolute_path)
        msg = _describe(e)
        line = "%s: %s" % (where or "top level", msg)
        if line not in out:
            out.append(line)
    return out


_MISSING = re.compile(r"(?:^|[ ;])top level: is missing ([a-z_]+(?:, [a-z_]+)*)")


def missing_fields(message: str) -> set:
    """The top-level fields a message built from record_errors calls missing
    (_describe's `required` line), so a caller can name its own way to give
    one."""
    return {name for found in _MISSING.findall(message) for name in found.split(", ")}


_scan = ContextVar("schema_scan", default=None)


@contextmanager
def profile_scan(profile, authority):
    """Reuse successful shipped-schema checks within one store read only.

    The standard profile includes the entire root via allOf. Strict includes
    standard. Turning the authority module off never removes the root.
    Version-specific validators and migration checks run independently.
    """
    passed = set()
    profiles = RECORD_SCHEMA["$defs"]
    rooted = ({"$ref": "#"} in profiles["profile_standard"]["allOf"] and
              {"$ref": "#/$defs/profile_standard"} in profiles["profile_strict"]["allOf"])
    preferred = record_validator(profile, authority) if rooted else None
    active = _scan.get()
    if active is not None and active[0] is preferred:
        # Lint checks the startup set within its own scan. Reuse only
        # exact successes for the very same validator. The outer owner
        # clears the cache on exit, even if the inner pass failed.
        yield
        return
    token = _scan.set((preferred, passed) if rooted else None)
    try:
        yield
    finally:
        passed.clear()
        _scan.reset(token)


def _scan_key(record):
    """Encode bounded plain JSON trees only. Preserve types, including bool
    versus int. Reject aliases and non-string keys before JSON encoding."""
    pending, seen = [record], set()
    for _ in range(128):
        if not pending:
            encoded = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            return encoded if len(encoded) <= 2048 else None
        value = pending.pop()
        if type(value) in (dict, list):
            if id(value) in seen or len(value) > 128:
                return None
            seen.add(id(value))
            if type(value) is dict:
                if any(type(k) is not str or len(k) > 2048 for k in value):
                    return None
                pending.extend(value.values())
            else:
                pending.extend(value)
        elif type(value) is str:
            if len(value) > 2048:
                return None
        elif type(value) is int:
            if value.bit_length() > 64:
                return None
        elif value is not None and type(value) is not bool:
            return None
    return None


def record_errors(record, profile: str, authority: bool | None = None) -> list:
    """Schema errors for a record's frontmatter. Empty when it validates."""
    validator = record_validator(profile, authority)
    scan = _scan.get()
    if scan is not None:
        preferred, passed = scan
        if validator is preferred or validator is record_validator("minimal", False):
            key = _scan_key(record)
            if key is not None:
                if key in passed:
                    return []
                if len(passed) < 10_000:
                    try:
                        valid = preferred.is_valid(record)
                    except Exception:  # Preserve the requested validator's diagnostics.
                        valid = False
                    if valid:
                        passed.add(key)
                        return []
    return _messages(validator.iter_errors(record))


def sidecar_errors(entry) -> list:
    return _messages(sidecar_validator().iter_errors(entry))
