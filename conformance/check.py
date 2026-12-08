#!/usr/bin/env python3
"""Reference conformance runner for the tendmemory record format.

Runs three things and exits non-zero if any of them fails:

1. Every case in conformance/record-cases.json.
2. Every example record and sidecar entry under examples/.
3. The file-level rules the JSON Schema cannot see (docs/SPEC.md sections 1 and 2):
   the file opens with a --- line, a sensitive stub has an empty markdown body,
   and a span digest on a source with a quote and no selector is the SHA-256 of
   that quote after normalization.

Finding no cases or no examples is a failure.

Needs Python 3.9+, jsonschema 4.18+ and PyYAML:

    pip install jsonschema pyyaml
    python conformance/check.py
"""
import glob
import json
import os
import sys

import jsonschema
import yaml
from referencing import Registry, Resource

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The span digest (SPEC section 2, rule 2) has one implementation, in the
# package. tendmemory/spans.py uses only the standard library, so this runner
# still needs nothing beyond jsonschema and PyYAML, and no install step.
sys.path.insert(0, os.path.join(ROOT, "src"))
from tendmemory.spans import span_digest  # noqa: E402

# Profile each example is written to. Everything else is standard.
EXAMPLE_PROFILES = {
    "fast-test-command": "minimal",
    "billing-event-sourcing-declined": "strict",
}


def load(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return json.load(fh)


RECORD_SCHEMA = load("docs/record-schema.json")
SIDECAR_SCHEMA = load("docs/sidecar-schema.json")
jsonschema.Draft202012Validator.check_schema(RECORD_SCHEMA)
jsonschema.Draft202012Validator.check_schema(SIDECAR_SCHEMA)
REGISTRY = Registry().with_resource(RECORD_SCHEMA["$id"], Resource.from_contents(RECORD_SCHEMA))


def record_validator(profile):
    """minimal is the schema root. standard and strict are $defs that include it."""
    if profile == "minimal":
        return jsonschema.Draft202012Validator(RECORD_SCHEMA, registry=REGISTRY)
    ref = {"$ref": RECORD_SCHEMA["$id"] + "#/$defs/profile_" + profile}
    return jsonschema.Draft202012Validator(ref, registry=REGISTRY)


VALIDATORS = {p: record_validator(p) for p in ("minimal", "standard", "strict")}
SIDECAR_VALIDATOR = jsonschema.Draft202012Validator(SIDECAR_SCHEMA)


def split_record_file(text):
    """Return (frontmatter dict, markdown body) for a record file.

    The first line must be exactly ---, and the frontmatter ends at the next
    line that is exactly ---. Anything before the opening line is an error.
    """
    lines = text.replace("\r\n", "\n").split("\n")
    if lines[0] != "---":
        raise ValueError("file does not start with a --- line")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise ValueError("frontmatter is not closed by a --- line") from None
    record = yaml.safe_load("\n".join(lines[1:end]))
    if not isinstance(record, dict):
        raise ValueError("frontmatter is not a mapping")
    return record, "\n".join(lines[end + 1:])


def quote_sources(record):
    """Sources and retraction evidence whose span is their quote (no selector)."""
    items = list(record.get("sources") or [])
    items += list((record.get("retraction") or {}).get("evidence") or [])
    return [s for s in items if "sha256" in s and "quote" in s and "select" not in s]


def file_errors(text):
    """The file-level rules. Returns a list of messages, empty when the file passes."""
    try:
        record, body = split_record_file(text)
    except (ValueError, yaml.YAMLError) as exc:
        return [str(exc)]
    errors = []
    if record.get("sensitive") and body.strip():
        errors.append("sensitive stub has a markdown body")
    for source in quote_sources(record):
        if span_digest(source["quote"]) != source["sha256"]:
            errors.append("span digest does not match its quote")
    return errors


def case_errors(case):
    kind = case["schema"]
    if kind == "record":
        return [e.message for e in VALIDATORS[case["profile"]].iter_errors(case["record"])]
    if kind == "sidecar":
        return [e.message for e in SIDECAR_VALIDATOR.iter_errors(case["record"])]
    if kind == "file":
        return file_errors(case["file"])
    raise ValueError("unknown case schema: " + kind)


def run_cases():
    cases = load("conformance/record-cases.json")["cases"]
    failed = 0
    for case in cases:
        rejected = bool(case_errors(case))
        if rejected != (case["expect"] == "reject"):
            failed += 1
            print("FAIL case:", case.get("profile", case["schema"]), case["name"])
    return len(cases), failed


def run_examples():
    total = failed = digests = 0
    stubs = {}
    pattern = os.path.join(ROOT, "examples", "**", "*.md")
    for path in sorted(glob.glob(pattern, recursive=True)):
        if os.path.basename(path) == "README.md":
            continue
        total += 1
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        errors = file_errors(text)
        try:
            record, _ = split_record_file(text)
        except (ValueError, yaml.YAMLError):
            failed += 1
            print("FAIL example:", os.path.relpath(path, ROOT), errors[:3])
            continue
        profile = EXAMPLE_PROFILES.get(record.get("id"), "standard")
        errors += [e.message for e in VALIDATORS[profile].iter_errors(record)]
        if os.path.splitext(os.path.basename(path))[0] != record.get("id"):
            errors.append("filename stem does not equal id")
        digests += len(quote_sources(record))
        if record.get("sensitive"):
            stubs[record["id"]] = record
        if errors:
            failed += 1
            print("FAIL example:", os.path.relpath(path, ROOT), errors[:3])
    for path in sorted(glob.glob(os.path.join(ROOT, "examples", "sidecar", "*.json"))):
        total += 1
        with open(path, encoding="utf-8") as fh:
            entry = json.load(fh)
        errors = [e.message for e in SIDECAR_VALIDATOR.iter_errors(entry)]
        stub = stubs.get(entry.get("id"))
        if stub is None:
            errors.append("no sensitive stub with this id")
        elif len(entry.get("sources", [])) != len(stub.get("sources", [])):
            errors.append("source count differs from the stub")
        if errors:
            failed += 1
            print("FAIL example:", os.path.relpath(path, ROOT), errors[:3])
    return total, failed, digests


def main():
    n_cases, bad_cases = run_cases()
    n_examples, bad_examples, digests = run_examples()
    print(
        "cases: %d run, %d failed | examples: %d checked, %d failed | quote digests recomputed: %d"
        % (n_cases, bad_cases, n_examples, bad_examples, digests)
    )
    if not n_cases or not n_examples:
        print("FAIL: no cases or no examples were found, so nothing was checked")
        return 1
    return 1 if (bad_cases or bad_examples) else 0


if __name__ == "__main__":
    sys.exit(main())
