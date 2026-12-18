"""The optional pre-commit framework hook checks exactly one supplied range."""
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest
import yaml

from conftest import REGISTER, commit_files, git, make_repo, selected_input, store_on
from tendmemory import ci, pre_commit


MANIFEST = Path(__file__).resolve().parents[1] / ".pre-commit-hooks.yaml"
CHANGED = REGISTER.replace("| Acme Hosting | Pending |", "| Acme Hosting | Approved |")


@pytest.fixture
def project(sstore, src, monkeypatch):
    sstore.config_change("modules.ci", True)
    sstore.capture(selected_input())
    monkeypatch.chdir(src)
    monkeypatch.setenv("TENDMEM_STORE", str(sstore.root))
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", git(src, "rev-parse", "HEAD").strip())
    monkeypatch.setenv("PRE_COMMIT_TO_REF", "HEAD")
    return src, sstore


def snapshot(path):
    # Include the index, object database, caches and ignored local files.
    return {p.relative_to(path): p.read_bytes() for p in path.rglob("*") if p.is_file()}


def test_manifest_checks_pushed_commit_not_head_or_index(project):
    src, store = project
    [hook] = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    assert hook["id"] == "tendmem-impact"
    assert hook["language"] == "python"
    assert hook["stages"] == ["pre-push"]
    assert hook["always_run"] and not hook["pass_filenames"]
    command = shlex.split(hook["entry"])
    assert command[0] == "python" and "-I" in command
    command[0] = sys.executable
    commit_files(src, {"ops/approvals.md": CHANGED}, "pushed")
    pushed = git(src, "rev-parse", "HEAD").strip()
    commit_files(src, {"ops/approvals.md": REGISTER}, "back at original")
    # The framework starts the hook at the checkout root. The checkout
    # cannot provide the code to run, even via PYTHONPATH.
    (src / "tendmemory.py").write_text("raise RuntimeError('wrong package')", encoding="utf-8")
    (src / "ops/approvals.md").write_text(CHANGED, encoding="utf-8")
    git(src, "add", "--", "ops/approvals.md")
    before = snapshot(src), snapshot(store.root)

    def run(target):
        env = dict(os.environ, PRE_COMMIT_TO_REF=target, PYTHONPATH=str(src))
        return subprocess.run(command, cwd=src, env=env, capture_output=True, text=True, encoding="utf-8")

    changed = run(pushed)
    assert changed.returncode == ci.EXIT_AFFECTED, changed.stderr
    assert "vendor-acme-hosting-approval-status" in changed.stdout and "source changed" in changed.stdout
    for private in ("ops/approvals.md", "Pending", "Approved", "Acme Hosting", str(store.root)):
        assert private not in changed.stdout + changed.stderr
    unchanged = run("HEAD")
    assert unchanged.returncode == ci.EXIT_NONE, unchanged.stderr
    assert "0 records with a changed span" in unchanged.stdout
    assert (snapshot(src), snapshot(store.root)) == before


def test_missing_or_unusable_range_fails_without_echoing_refs(project, monkeypatch, capsys):
    for name in ("PRE_COMMIT_FROM_REF", "PRE_COMMIT_TO_REF"):
        with monkeypatch.context() as patch:
            for value in (None, "", " ", "0" * 40, "--help", "private-branch-does-not-exist"):
                if value is None:
                    patch.delenv(name)
                else:
                    patch.setenv(name, value)
                assert pre_commit.main([]) == ci.EXIT_CONFIG
                out, err = capsys.readouterr()
                assert not out and "configuration error" in err and "private-branch" not in err


def test_requires_explicit_store_and_approved_ci_module(sstore, src, monkeypatch, capsys):
    monkeypatch.chdir(src)
    monkeypatch.delenv("TENDMEM_STORE", raising=False)
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", "HEAD")
    monkeypatch.setenv("PRE_COMMIT_TO_REF", "HEAD")
    assert pre_commit.main([]) == ci.EXIT_CONFIG
    assert "TENDMEM_STORE" in capsys.readouterr().err
    args = ["--store", os.path.relpath(sstore.root, src)]
    assert pre_commit.main(args) == ci.EXIT_CONFIG
    assert "modules.ci" in capsys.readouterr().err
    sstore.config_change("modules.ci", True)
    assert pre_commit.main(args) == ci.EXIT_NONE
    with (sstore.root / "config.yaml").open("a", encoding="utf-8") as config:
        config.write("# unapproved edit\n")
    assert pre_commit.main(args) == ci.EXIT_CONFIG


def test_wrong_checkout_fails_even_when_both_refs_resolve(project, tmp_path, monkeypatch, capsys):
    src, store = project
    other = make_repo(tmp_path / "private-clone", {"ops/approvals.md": REGISTER})
    monkeypatch.chdir(other)
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", "HEAD")
    assert pre_commit.main([]) == ci.EXIT_CONFIG
    out, err = capsys.readouterr()
    assert not out and "checkout being pushed" in err
    assert str(src) not in err and str(other) not in err and str(store.root) not in err


def test_source_root_can_be_a_project_subdirectory(tmp_path, clock, monkeypatch):
    repo = make_repo(tmp_path / "repo", {"project/ops/approvals.md": REGISTER})
    store = store_on(tmp_path, clock, repo / "project")
    store.config_change("modules.ci", True)
    store.capture(selected_input())
    commit_files(repo, {"project/ops/approvals.md": CHANGED})
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PRE_COMMIT_FROM_REF", "HEAD~1")
    monkeypatch.setenv("PRE_COMMIT_TO_REF", "HEAD")
    assert pre_commit.main(["--store", str(store.root)]) == ci.EXIT_AFFECTED
