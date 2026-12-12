"""Local subject registry authoring and offline coverage checks."""
import json
import os

import pytest

from conftest import basic_input, git, make_store
from tendmemory import sidecar, spans, subject_registry as sr
from tendmemory.cli import main
from tendmemory.store import Store, StoreError

RULES = """- prefix: vendor/*/approval-status
  types: [semantic]
  mode: pointer
- prefix: workflow/**
  types: [procedural, semantic]
- prefix: project/run
  types: [semantic]
"""


def cli(store, *args):
    return main(["--store", str(store.root), "subjects", *args])


def test_consistent_matching():
    registry = sr.parse(RULES)
    rule = sr.match(registry, "vendor/acme/approval-status", "semantic", "pointer")
    assert (rule.number, rule.types, rule.mode) == (1, ("semantic",), "pointer")
    for subject in ("workflow", "workflow/job", "workflow/a/b/c"):
        for mode in ("pointer", "value"):
            rule = sr.match(registry, subject, "procedural", mode)
            assert rule.prefix == "workflow/**" and rule.mode is None
    for subject in ("project/run/extra", "workflowx", "vendor/approval-status",
                    "vendor/acme/us/approval-status", "vendor/acme/approval-status/jobs",
                    "workflow/../unsafe", "workflow/x\n", "workflow/*", "workflow/" + "x" * 160):
        with pytest.raises(StoreError):
            sr.match(registry, subject, "semantic", "pointer")
    with pytest.raises(StoreError, match="entry 1 requires mode pointer"):
        sr.match(registry, "vendor/acme/approval-status", "semantic", "value")
    with pytest.raises(StoreError, match="entry 2 allows types"):
        sr.match(registry, "workflow/ci", "episodic", "pointer")
    with pytest.raises(StoreError):
        sr.match(sr.parse("[]"), "workflow/ci", "semantic", "value")


@pytest.mark.parametrize("a,b", [
    ("project/x", "project/x"), ("vendor/*/x", "vendor/acme/*"),
    ("workflow/**", "workflow"), ("a/*/**", "a/b/c"),
    ("**", "abc"), ("a/*", "a/**"), ("a/*/x", "*/b/**"),
])
def test_crossing_rules_refused_in_both_orders(a, b):
    for order in [(a, b), (b, a)]:
        with pytest.raises(StoreError, match="entries 1 and 2 overlap"):
            sr.parse("".join(f"- prefix: '{p}'\n  types: [semantic]\n" for p in order))


@pytest.mark.parametrize("text", [
    "", "prefix: test", "- 123", "- prefix: test", "- types: [semantic]",
    "- prefix: x\n  types: [semantic]\n  types: [episodic]",
    "- {prefix: x, types: [semantic], other: value}",
    "- {prefix: x, types: [semantic], mode: null}",
    "- {prefix: x, types: [semantic], mode: wrong}",
    "- {prefix: x, types: []}", "- {prefix: x, types: semantic}",
    "- {prefix: x, types: [semantic, semantic]}", "- {prefix: x, types: [invalid]}",
    "- {prefix: x, types: [[]]}", "- {prefix: x, types: [semantic], mode: []}",
    "- {prefix: x, types: &a [semantic]}\n- {prefix: y, types: *a}",
    "- {<<: {prefix: x}, types: [semantic]}", "- !!set {prefix: x, types: [semantic]}",
    "- {prefix: !!binary eA==, types: [semantic]}", "- prefix: [privatecanary",
    "[]\n---\n[]", "# privatecanary@example.invalid\n[]",
])
def test_bad_yaml_and_fields_never_echo_input(text):
    with pytest.raises(StoreError, match="subjects.yaml") as refused:
        sr.parse(text)
    assert "privatecanary" not in str(refused.value)


@pytest.mark.parametrize("prefix", ["", "a//b", "/x", "a/", "v-*/x", "a/**/b", "a/../b",
                                    "a/***", "A/b", "x" * 161])
def test_invalid_prefix(prefix):
    with pytest.raises(StoreError, match="entry 1"):
        sr.parse(f"- prefix: '{prefix}'\n  types: [semantic]")


def test_digest_and_bounded_plain_files(standard, tmp_path, monkeypatch):
    path = standard.root / "subjects.yaml"
    for sep in (b"\n", b"\r\n", b"\r"):
        data = RULES.encode().replace(b"\n", sep)
        path.write_bytes(data)
        assert sr.load(standard).sha256 == spans.file_digest(data)
    path.write_bytes(b"\xff")
    with pytest.raises(StoreError):
        sr.load(standard)
    monkeypatch.setattr(sr, "MAX_BYTES", 8)
    path.write_bytes(b"[]       ")
    with pytest.raises(StoreError, match="exceeds"):
        sr.load(standard)
    deep = standard.root / "records" / "private"
    deep.write_bytes(b"[]")
    with pytest.raises(StoreError):
        sr.load(standard, deep)
    link = tmp_path / "linked"
    try:
        link.symlink_to(path)
    except OSError:
        pytest.skip("links unavailable")
    with pytest.raises(StoreError, match="plain UTF-8"):
        sr.load(standard, link)
    if hasattr(os, "mkfifo"):
        pipe = tmp_path / "pipe"
        os.mkfifo(pipe)
        with pytest.raises(StoreError):
            sr.load(standard, pipe)


def test_advisory_workflow_only_public_active_records(standard, tmp_path, capsys, monkeypatch):
    standard.capture(basic_input(subject="project/run"))
    standard.capture(basic_input(subject="private/hidden", sensitive=True))
    standard.capture(basic_input(subject="proposal/new"), proposal_only=True)
    standard.capture(basic_input(subject="on"))
    monkeypatch.setattr(sidecar, "open_entry", lambda *a: pytest.fail("opened a sidecar"))
    before = git(standard.root, "rev-parse", "HEAD")
    assert cli(standard, "draft") == 0
    draft = capsys.readouterr().out
    assert [r.prefix for r in sr.parse(draft).rules] == ["on", "project/run"]
    assert "Skipped 1 sensitive" in draft
    assert not any(s in draft for s in ("private/hidden", "proposal/new", "test-fast", "session:"))
    file = tmp_path / "candidate.yaml"
    file.write_text(draft, encoding="utf-8")
    args = ("--file", str(file), "--json")
    assert cli(standard, "check", *args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["checked"] == result["matched"] == 2
    assert result["sensitive_skipped"] == 1 and result["advisory"]
    assert not result["violations"] and not result["unused"]

    file.write_text(RULES, encoding="utf-8")
    assert cli(standard, "check", *args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["unused"] == [1, 2] and result["matched"] == 1
    assert len(result["violations"]) == 1 and "no subjects.yaml rule" in result["violations"][0]["reason"]
    assert cli(standard, "test", "vendor/privatecanary/approval-status", *args) == 1
    out = capsys.readouterr().out
    assert "privatecanary" not in out and "requires mode pointer" in json.loads(out)["reason"]
    assert cli(standard, "test", "vendor/acme/approval-status", "--mode", "pointer", *args) == 0
    assert json.loads(capsys.readouterr().out)["entry"] == 1
    assert not (standard.root / "subjects.yaml").exists()
    assert git(standard.root, "rev-parse", "HEAD") == before


def test_no_silent_incomplete_drafts(standard, capsys):
    assert sr.parse(sr.draft(standard)).rules == ()
    (standard.root / "records" / "bad.md").write_text("privatecanary")
    assert cli(standard, "draft") == 1
    out = capsys.readouterr()
    assert not out.out and "privatecanary" not in out.err and "lint" in out.err


def test_request_needs_module_and_uses_live_digest(standard, tmp_path, clock, capsys):
    assert cli(standard, "request") == 1
    assert "modules.subject-registry true" in capsys.readouterr().err
    strict = make_store(tmp_path, clock, "strict")
    path = strict.root / "subjects.yaml"
    path.write_text(RULES, encoding="utf-8")
    strict.capture(basic_input(readers=["owner"]))
    assert cli(strict, "request") == 0
    config = Store(strict.root).config
    assert "subject_registry_sha256" not in config
    request, = config["pending"]
    assert request["key"] == "subject_registry_sha256"
    assert request["value"] == spans.file_digest(path.read_bytes())
    assert f"confirm {request['id']} --confirm-as-person" in capsys.readouterr().out
