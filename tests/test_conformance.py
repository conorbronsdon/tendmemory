"""The published suite, run through the package's own validator and file checks."""
import glob
import json
import os

import pytest

from tendmemory.recordfile import file_errors, quote_sources, split_record_file
from tendmemory.schema import record_errors, sidecar_errors

from conftest import REPO

CASES = json.loads((REPO / "conformance" / "record-cases.json").read_text(encoding="utf-8"))["cases"]
EXAMPLE_PROFILES = {"fast-test-command": "minimal", "billing-event-sourcing-declined": "strict"}


def case_errors(case):
    if case["schema"] == "record":
        return record_errors(case["record"], case["profile"])
    if case["schema"] == "sidecar":
        return sidecar_errors(case["record"])
    if case["schema"] == "file":
        return file_errors(case["file"])
    raise AssertionError(case["schema"])


def test_suite_is_not_empty():
    assert len(CASES) > 300
    assert {c["schema"] for c in CASES} == {"record", "sidecar", "file"}


@pytest.mark.parametrize("case", CASES, ids=["%03d %s" % (i, c["name"][:60]) for i, c in enumerate(CASES)])
def test_case(case):
    rejected = bool(case_errors(case))
    assert rejected == (case["expect"] == "reject"), case_errors(case)


EXAMPLES = sorted(
    p for p in glob.glob(str(REPO / "examples" / "**" / "*.md"), recursive=True)
    if os.path.basename(p) != "README.md"
)


def test_examples_found():
    assert len(EXAMPLES) == 10


@pytest.mark.parametrize("path", EXAMPLES, ids=[os.path.basename(p) for p in EXAMPLES])
def test_example_record(path):
    with open(path, encoding="utf-8", newline="") as fh:
        text = fh.read()
    assert file_errors(text) == []
    record, _ = split_record_file(text)
    assert os.path.splitext(os.path.basename(path))[0] == record["id"]
    assert record_errors(record, EXAMPLE_PROFILES.get(record["id"], "standard")) == []


def test_example_sidecar():
    entry = json.loads((REPO / "examples" / "sidecar" / "s-7k2m9x4q1d8f.json").read_text(encoding="utf-8"))
    assert sidecar_errors(entry) == []


def test_three_quote_digests_are_recomputed():
    count = 0
    for path in EXAMPLES:
        with open(path, encoding="utf-8") as fh:
            record, _ = split_record_file(fh.read())
        count += len(quote_sources(record))
    assert count == 3
