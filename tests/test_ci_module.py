"""Stage 3: the ci module (docs/MODULES.md section 17). `impact --ci` exit
codes hold in the pre-push hook and in the GitHub Action.

The hook is tested with a real `git push` to a local bare repository. The
Action is tested with a local harness that runs its composite steps through
Git's bash, as a runner would, with the step's env and GITHUB_OUTPUT and
GITHUB_STEP_SUMMARY files.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import ACME_ROW, REGISTER, commit_files, git, make_repo, selected_input, store_on
from tendmemory import ci
from tendmemory.cli import main

REPO = Path(__file__).resolve().parents[1]
ACTION = REPO / "ci" / "github-action" / "action.yml"
SCRIPTS = Path(sys.executable).parent


def bash():
    """Git's bash, never the System32 WSL launcher."""
    gitexe = shutil.which("git")
    if os.name == "nt" and gitexe:
        for top in Path(gitexe).resolve().parents[:3]:
            for cand in (top / "bin" / "bash.exe", top / "usr" / "bin" / "bash.exe"):
                if cand.is_file():
                    return str(cand)
        return None
    return shutil.which("bash")


def tendmem_on_path(env):
    env = dict(env)
    env["PATH"] = str(SCRIPTS) + os.pathsep + env.get("PATH", "")
    return env


@pytest.fixture
def setup(tmp_path, clock):
    src = make_repo(tmp_path / "src", {"ops/approvals.md": REGISTER, "README.md": "readme\n"})
    store = store_on(tmp_path, clock, src)
    store.capture(selected_input())
    base = git(src, "rev-parse", "HEAD").strip()
    return src, store, base


def change_row(src):
    commit_files(src, {"ops/approvals.md": REGISTER.replace("| Acme Hosting | Pending |", "| Acme Hosting | Approved |")})


# ----------------------------------------------------------------- report


def test_report_exit_codes_and_no_text(setup):
    src, store, base = setup
    commit_files(src, {"README.md": "other\n"})
    assert ci.report(store, base).exit_code == 0
    change_row(src)
    r = ci.report(store, base)
    assert r.exit_code == 1 and [a["id"] for a in r.affected] == ["vendor-acme-hosting-approval-status"]
    md = r.markdown()
    assert "`vendor-acme-hosting-approval-status` | source changed | none open" in md
    # No claim text, locator or quote reaches a pull request.
    assert "Acme Hosting migration" not in md and "ops/approvals.md" not in md and "Pending" not in md
    assert ci.NO_PROPOSALS in r.markdown(with_text=True)
    assert ci.report(store, "no-such-ref").exit_code == 2


def test_cli_report_writes_the_file_and_returns_the_code(setup, tmp_path):
    src, store, base = setup
    change_row(src)
    out = tmp_path / "report.md"
    assert main(["--store", str(store.root), "ci", "report", "--base", base, "--out", str(out)]) == 1
    assert "source changed" in out.read_text(encoding="utf-8")
    assert main(["--store", str(store.root), "ci", "report", "--out", str(out)]) == 2


# --------------------------------------------------------------- the hook


def _push(src, bare, env, ref="main"):
    return subprocess.run(["git", "-C", str(src), "push", "-q", str(bare), "HEAD:refs/heads/" + ref],
                          capture_output=True, text=True, env=env)


def test_pre_push_hook_with_a_real_push(setup, tmp_path):
    if bash() is None:
        pytest.skip("no POSIX shell for git hooks")
    src, store, base = setup
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(src, "remote", "add", "origin", str(bare))
    hook = ci.install_hook(store, command=Path(sys.executable).as_posix() + " -m tendmemory.cli")
    assert ci.HOOK_MARK in hook.read_text(encoding="utf-8")
    env = tendmem_on_path(os.environ)
    # A new branch with no commit the remote has: nothing to compare, exit 0.
    assert _push(src, "origin", env).returncode == 0
    git(src, "fetch", "-q", "origin")
    # A push that changes no selected span.
    commit_files(src, {"README.md": "changed\n"})
    assert _push(src, "origin", env).returncode == 0
    git(src, "fetch", "-q", "origin")
    # A push that changes the span a record selects is stopped with exit 1.
    change_row(src)
    pushed = _push(src, "origin", env)
    assert pushed.returncode != 0 and "vendor-acme-hosting-approval-status" in pushed.stdout + pushed.stderr
    remote_head = git(bare, "rev-parse", "refs/heads/main").strip()
    assert remote_head != git(src, "rev-parse", "HEAD").strip()
    # A new branch from there: compared with where it leaves the remote's history.
    assert _push(src, "origin", env, ref="topic").returncode != 0
    # Deleting a ref changes no span: the hook lets it through.
    git(src, "push", "-q", "origin", "refs/remotes/origin/main:refs/heads/gone")
    assert subprocess.run(["git", "-C", str(src), "push", "-q", "origin", ":refs/heads/gone"],
                          capture_output=True, env=env).returncode == 0


def test_pre_push_lines_zero_shas_and_config_error(setup):
    src, store, base = setup
    change_row(src)
    head = git(src, "rev-parse", "HEAD").strip()
    code, reports = ci.pre_push(store, ["refs/heads/x %s refs/heads/x %s" % (ci.ZERO, base)])
    assert code == 0 and reports == []    # a delete
    code, reports = ci.pre_push(store, ["refs/heads/x %s refs/heads/x %s" % (head, base)])
    assert code == 1
    code, _ = ci.pre_push(store, ["garbage", "refs/heads/x --upload-pack=evil refs/heads/x %s" % base])
    assert code == 0
    code, reports = ci.pre_push(store, ["refs/heads/x %s refs/heads/x %s" % (head, "f" * 40)])
    assert code == 2


def test_install_hook_refuses_a_foreign_hook_and_a_repo_in_the_store(setup):
    src, store, _ = setup
    hooks = src / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "pre-push").write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
    from tendmemory.store import StoreError

    with pytest.raises(StoreError, match="did not write"):
        ci.install_hook(store)
    assert ci.install_hook(store, force=True).read_text(encoding="utf-8").startswith("#!/bin/sh")
    with pytest.raises(StoreError, match="inside the store"):
        ci.install_hook(store, repo=store.root)


# ------------------------------------------------------------- the Action


def run_action(inputs, workspace, extra_env=None):
    """Run the composite action's steps as a runner would: each `run`
    through bash with its env, ${{ inputs.* }} and ${{ github.* }} filled
    only in env values and `if:` conditions, never in the script."""
    spec = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    values = {k: str(v.get("default", "")) for k, v in spec["inputs"].items()}
    values.update(inputs)
    out, summary = workspace / "gh-output", workspace / "gh-summary"
    out.write_text("", encoding="utf-8")
    summary.write_text("", encoding="utf-8")
    github = {"github.event.pull_request.base.sha": (extra_env or {}).get("PR_BASE", "")}

    def fill(text):
        import re

        def sub(m):
            key = m.group(1).strip()
            if key.startswith("inputs."):
                return values[key[len("inputs."):]]
            return github.get(key, "")
        return re.sub(r"\$\{\{([^}]*)\}\}", sub, text)

    code = 0
    for step in spec["runs"]["steps"]:
        assert "${{" not in step.get("run", ""), "inputs must reach run scripts through env"
        cond = step.get("if")
        if cond:
            left, right = [x.strip().strip("'") for x in cond.split("==")]
            if values[left[len("inputs."):]] != right:
                continue
        env = tendmem_on_path(os.environ)
        env.update({k: fill(str(v)) for k, v in (step.get("env") or {}).items()})
        env.update(GITHUB_OUTPUT=str(out), GITHUB_STEP_SUMMARY=str(summary))
        proc = subprocess.run([bash(), "-e", "-c", step["run"]], cwd=str(workspace), env=env,
                              capture_output=True, text=True)
        code = proc.returncode
        if code != 0:
            break
    outputs = dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines() if "=" in line)
    return code, outputs, summary.read_text(encoding="utf-8")


def test_action_definition_shape():
    spec = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    assert spec["runs"]["using"] == "composite"
    for step in spec["runs"]["steps"]:
        assert step.get("shell") == "bash" and "${{" not in step.get("run", "")
    assert "comment" not in ACTION.read_text(encoding="utf-8").lower().split("posts no comment")[1]


def test_action_exit_codes_through_a_local_harness(setup, tmp_path):
    if bash() is None:
        pytest.skip("no bash")
    src, store, base = setup
    ws = tmp_path / "ws"
    ws.mkdir()
    store_rel = os.path.relpath(store.root, ws)
    code, outputs, summary = run_action({"store": store_rel, "install": "false", "base": base}, ws)
    assert code == 0 and outputs["exit-code"] == "0" and "0 records with a changed span" in summary
    change_row(src)
    code, outputs, summary = run_action({"store": store_rel, "install": "false"}, ws, {"PR_BASE": base})
    assert code == 1 and outputs["exit-code"] == "1" and "vendor-acme-hosting-approval-status" in summary
    assert (ws / "tendmem-impact.md").is_file()
    code, outputs, _ = run_action({"store": store_rel, "install": "false", "base": "no-such-ref"}, ws)
    assert code == 2 and outputs["exit-code"] == "2"
    # A base input carrying shell syntax is data, never run.
    code, _, _ = run_action({"store": store_rel, "install": "false", "base": "$(touch pwned)"}, ws)
    assert code == 2 and not (ws / "pwned").exists()
