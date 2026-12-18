"""Stage 3: the context-drift integration (docs/MODULES.md section 18).

context-drift is an external one-file checker. These tests use recorded
`check --json` and `budget --json` reports and a stub checker that prints
them, so nothing outside this repository runs.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import make_repo, selected_input, store_on, REGISTER
from tendmemory.store import SourceInput
from tendmemory import drift
from tendmemory.cli import main

MANIFEST = """\
facts:
  - name: user-count
    type: integer
    canonical:
      file: docs/metrics.md
      pattern: 'Active users:\\s*([\\d,]+)'
    copies:
      - file: README.md
        pattern: '([\\d,]+) users trust'
  - name: episode-count
    canonical:
      file: data/stats.json
      json: stats.episodes
  - name: feed-length
    canonical:
      file: data/stats.json
      json: episodes.#
  - name: lookahead
    canonical:
      file: docs/metrics.md
      pattern: 'Active (?=users)(\\w+)'
  - name: seat-price
    canonical:
      repo: marketing-site
      file: pricing.html
      pattern: 'seat="(\\d+)"'
  - name: twice
    canonical:
      file: docs/metrics.md
      pattern: '(\\d)'
"""

REPORT = {
    "version": "0.3.1",
    "facts": [
        {"name": "user-count", "status": "drifted", "canonical": {"file": "docs/metrics.md", "value": "1,234"},
         "copies": [{"file": "README.md", "cross_repo": False, "status": "drifted"}]},
        {"name": "vendor-register", "status": "canonical_moved",
         "canonical": {"file": "ops/approvals.md", "error": "pattern did not match"}, "copies": []},
        {"name": "fine", "status": "in_sync", "canonical": {"file": "ops/approvals.md"}, "copies": []},
        {"name": "evil", "status": "canonical_moved", "canonical": {"file": "../../etc/passwd"}, "copies": []},
        {"name": "url", "status": "canonical_moved", "canonical": {"file": "https://forum.example.com/t/1"},
         "copies": []},
    ],
    "budgets": [{"budget": "claude-md", "file": "CLAUDE.md", "status": "over", "level": "error"}],
    "summary": {"problems": 2},
    "exit_code": 1,
}


@pytest.fixture
def tree(tmp_path, clock):
    src = make_repo(tmp_path / "src", {
        "ops/approvals.md": REGISTER,
        "docs/metrics.md": "Active users: 1,234\n",
        "data/stats.json": json.dumps({"stats": {"episodes": 80}, "episodes": [1, 2]}),
        ".ssot.yaml": MANIFEST,
    })
    store = store_on(tmp_path, clock, src)
    return src, store


def test_canonicals_become_registry_candidates_and_gaps_are_reported(tree):
    src, _ = tree
    found = drift.candidates(drift.load_manifest(src / ".ssot.yaml"), src)
    assert found.entries == [
        {"subject_prefix": "ssot/user-count", "ref": "docs/metrics.md",
         "select": {"kind": "regex", "pattern": "Active users:\\s*([\\d,]+)"}, "structured": []},
        {"subject_prefix": "ssot/episode-count", "ref": "data/stats.json",
         "select": {"kind": "json_path", "path": "$.stats.episodes"}, "structured": []},
    ]
    reasons = {s["fact"]: s["reason"] for s in found.skipped}
    assert set(reasons) == {"feed-length", "lookahead", "seat-price", "twice"}
    assert "single value" in reasons["feed-length"] and "another repository" in reasons["seat-price"]
    assert "cannot run" in reasons["lookahead"] and "exactly once" in reasons["twice"]
    # Each candidate parses as a registry entry the kernel accepts.
    from tendmemory import registry

    entries, problems = registry.parse(found.yaml())
    assert not problems and all(e.inert is None for e in entries)


def test_cli_sources_prints_and_never_writes_the_registry(tree, capsys):
    src, store = tree
    assert main(["--store", str(store.root), "drift", "sources", "--manifest", str(src / ".ssot.yaml")]) == 0
    out = capsys.readouterr()
    assert yaml.safe_load(out.out)[0]["subject_prefix"] == "ssot/user-count"
    assert "skipped feed-length" in out.err
    assert not (store.root / "sources.yaml").exists()


def test_events_mark_records_that_cite_a_moved_or_drifted_canonical(tree, tmp_path):
    src, store = tree
    rid = store.capture(selected_input()).id
    other = store.capture(selected_input(subject="vendor/nimbrel-analytics/approval-status",
                                         claim="Nimbrel is approved.")).id
    # A record resting on a URL: a report naming that URL as a "file" marks
    # nothing, because only local file paths are read from the report.
    store.capture(selected_input(subject="vendor/forum/limit", claim="The limit is 60.",
                                 sources=[SourceInput(ref="https://forum.example.com/t/1", channel="external")]))
    before = sorted(p.read_bytes() for p in (store.root / "records").glob("*.md"))
    found = drift.events(store, drift.parse_report(REPORT), "2026-12-07T12:00:00Z")
    assert set(found.marked) == {rid, other}
    assert found.marked[rid] == [{"fact": "vendor-register", "status": "canonical_moved", "file": "ops/approvals.md"}]
    assert found.exit_code == 1
    queue = json.loads((store.root / drift.QUEUE).read_text(encoding="utf-8"))
    assert queue[rid]["marks"][0]["fact"] == "vendor-register"
    # No record changes.
    assert sorted(p.read_bytes() for p in (store.root / "records").glob("*.md")) == before
    report = tmp_path / "r.json"
    report.write_text(json.dumps(dict(REPORT, facts=REPORT["facts"][2:3])), encoding="utf-8")
    assert main(["--store", str(store.root), "drift", "events", "--report", str(report)]) == 0


def test_report_input_is_checked(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("[1]", encoding="utf-8")
    with pytest.raises(drift.DriftError):
        drift.read_report(bad)
    bad.write_bytes(b"\xff")
    with pytest.raises(drift.DriftError):
        drift.read_report(bad)


def stub_checker(tmp_path, data, code=1):
    path = tmp_path / "ssot_check.py"
    path.write_text("import json, sys\nsys.stdout.write(%r)\nsys.exit(%d)\n" % (json.dumps(data), code), encoding="utf-8")
    return path


def test_budget_and_lint_run_the_checker_when_the_module_is_on(tree, tmp_path, capsys, monkeypatch):
    src, store = tree
    checker = stub_checker(tmp_path, REPORT)
    assert main(["--store", str(store.root), "drift", "budget", "--checker", str(checker)]) == 1
    assert "over: CLAUDE.md (claude-md)" in capsys.readouterr().out
    # lint: off by default, nothing from the checker.
    monkeypatch.setenv(drift.CHECKER_ENV, str(checker))
    main(["--store", str(store.root), "lint"])
    assert "context-drift" not in capsys.readouterr().out
    assert store.config_change("modules.context-drift", "on")["status"] == "applied"
    main(["--store", str(store.root), "lint"])
    out = capsys.readouterr().out
    assert "context-drift: user-count: drifted" in out and "context-drift: over: CLAUDE.md" in out


def test_missing_checker_is_reported_not_an_error(tree, capsys, monkeypatch):
    _, store = tree
    monkeypatch.delenv(drift.CHECKER_ENV, raising=False)
    assert main(["--store", str(store.root), "drift", "budget"]) == 2
    assert "checker" in capsys.readouterr().err


def test_json_path_translation():
    assert drift.json_path("stats.platforms.0.views") == "$.stats.platforms[0].views"
    assert drift.json_path("a.#") is None and drift.json_path("") is None
    assert drift.json_path("a.b c") == '$.a["b c"]'


# ------------------------------------------------- review round 1 (PR 31)


def test_the_checker_gets_no_credentials(tmp_path, monkeypatch):
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "TENDMEM_GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "NPM_TOKEN",
                 "SOME_API_KEY", "DB_PASSWORD"):
        monkeypatch.setenv(name, "sentinel-value")
    path = tmp_path / "envdump.py"
    path.write_text("import json, os, sys\nsys.stdout.write(json.dumps({'facts': [], 'env': sorted(os.environ)}))\n",
                    encoding="utf-8")
    code, data, problem = drift.run_checker(str(path), [])
    assert problem is None
    leaked = [n for n in data["env"] if any(k in n.upper() for k in ("TOKEN", "SECRET", "API_KEY", "PASSWORD"))]
    assert leaked == []
    assert any(n.upper() == "PATH" for n in data["env"])


@pytest.mark.parametrize("bad", [
    {"name": "a", "status": "drifted", "canonical": {"file": "ops/approvals.md"}, "copies": 5},
    {"name": "a", "status": "drifted", "canonical": {"file": "ops/approvals.md"}, "copies": [1, "x", None]},
    {"name": "a", "status": "drifted", "canonical": ["ops/approvals.md"], "copies": []},
    {"name": "a", "status": "drifted", "canonical": {"file": 7}, "copies": [{"file": ["x"], "status": "drifted"}]},
    {"name": ["a"], "status": "drifted", "canonical": {"file": "ops/approvals.md"}},
])
def test_malformed_report_entries_are_skipped_not_errors(tree, bad):
    _, store = tree
    rid = store.capture(selected_input()).id
    found = drift.events(store, drift.parse_report({"facts": [bad]}), "2026-12-07T12:00:00Z")
    # Only a well-formed canonical file marks; a malformed part names none.
    canon = bad["canonical"].get("file") if isinstance(bad["canonical"], dict) else None
    marks = canon == "ops/approvals.md" and bad["name"] == "a"
    want = {rid: [{"fact": "a", "status": "drifted", "file": canon}]} if marks else {}
    assert found.marked == want


# ------------------------------------------------- review round 2 (PR 31)


def test_the_checker_env_is_an_allowlist(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://user:pw@db/x")
    monkeypatch.setenv("SOME_SERVICE_DSN", "sentinel-value")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    path = tmp_path / "envdump.py"
    path.write_text("import json, os, sys" + chr(10) +
                    "sys.stdout.write(json.dumps({'facts': [], 'env': sorted(os.environ)}))" + chr(10),
                    encoding="utf-8")
    code, data, problem = drift.run_checker(str(path), [])
    assert problem is None
    names = {n.upper() for n in data["env"]}
    assert "DATABASE_URL" not in names and "SOME_SERVICE_DSN" not in names
    assert "LC_ALL" in names and "PATH" in names


@pytest.mark.parametrize("value,marks", [(False, True), ("absent", True), (0, False), (None, False),
                                         ("false", False), (True, False)])
def test_a_copy_marks_only_when_cross_repo_is_false_or_absent(tree, value, marks):
    _, store = tree
    rid = store.capture(selected_input()).id
    copy = {"file": "ops/approvals.md", "status": "drifted"}
    if value != "absent":
        copy["cross_repo"] = value
    fact = {"name": "user-count", "status": "drifted", "canonical": {"file": "docs/metrics.md"}, "copies": [copy]}
    found = drift.events(store, drift.parse_report({"facts": [fact]}), "2026-12-07T12:00:00Z")
    want = {rid: [{"fact": "user-count", "status": "drifted", "file": "ops/approvals.md"}]} if marks else {}
    assert found.marked == want


def test_the_queue_is_written_through_a_fresh_temporary_file(tree):
    """A file (or a link) already at the old fixed temporary name is never
    written through: the queue goes through a fresh name and a rename."""
    _, store = tree
    rid = store.capture(selected_input()).id
    queue = store.root / drift.QUEUE
    queue.parent.mkdir(parents=True, exist_ok=True)
    planted = queue.with_name(queue.name + ".tmp")
    planted.write_text("planted" + chr(10), encoding="utf-8")
    fact = {"name": "vendor-register", "status": "canonical_moved", "canonical": {"file": "ops/approvals.md"},
            "copies": []}
    drift.events(store, drift.parse_report({"facts": [fact]}), "2026-12-07T12:00:00Z")
    assert planted.read_text(encoding="utf-8") == "planted" + chr(10)
    assert rid in json.loads(queue.read_text(encoding="utf-8"))
    assert sorted(p.name for p in queue.parent.iterdir()) == sorted([queue.name, planted.name])
    target = store.root / "records" / (rid + ".md")
    before = target.read_bytes()
    planted.unlink()
    try:
        planted.symlink_to(target)
    except OSError:
        return
    drift.events(store, drift.parse_report({"facts": [fact]}), "2026-12-07T12:00:00Z")
    assert target.read_bytes() == before


def test_the_queue_is_never_written_through_a_linked_directory(tree, tmp_path):
    """A directory link committed in the store (here `.derived`) would carry
    the queue outside it: refused with the fixed error, nothing written."""
    _, store = tree
    store.capture(selected_input())
    outside = tmp_path / "outside"
    outside.mkdir()
    derived = store.root / ".derived"
    if derived.exists():
        shutil.rmtree(derived)
    try:
        derived.symlink_to(outside, target_is_directory=True)
    except OSError:
        # Windows without the symlink privilege: a junction needs none.
        made = os.name == "nt" and subprocess.run(["cmd", "/c", "mklink", "/J", str(derived), str(outside)],
                                                  capture_output=True).returncode == 0
        if not made:
            pytest.skip("cannot make a directory link here")
    fact = {"name": "vendor-register", "status": "canonical_moved", "canonical": {"file": "ops/approvals.md"},
            "copies": []}
    with pytest.raises(drift.DriftError, match="outside the store"):
        drift.events(store, drift.parse_report({"facts": [fact]}), "2026-12-07T12:00:00Z")
    assert list(outside.iterdir()) == []


def test_the_checker_output_is_capped(tmp_path, monkeypatch):
    """Output past the cap is refused, never parsed (#44)."""
    monkeypatch.setattr(drift, "MAX_REPORT", 1024)
    path = tmp_path / "loud.py"
    path.write_text("import json, sys\nsys.stdout.write(json.dumps({'facts': [], 'pad': 'x' * 4096}))\n",
                    encoding="utf-8")
    code, data, problem = drift.run_checker(str(path), [])
    assert data is None and "too large" in problem
