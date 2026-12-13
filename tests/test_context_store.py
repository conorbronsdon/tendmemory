"""An explicit workspace proposal reads metadata and grants no trust."""
import json
import os
from pathlib import Path

import pytest

from conftest import git, write_files
from test_apply import at_terminal
from tendmemory import context_store, reader, registry
from tendmemory.cli import main
from tendmemory.store import StoreError
from tendmemory.verify import Verifier


def invoke(store, *args):
    return main(["--store", str(store.root), "context", "draft", *args])


def test_draft_metadata_only_and_no_writes(sstore, src, monkeypatch, capsys):
    files = {
        "state/project.yaml": "owner: privatecanary",
        "state/Phase II.json": '{"stage": "privatecanary"}',
        "Decision Log.md": "# Decisions\nprivatecanary\n",
        "unrelated.md": "another privatecanary",
    }
    write_files(src, files)
    existing = sstore.root / "sources.yaml"
    existing.write_text("- subject_prefix: unrelated\n  ref: unrelated.md\n")
    before = {path: path.read_bytes() for path in [existing, *(src / ref for ref in files)]}
    heads = [git(repo, "rev-parse", "HEAD") for repo in (sstore.root, src)]
    old_open, old_iterdir = Path.open, Path.iterdir

    def guarded(path, *args, **kwargs):
        if path in before:
            pytest.fail("opened a workspace file or existing registry")
        return old_open(path, *args, **kwargs)

    def listing(path):
        if path == src or src in path.parents:
            pytest.fail("scanned the workspace")
        return old_iterdir(path)

    args = ("--state", "project/status", "state/project.yaml",
            "--state", "project/phase", "state/Phase II.json",
            "--decision-log", "project/decisions", "Decision Log.md")
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", guarded)
        patch.setattr(Path, "iterdir", listing)
        patch.setattr(reader.SourceRoot, "read", lambda *a: pytest.fail("read source contents"))
        assert invoke(sstore, *args) == 0
        text = capsys.readouterr().out
        assert invoke(sstore, *args, "--json") == 0
        report = json.loads(capsys.readouterr().out)

    entries, problems = registry.parse(text)
    assert "Proposal only" in text and "tendmem suggest" in text
    assert not problems and len(entries) == 3
    assert report["advisory"] and len(report["entries"]) == 3
    assert all(not e.inert and e.select is None and e.structured == () for e in entries)
    for i, e in enumerate(entries):
        assert e.subject_prefix == args[3 * i + 1] and e.ref == args[3 * i + 2]
        assert report["entries"][i] == {"subject_prefix": e.subject_prefix, "ref": e.ref, "structured": []}
    assert all(s not in text + json.dumps(report) for s in ("privatecanary", "unrelated", str(src)))
    assert [git(repo, "rev-parse", "HEAD") for repo in (sstore.root, src)] == heads
    assert all(path.read_bytes() == data for path, data in before.items())
    assert git(sstore.root, "status", "--porcelain").strip() == "?? sources.yaml"


def test_review_and_selector_workflow(sstore, src, capsys, at_terminal):
    ref = "state/decisions.md"
    write_files(src, {ref: "# Decisions\n## Rollout\nStart next year.\n"})
    assert invoke(sstore, "--decision-log", "project/decisions", ref) == 0
    candidate = capsys.readouterr().out
    assert not (sstore.root / "sources.yaml").exists()
    assert main(["--store", str(sstore.root), "suggest", "--source", ref,
                 "--claim", "Read Rollout.", "--json"]) == 0
    choice, = json.loads(capsys.readouterr().out)["suggestions"]
    assert choice["select"] == {"kind": "heading", "heading": "Rollout"}

    # A person manually saves the proposal and approves the unchanged draft.
    (sstore.root / "sources.yaml").write_text(candidate, encoding="utf-8")
    pending = sstore.registry_approve()
    assert pending["status"] == "pending" and not sstore.registry().approved
    sstore.config_confirm(pending["request_id"], True)
    assert sstore.registry().approved
    verifier = Verifier(sstore)
    entry, = verifier.entries()
    for selector in (choice["select"], {"kind": "whole"}, {"kind": "json_path", "path": "$.owner"}):
        assert verifier.resolved_class("project/decisions/rollout", ref, selector) == "untrusted"
        assert registry.claim_scope(entry, selector, "") == (False, None)

    # A separate, intentional pointer capture stores the selector and digest only.
    select = json.dumps(choice["select"])
    assert main(["--store", str(sstore.root), "capture", "--mode", "pointer",
                 "--subject", "project/decisions/rollout", "--claim", "Read the rollout decision in the log.",
                 "--source", ref, "--select", select, "--pointer", ref, "--pointer-select", select,
                 "--invalidated-if", "event:The decision log moves."]) == 0
    record, = (sstore.root / "records").glob("*.md")
    text = record.read_text(encoding="utf-8")
    assert "Start next year." not in text and "sha256:" in text


@pytest.mark.parametrize("ref", [
    "/tmp/data.md", "../other.md", "~/mine.md", "a\\b.md", "github:example/issues/2",
    "http://localhost/source.md", ".git/config.md", ".sidecar/private.md", ".env.yaml",
    "state/secret-{2}.md", "state/*", "state/current.exe", "state/bad\nname.md",
    "privatecanary@example.com.md", "state/sk-" + "a" * 25 + ".md", "absent.md",
])
def test_unsafe_or_missing_paths_never_echo_or_yield_partial_results(sstore, capsys, ref):
    assert invoke(sstore, "--state", "one", "ops/approvals.md", "--decision-log", "two", ref) == 1
    out = capsys.readouterr()
    assert not out.out and ref not in out.err and "entry 2" in out.err


def test_disjoint_paths_and_bounded_inputs(sstore, src, capsys):
    write_files(src, {"decisions.md": "Review", "empty.md": "", "big.md": "a" * reader.MAX_BYTES})
    state = ("--state", "ops", "ops/approvals.md")
    for args in [
        (), state * 17, state + ("--decision-log", "ops/team", "decisions.md"),
        state + ("--state", "other", "ops/approvals.md"),
        state + ("--state", "large", "big.md"),
        ("--state", "empty", "empty.md"), ("--state", "ops/*", "ops/approvals.md"),
        ("--state", "bad\n", "ops/approvals.md"), ("--state", "x" * 161, "ops/approvals.md"),
        ("--decision-log", "a", "decisions.md") * 2,
    ]:
        assert invoke(sstore, *args) == 1
        assert not capsys.readouterr().out


def test_other_stores_links_and_non_files_refused(sstore, src):
    write_files(src, {"nested/config.yaml": "store", "nested/records/a.md": "text"})
    (src / "nested/receipts").mkdir()
    (src / "directory.md").mkdir()
    refs = ["nested/records/a.md", "directory.md"]
    if hasattr(os, "mkfifo"):
        os.mkfifo(src / "fifo.md")
        refs.append("fifo.md")
    try:
        os.link(src / "ops/approvals.md", src / "hard.md")
        refs.append("hard.md")
        (src / "linked").symlink_to(src / "ops", target_is_directory=True)
        refs.append("linked/approvals.md")
    except OSError:
        pass
    for ref in refs:
        with pytest.raises(StoreError, match="regular file"):
            context_store.draft(sstore, states=[("ops", ref)])


def test_guards_configuration(standard, minimal):
    for store, problem in [(minimal, "source-registry"), (standard, "source_root")]:
        with pytest.raises(StoreError, match=problem):
            context_store.draft(store, states=[("ops", "ops/approvals.md")])


def test_refuses_unfinished_restore(sstore, monkeypatch):
    monkeypatch.setattr(sstore, "_unfinished_restore", lambda: "unfinished restore")
    with pytest.raises(StoreError, match="unfinished restore"):
        context_store.draft(sstore, states=[("ops", "ops/approvals.md")])
