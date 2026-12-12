"""Exercise the scale harness without requiring a particular machine speed."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "ci" / "scale.py"
SMOKE = SCRIPT.with_name("scale-smoke.json")
spec = importlib.util.spec_from_file_location("scale", SCRIPT)
scale = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scale)


def test_smoke_run_with_partial_table_and_read_limit(tmp_path):
    run = subprocess.run([sys.executable, str(SCRIPT), "--records", "11", "--samples", "1"],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120,
                         cwd=tmp_path)
    assert run.returncode == 0, run.stderr
    report = json.loads(run.stdout)
    assert report["records"] == 11 and report["warmup_rounds"] == 1
    assert report["status"] == "measured" and report["gate"] is False
    assert report["budget_ms"] is None
    assert set(report["samples_ms"]) == set(scale.OPERATIONS)
    for name, samples in report["samples_ms"].items():
        assert samples == [report["median_ms"][name]] and samples[0] > 0
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("args", [
    ["--records", "1"], ["--samples", "10"], ["--records", "10001"],
    ["--gate", "--budget", str(SMOKE)], ["--gate", "--records", "10000"],
    ["--gate", "--records", "10000", "--budget", str(SMOKE)],
    ["--gate", "--records", "10000", "--samples", "2", "--budget", str(SMOKE)],
])
def test_reject_invalid_profile_before_setup(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *args])
    monkeypatch.setattr(scale, "prepare", lambda *a: pytest.fail("unexpected setup"))
    with pytest.raises(SystemExit) as exc:
        scale.main()
    assert exc.value.code == 2


def test_budget_profile_is_exact(tmp_path):
    profile = {"workload": scale.WORKLOAD, "records": 32, "samples": 3}
    limits = scale.budgets(SMOKE, profile)
    assert set(limits) == set(scale.OPERATIONS)
    for change in ({"workload": "new"}, {"samples": 1}, {"records": 32.0}):
        with pytest.raises(ValueError):
            scale.budgets(SMOKE, {**profile, **change})
    path = tmp_path / "limits.json"
    for bad in (None, {}, {**limits, "extra": 1}, *(
        {**limits, "lint": v} for v in (0, True, "1", float("nan"), 900001)
    )):
        path.write_text(json.dumps({**profile, "median_ms": bad}))
        with pytest.raises(ValueError):
            scale.budgets(path, profile)
    path.write_text('{"samples": 3, ' + SMOKE.read_text()[1:])
    with pytest.raises(ValueError, match="duplicate"):
        scale.budgets(path, profile)


def test_only_over_budget_medians_fail():
    limits = dict.fromkeys(scale.OPERATIONS, 10)
    times = {"recall": [10, 9, 60], "check_since": [11, 12, 1], "lint": [8, 9, 7]}
    summary = scale.summarize(times, limits)
    assert summary["status"] == "failed"
    assert summary["over_budget"] == ["check_since"]
    assert summary["median_ms"] == {"recall": 10, "check_since": 11, "lint": 8}
    limits["check_since"] = 11
    assert scale.summarize(times, limits)["status"] == "passed"


def test_fast_wrong_results_fail():
    results = [{"id": "service00000", "read_state": "source changed"},
               {"id": "service00001", "read_state": "verified"}]
    with pytest.raises(ValueError, match="account"):
        scale.validate("recall", json.dumps({"results": results, "omitted": 1}), 2)
    with pytest.raises(ValueError, match="rank"):
        scale.validate("recall", json.dumps({"results": results[::-1], "omitted": 0}), 2)
    partial = {"counts": {"candidates": 8, "affected": 1, "unreadable": 1},
               "affected": [{"id": "service00000", "state": "source changed"}]}
    with pytest.raises(ValueError, match="changed row"):
        scale.validate("check_since", json.dumps(partial), 32)
    with pytest.raises(ValueError, match="clean lint"):
        scale.validate("lint", "lint: 0 errors, 1 warnings", 32)


def test_check_since_uses_the_compared_record_even_if_replaced(sstore, src, monkeypatch):
    from tendmemory import checking, checks
    from conftest import REGISTER, commit_files, hand_write, selected_input

    rid = sstore.capture(selected_input()).id
    directory, replacement, _ = sstore.load(rid)
    original_key = checks.source_key(replacement, sstore.source_root())
    replacement["sources"][0]["select"]["key"] = "Nimbrel Analytics"
    commit_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    active = checking.active_records
    scans = []

    def concurrent_edit(store):
        scans.append(store)
        yield from active(store)
        hand_write(store, directory, replacement)

    monkeypatch.setattr(checking, "active_records", concurrent_edit)
    report = checking.check_since(sstore, "HEAD~1")
    assert scans == [sstore]
    assert report.as_json(ci=True)["affected"] == [{"id": rid, "state": checks.CHANGED}]
    last = checks.ChecksFile(sstore.root)
    assert last.last(rid, original_key)["outcome"] == checks.CHANGED
    assert last.last(rid, checks.source_key(replacement, sstore.source_root())) is None


def test_file_checks_reuse_parsed_record_and_keep_errors(sstore, monkeypatch):
    from tendmemory import recordfile
    from conftest import basic_input, hand_write

    rid = sstore.capture(basic_input()).id
    directory, record, _ = sstore.load(rid)
    record["sources"][0].update(quote="a claim", sha256="0" * 64)
    path = hand_write(sstore, directory, record)
    load = recordfile._load_frontmatter
    parsed = []

    def count(front):
        if isinstance(front, str) and rid in front:
            parsed.append(front)
        return load(front)

    monkeypatch.setattr(recordfile, "_load_frontmatter", count)
    result = sstore.eligible(rid, path)
    assert len(parsed) == 1
    assert not result.eligible and "fails the file rules" in result.reasons
    assert any("span digest does not match its quote" in e for e in sstore.lint().errors)
    path.write_text("---\nsensitive: true\n---\nbody\n")
    assert any("sensitive stub has a markdown body" in e for e in sstore.lint().errors)
    path.write_text("---\nunterminated\n")
    assert any("frontmatter is not closed" in e for e in sstore.lint().errors)


@pytest.mark.parametrize("missing", [None, "source", "record"])
def test_authority_recomputation_revalidates_every_changed_stamp(sstore, missing):
    from tendmemory.eligibility import core_reasons
    from conftest import basic_input

    rid = sstore.capture(basic_input()).id
    _, record, _ = sstore.load(rid)
    if missing == "source":
        del record["sources"][0]["authority"]
    elif missing == "record":
        del record["authority"]
    validated = []

    def schema_errors(candidate):
        validated.append(candidate)
        return [] if len(validated) == 1 else ["reject second stamp"]

    reasons = core_reasons(record, sstore._parent, sstore._authority(), schema_errors=schema_errors)
    if missing:
        assert len(validated) == 2
        assert any("fails the core schema with authority recomputed" in r for r in reasons)
    else:
        assert len(validated) == 1 and not reasons


def test_profile_scan_matches_cold_conformance_diagnostics():
    from conftest import REPO
    from tendmemory import schema

    cases = json.loads((REPO / "conformance/record-cases.json").read_text(encoding="utf-8"))["cases"]
    for case in cases:
        if case["schema"] != "record":
            continue
        record, profile = case["record"], case["profile"]
        authority = schema.AUTHORITY_PRESET[profile]
        criteria = [("minimal", False), (profile, authority)]
        cold = [schema.record_errors(record, *args) for args in criteria]
        with schema.profile_scan(profile, authority):
            for _ in range(2):
                assert [schema.record_errors(record, *args) for args in criteria] == cold, case["name"]


def test_profile_scan_distinguishes_types_profiles_and_mutation(sstore):
    from conftest import basic_input
    from tendmemory import schema

    rid = sstore.capture(basic_input()).id
    _, record, _ = sstore.load(rid)
    with schema.profile_scan("standard", True):
        assert not schema.record_errors(record, "standard", True)
        with schema.profile_scan("strict", True):
            assert schema.record_errors(record, "strict", True)
        assert schema.record_errors(record, "strict", True)
        record["schema_version"] = True  # equals 1 in Python, invalid in the schema
        assert schema.record_errors(record, "standard", True)
        record["schema_version"] = 1
        assert not schema.record_errors(record, "standard", True)
        del record["claim"]
        assert schema.record_errors(record, "minimal", False)

    shared = []
    for value in ({1: "x"}, 1.0, "x" * 3000, [shared, shared], list(range(500))):
        assert schema._scan_key(value) is None
    shared.append(shared)
    assert schema._scan_key(shared) is None


def test_lint_parse_cache_never_shares_mutable_records_or_errors():
    from tendmemory import recordfile

    text = "---\nsources:\n  - ref: old\n---\nBody\n"
    invalid = "---\na:\tb\n---\n"
    error = recordfile.file_errors(invalid)
    assert error
    with recordfile.repeated_record_reads():
        first, _ = recordfile.split_record_file(text)
        first["sources"][0]["ref"] = "mutated"
        second, _ = recordfile.split_record_file(text)
        assert second["sources"][0]["ref"] == "old"
        assert recordfile.split_record_file(text.replace("old", "new"))[0]["sources"][0]["ref"] == "new"
        assert recordfile.file_errors(invalid) == error
        assert recordfile.file_errors(invalid) == error


def test_lint_cache_ends_on_each_call(sstore, monkeypatch):
    from conftest import basic_input
    from tendmemory import recordfile

    rid = sstore.capture(basic_input()).id
    original = recordfile._load_frontmatter
    parses = []

    def counted(text):
        if isinstance(text, str) and rid in text:
            parses.append(text)
        return original(text)

    monkeypatch.setattr(recordfile, "_load_frontmatter", counted)
    assert not sstore.lint().errors
    assert len(parses) == 1
    assert not sstore.lint().errors
    assert len(parses) == 2


def test_simple_frontmatter_with_and_without_libyaml(monkeypatch):
    from tendmemory import recordfile as rf

    native = rf._C_SAFE
    calls = []

    def load(text, Loader):
        if Loader is native:
            calls.append(text)
        return original(text, Loader=Loader)

    original = rf.yaml.load
    monkeypatch.setattr(rf.yaml, "load", load)
    # Include scalar resolution, indented lists and quote normalization.
    front = ("schema_version: 1\nflag: true\nhot: off\nother: null\nempty:\n"
             "valid_from: '2026-12-12'\nrows:\n  - key: one\n    quote: '| md | two |'\n"
             "    numeric: 010\n  - key: two\n    number: 0.325")
    assert rf._load_frontmatter(front) == rf.yaml.safe_load(front)
    if native:
        assert calls == [front]
    calls.clear()
    for special in ["claim: café", "claim: !!str yes", "a: &a key\nb: *a", "a: [1,2]",
                    "note: >\n  hello", "a: 'I''m here'", "a: word # comment", "a: 'a\u0085b'",
                    "a: " + "x" * 9000]:
        assert rf._load_frontmatter(special) == rf.yaml.safe_load(special)
    assert not calls
    monkeypatch.setattr(rf, "_C_SAFE", None)
    assert rf._load_frontmatter(front) == rf.yaml.safe_load(front)
    assert not calls


def test_record_examples_use_identical_yaml_values():
    from pathlib import Path
    from tendmemory import recordfile as rf

    samples = 0
    for path in (Path(__file__).resolve().parents[1] / "examples").rglob("*.md"):
        text = path.read_text(encoding="utf-8")
        if not text.startswith("---\n"):
            continue
        front = text.split("---\n", 2)[1].rstrip("\n")
        assert repr(rf._load_frontmatter(front)) == repr(rf.yaml.safe_load(front)), path
        samples += 1
    assert samples


def test_nested_startup_check_reuses_lint_validation_only_for_same_profile():
    from tendmemory import schema

    with schema.profile_scan("standard", True):
        owner = schema._scan.get()
        assert owner is not None
        with schema.profile_scan("standard", True):
            assert schema._scan.get() is owner
        with schema.profile_scan("strict", True):
            assert schema._scan.get() is not owner
        with schema.profile_scan("standard", False):
            assert schema._scan.get() is not owner
        assert schema._scan.get() is owner
    assert schema._scan.get() is None
