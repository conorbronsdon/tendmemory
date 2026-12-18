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
NL = chr(10)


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


def run_action(inputs, workspace, extra_env=None, path_first=None, runner_temp=None):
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
        if path_first:
            env["PATH"] = str(path_first) + os.pathsep + env["PATH"]
        env.update({k: fill(str(v)) for k, v in (step.get("env") or {}).items()})
        temp = runner_temp or (workspace.parent / "runner-temp")
        temp.mkdir(exist_ok=True)
        env.update(GITHUB_OUTPUT=str(out), GITHUB_STEP_SUMMARY=str(summary), RUNNER_TEMP=str(temp),
                   GITHUB_WORKSPACE=str(workspace))
        env.update({k: v for k, v in (extra_env or {}).items() if k != "PR_BASE"})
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
    # The report is a fresh runner-owned file, never a path in the checkout.
    report = Path(outputs["report-file"])
    assert report.parent == tmp_path / "runner-temp" and "vendor-acme-hosting-approval-status" in report.read_text(
        encoding="utf-8")
    assert not (ws / "tendmem-impact.md").exists()
    code, outputs, _ = run_action({"store": store_rel, "install": "false", "base": "no-such-ref"}, ws)
    assert code == 2 and outputs["exit-code"] == "2"
    # A base input carrying shell syntax is data, never run.
    code, _, _ = run_action({"store": store_rel, "install": "false", "base": "$(touch pwned)"}, ws)
    assert code == 2 and not (ws / "pwned").exists()


def test_action_publishes_only_the_report_this_run_produced(setup, tmp_path):
    """A file planted in the checkout, or left by a run where tendmem did
    not write, never reaches the job summary or the outputs."""
    if bash() is None:
        pytest.skip("no bash")
    src, store, base = setup
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "tendmem-impact.md").write_text("INJECTED summary" + NL, encoding="utf-8")
    spec = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    assert "report-file" not in spec["inputs"]
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "python").write_text("#!/bin/sh" + NL + "exit 3" + NL, encoding="utf-8", newline=NL)
    os.chmod(fake / "python", 0o755)
    code, outputs, summary = run_action({"store": os.path.relpath(store.root, ws), "install": "false",
                                         "base": base}, ws, path_first=fake)
    assert code == 3 and summary == "" and outputs.get("exit-code") == "3"
    assert "INJECTED" not in summary and "report-file" not in outputs


def test_action_refuses_control_characters_in_output_values(setup, tmp_path):
    if bash() is None or os.name == "nt":
        pytest.skip("needs a file name with a newline")
    src, store, base = setup
    ws = tmp_path / "ws"
    ws.mkdir()
    temp = tmp_path / ("tmp" + NL + "injected=1")
    temp.mkdir()
    code, outputs, summary = run_action({"store": os.path.relpath(store.root, ws), "install": "false",
                                         "base": base}, ws, runner_temp=temp)
    assert code != 0 and "injected" not in outputs and "report-file" not in outputs


def test_report_out_refuses_links_and_non_regular_files(setup, tmp_path, capsys):
    src, store, base = setup
    target = tmp_path / "victim.txt"
    target.write_text("keep" + NL, encoding="utf-8")
    as_dir = tmp_path / "a-dir"
    as_dir.mkdir()
    assert main(["--store", str(store.root), "ci", "report", "--base", base, "--out", str(as_dir)]) == 2
    assert "not a regular file" in capsys.readouterr().err
    link = tmp_path / "link.md"
    try:
        link.symlink_to(target)
    except OSError:
        return
    assert main(["--store", str(store.root), "ci", "report", "--base", base, "--out", str(link)]) == 2
    assert target.read_text(encoding="utf-8") == "keep" + NL and link.is_symlink()
    dangling = tmp_path / "dangling.md"
    dangling.symlink_to(tmp_path / "nowhere" / "x.md")
    assert main(["--store", str(store.root), "ci", "report", "--base", base, "--out", str(dangling)]) == 2
    assert not (tmp_path / "nowhere").exists()


def test_install_hook_needs_its_exact_header(setup):
    from tendmemory.store import StoreError

    src, store, _ = setup
    hooks = src / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    hook = hooks / "pre-push"
    # A foreign hook that merely mentions the marker is not ours.
    hook.write_text("#!/bin/sh" + NL + "echo hi" + NL + ci.HOOK_MARK + NL, encoding="utf-8")
    with pytest.raises(StoreError, match="did not write"):
        ci.install_hook(store)
    assert ci.install_hook(store, force=True).read_text(encoding="utf-8").startswith(ci.HOOK_HEADER)
    # Its own hook it replaces without --force.
    assert ci.install_hook(store).read_text(encoding="utf-8").startswith(ci.HOOK_HEADER)


def test_action_runs_no_module_from_the_checkout(setup, tmp_path):
    """The checkout is the pull request's: a `pip` or `tendmemory` package
    planted in it never runs in place of the real one, in the install step
    or the report step."""
    if bash() is None:
        pytest.skip("no bash")
    src, store, base = setup
    ws = tmp_path / "ws"
    ws.mkdir()
    marker = tmp_path / "planted-ran"
    hostile = "open(%r, 'a').write('ran' + chr(10))" % str(marker) + NL
    for pkg, mod in (("pip", "__main__.py"), ("tendmemory", "cli.py")):
        (ws / pkg).mkdir()
        (ws / pkg / "__init__.py").write_text(hostile, encoding="utf-8")
        (ws / pkg / mod).write_text(hostile + "def main(argv=None):" + NL + "    return 0" + NL, encoding="utf-8")
    code, outputs, summary = run_action({"store": os.path.relpath(store.root, ws), "install": "true",
                                         "base": base}, ws, {"PIP_NO_INDEX": "1"})
    assert not marker.exists()
    assert code == 0 and outputs["exit-code"] == "0" and "0 records with a changed span" in summary


# ----------------------------------------------- hook install (#44)


def _hooks(src):
    hooks = src / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    return hooks


def test_install_hook_refuses_a_link_even_with_force(setup, tmp_path):
    from tendmemory.store import StoreError

    src, store, _ = setup
    target = tmp_path / "victim.sh"
    target.write_text(ci.HOOK_HEADER + "keep" + NL, encoding="utf-8", newline=NL)
    link = _hooks(src) / "pre-push"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("cannot make a file link here")
    for force in (False, True):
        with pytest.raises(StoreError, match="link"):
            ci.install_hook(store, force=force)
        assert target.read_text(encoding="utf-8") == ci.HOOK_HEADER + "keep" + NL and link.is_symlink()


def test_install_hook_replaces_the_hook_rather_than_writing_in_place(setup, tmp_path):
    """A file sharing the hook's inode (a hard link) keeps its content: the
    new hook is a fresh file renamed into place."""
    src, store, _ = setup
    hook = _hooks(src) / "pre-push"
    hook.write_text(ci.HOOK_HEADER + "old" + NL, encoding="utf-8", newline=NL)
    other = tmp_path / "other.sh"
    os.link(hook, other)
    path = ci.install_hook(store)
    assert path.read_text(encoding="utf-8") == ci.hook_text(store.root)
    assert other.read_text(encoding="utf-8") == ci.HOOK_HEADER + "old" + NL
    assert sorted(p.name for p in hook.parent.iterdir() if p.name.startswith(".pre-push")) == []
