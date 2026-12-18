"""Explicit subprojects share the ordinary selector validation and read limits."""
import json

import pytest

from conftest import git, write_files
from tendmemory import selectors
from tendmemory.cli import main
from tendmemory.reader import SourceRoot
from tendmemory.selector_hints import project_hints
from tendmemory.suggest import suggest


@pytest.mark.parametrize("command", [
    "npm --prefix apps/web run test:ci", "npm --prefix=apps/web run test:ci",
    "pnpm -C apps/web run test:ci", "yarn --cwd apps/web test:ci", "bun --cwd apps/web run test:ci",
])
def test_project_script_forms(command):
    _, make, scripts, env, refs = project_hints(command, "apps/web")
    assert refs == ["apps/web/package.json"]
    assert scripts == ["test:ci"] and not make and not env


@pytest.mark.parametrize("directory", [
    "", ".", "..", "apps/../outside", "apps//web", ".GIT", "apps/.git/objects",
    "C:/dev", "/tmp", "apps\\web", "https://example.org", "apps/.. ", "apps/.", "foo./app",
])
def test_out_of_scope_directories_are_rejected(directory):
    with pytest.raises(ValueError, match="relative project directory"):
        project_hints("make fast", directory)


def test_conflicting_directory_is_not_reinterpreted():
    with pytest.raises(ValueError, match="same path"):
        project_hints("npm --prefix other run test", "apps/web")


def test_project_refs_stay_under_the_requested_directory():
    claim = "Use make --directory=apps/api verify and TEST_MODE. See Setup in docs/start.md or ../readme.md."
    _, targets, _, variables, refs = project_hints(claim, "apps/api")
    assert targets == ["verify"] and variables == ["TEST_MODE"]
    assert refs == ["apps/api/docs/start.md", "apps/api/Makefile", "apps/api/.env.example",
                    "apps/api/.env.sample", "apps/api/.env.template"]


def test_cli_suggests_only_selected_project_and_writes_nothing(sstore, src, capsys):
    recipe = "fast: prepare\n\tpytest -q\n"
    write_files(src, {
        "Makefile": "fast:\n\twrong-root\n",
        "apps/web/Makefile": recipe,
        "apps/web/package.json": '{"scripts":{"test:ci":"run-internal"}}',
        "apps/web/.env.example": "TEST_MODE=preview\n",
        "apps/web/docs/start.md": "## Setup\nInstall dependencies\n",
    })
    head = git(sstore.root, "rev-parse", "HEAD")
    claim = "See Setup in docs/start.md. Use make -C apps/web fast, npm run test:ci and $TEST_MODE."
    assert main(["--store", str(sstore.root), "suggest", "--directory", "apps/web",
                 "--claim", claim, "--json"]) == 0
    output = capsys.readouterr().out
    assert all(value not in output for value in ("preview", "run-internal", "Install dependencies", "pytest"))
    result = json.loads(output)
    choices = {item["ref"]: item["select"] for item in result["suggestions"]}
    assert set(choices) == {"apps/web/" + name for name in (
        "Makefile", "package.json", ".env.example", "docs/start.md")}
    assert selectors.select(recipe, choices["apps/web/Makefile"]).span == recipe.rstrip()
    assert choices["apps/web/package.json"]["path"] == '$.scripts["test:ci"]'
    assert choices["apps/web/docs/start.md"]["heading"] == "Setup"
    assert git(sstore.root, "rev-parse", "HEAD") == head and not git(sstore.root, "status", "--porcelain")


def test_no_root_fallback_or_read_of_live_environment(sstore, src, monkeypatch):
    write_files(src, {"package.json": '{"scripts":{"test":"root"}}', "site/.env": "TEST_MODE=live"})
    seen = []
    read = SourceRoot.read

    def track(root, ref, *args):
        seen.append(ref)
        return read(root, ref, *args)

    monkeypatch.setattr(SourceRoot, "read", track)
    report = suggest(sstore, "Use npm test and TEST_MODE.", directory="site")
    assert not report["suggestions"]
    assert not suggest(sstore, "See ../package.json and .env.", directory="site")["suggestions"]
    assert set(seen) == {"site/package.json", "site/.env.example", "site/.env.sample", "site/.env.template"}


def test_duplicate_target_stays_ambiguous(sstore, src):
    write_files(src, {"site/Makefile": "fast:\n\tone\nfast:\n\ttwo\n"})
    report = suggest(sstore, "make fast", directory="site")
    assert not report["suggestions"] and "Several" in " ".join(report["notes"])


def test_project_directory_link_cannot_read_another_project(sstore, src):
    write_files(src, {"other/Makefile": "fast:\n\ttest\n"})
    try:
        (src / "site").symlink_to(src / "other", target_is_directory=True)
    except OSError:
        pytest.skip("creating symlinks is not supported")
    report = suggest(sstore, "make fast", directory="site")
    assert not report["suggestions"] and "link" in " ".join(report["notes"])


def test_one_file_limit_across_the_project(sstore, src):
    files = {f"site/info{i}.txt": "instructions" for i in range(10)}
    write_files(src, files)
    claim = " ".join(f"info{i}.txt" for i in range(10))
    report = suggest(sstore, claim, directory="site")
    assert [item["ref"] for item in report["suggestions"]] == list(files)[:8]
    assert "first eight" in " ".join(report["notes"])


@pytest.mark.parametrize("extra", [["--capture"], ["--source", "Makefile"], ["--select", '{"kind":"whole"}']])
def test_project_mode_requires_a_separate_capture(sstore, extra, capsys):
    args = ["--store", str(sstore.root), "suggest", "--directory", "app", "--claim", "make fast"]
    assert main(args + extra) != 0
    assert "--directory" in capsys.readouterr().err


def test_missing_explicit_template_is_reported(sstore):
    assert "File not found" in " ".join(suggest(sstore, "See config/.env.sample")["notes"])
    notes = suggest(sstore, "make check", directory="apps/web")["notes"]
    assert "drop --directory" in " ".join(notes)
    assert "File not found" in " ".join(notes)
