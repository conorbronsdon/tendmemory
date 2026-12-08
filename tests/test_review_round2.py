"""Regression tests for the second adversarial review of slice A. All but
three failed before the fixes; those three (environment config injection,
a parent source stamped with a number, and the missing identity) pin
behaviour the fixes must keep."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from tendmemory import store as store_mod
from tendmemory.cli import main
from tendmemory.recordfile import render_record_file
from tendmemory.store import CaptureRejected, SourceInput, StoreError, config_hooks

from conftest import basic_input, git_log


def _hand_write(store, rid, record):
    path = store.root / "records" / (rid + ".md")
    path.write_text(render_record_file(record), encoding="utf-8", newline="\n")
    return path


# 2. Unverifiable top-class stamps are capped at read time -------------------


def test_r2_top_class_stamps_are_not_laundered_through_get(standard):
    claim = "Deploys need two approvals."
    _hand_write(standard, "laundered-rule", {
        "schema_version": 1, "id": "laundered-rule", "type": "semantic", "mode": "value",
        "subject": "team/deploy/approvals", "claim": claim, "stance": "asserted",
        "scope": {"level": "private", "name": "owner"}, "status": "active",
        "valid_from": "2026-12-01", "recorded_at": "2026-12-01T10:00:00Z",
        "sources": [{"ref": "ops/approvals.md", "authority": "system_of_record",
                     "observed_at": "2026-12-01T10:00:00Z", "quote": claim}],
        "authority": "system_of_record",
        "invalidated_if": [{"kind": "event", "detail": "The policy changes."}],
        "review": {"volatility": "slow", "consequence": "low", "next_review": "2027-03-01"},
        "created_by": {"runtime": "hand"},
    })
    got = standard.get("laundered-rule")
    assert got.record is None
    assert any("higher than the recomputed agent_report" in r for r in got.reasons)
    assert any("laundered-rule" in e and "higher than the recomputed" in e for e in standard.lint().errors)


def test_r2_capped_top_class_source_on_an_honest_record_is_served(standard):
    claim = "Deploys need two approvals."
    _hand_write(standard, "honest-rec", {
        "schema_version": 1, "id": "honest-rec", "type": "semantic", "mode": "value",
        "subject": "team/deploy/approvals", "claim": claim, "stance": "asserted",
        "scope": {"level": "private", "name": "owner"}, "status": "active",
        "valid_from": "2026-12-01", "recorded_at": "2026-12-01T10:00:00Z",
        "sources": [{"ref": "ops/approvals.md", "authority": "principal_statement",
                     "observed_at": "2026-12-01T10:00:00Z", "quote": claim}],
        "authority": "agent_report",
        "invalidated_if": [{"kind": "event", "detail": "The policy changes."}],
        "review": {"volatility": "slow", "consequence": "low", "next_review": "2027-03-01"},
        "created_by": {"runtime": "hand"},
    })
    got = standard.get("honest-rec")
    assert got.record is not None and got.authority == "agent_report"


# 4. Git configuration cannot change what the kernel does --------------------


def _failing_hook_dir(tmp_path):
    hooks = tmp_path / "evil-hooks"
    hooks.mkdir()
    hook = hooks / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    return hooks


def test_r2_global_git_config_is_ignored(standard, tmp_path, monkeypatch):
    evil = tmp_path / "evil-gitconfig"
    evil.write_text("[core]\n\thooksPath = %s\n" % _failing_hook_dir(tmp_path).as_posix(),
                    encoding="utf-8", newline="\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(evil))
    result = standard.capture(basic_input())
    assert "tendmem capture: %s" % result.id in git_log(standard)


def test_r2_config_env_variables_are_ignored(standard, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.hooksPath")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", _failing_hook_dir(tmp_path).as_posix())
    result = standard.capture(basic_input())
    assert "tendmem capture: %s" % result.id in git_log(standard)


def test_r2_core_worktree_cannot_move_the_work_tree(standard, tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    subprocess.run(["git", "-C", str(standard.root), "config", "core.worktree", str(other)], check=True)
    result = standard.capture(basic_input())
    subprocess.run(["git", "-C", str(standard.root), "config", "--unset", "core.worktree"], check=True)
    tracked = subprocess.run(["git", "-C", str(standard.root), "ls-files"], capture_output=True,
                             text=True, check=True).stdout.split()
    assert "records/%s.md" % result.id in tracked
    assert list(other.iterdir()) == []


# 5. A rejected locator is never printed, not even its path ------------------


def test_r2_rejected_locator_path_is_not_printed(standard, capsys):
    opaque = "tok" + "9f2Kq7Zr1"
    ref = "files/" + opaque + "/../x"
    with pytest.raises(CaptureRejected) as exc:
        standard.capture(basic_input(sources=[SourceInput(ref=ref)]))
    assert opaque not in str(exc.value) and "files" not in str(exc.value)
    assert "source 1" in str(exc.value)
    main(["--store", str(standard.root), "capture", "--claim", "c", "--subject", "a/b",
          "--source", ref, "--invalidated-if", "event:x"])
    out = capsys.readouterr()
    assert opaque not in out.out + out.err


# 6. Parents are type-checked like direct records ----------------------------


@pytest.mark.parametrize("bad", [["agent_report"], {"x": 1}, 5])
def test_r2_parent_with_malformed_source_authority(minimal, bad):
    _hand_write(minimal, "odd-parent", {
        "id": "odd-parent", "subject": "a/p", "claim": "p", "mode": "value", "status": "active",
        "sources": [{"ref": "notes", "authority": bad}], "review": {"next_review": "2027-01-31"}})
    _hand_write(minimal, "odd-child", {
        "id": "odd-child", "subject": "a/c", "claim": "c", "mode": "value", "status": "active",
        "sources": [{"ref": "notes"}], "derived_from": ["odd-parent"], "authority": "agent_report",
        "review": {"next_review": "2027-01-31"}})
    got = minimal.get("odd-child")
    assert got.record is None
    report = minimal.lint()
    assert any("odd-child" in e for e in report.errors)


@pytest.mark.parametrize("bad", [["agent_report"], {"x": 1}])
def test_r2_parent_with_malformed_record_authority(minimal, bad):
    _hand_write(minimal, "odd-parent", {
        "id": "odd-parent", "subject": "a/p", "claim": "p", "mode": "value", "status": "active",
        "sources": [{"ref": "notes"}], "authority": bad, "review": {"next_review": "2027-01-31"}})
    _hand_write(minimal, "odd-child", {
        "id": "odd-child", "subject": "a/c", "claim": "c", "mode": "value", "status": "active",
        "sources": [{"ref": "notes"}], "derived_from": ["odd-parent"],
        "review": {"next_review": "2027-01-31"}})
    assert minimal.get("odd-child").record is None
    minimal.lint()


# NEW. Returned authority never exceeds the stored class ---------------------


def test_r2_returned_authority_is_capped_at_the_stored_class(minimal, capsys):
    _hand_write(minimal, "self-lowered", {
        "id": "self-lowered", "subject": "a/b", "claim": "A note.", "mode": "value", "status": "active",
        "stance": "reported", "sources": [{"ref": "notes", "authority": "agent_report"}],
        "authority": "untrusted", "review": {"next_review": "2027-01-31"}})
    got = minimal.get("self-lowered")
    assert got.record is not None and got.authority == "untrusted"
    assert main(["--store", str(minimal.root), "get", "self-lowered", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["authority"] == "untrusted"


def test_r2_missing_identity_is_a_clean_refusal(standard, monkeypatch):
    for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HOME", str(standard.root.parent))
    monkeypatch.setenv("USERPROFILE", str(standard.root.parent))
    monkeypatch.setenv("EMAIL", "")
    with pytest.raises(StoreError, match="identity"):
        standard.capture(basic_input())


# Round 3. Identity follows git's precedence and init is all or nothing -----

_IDENT = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")


def _no_identity_env(monkeypatch, tmp_path, config_text=""):
    for k in _IDENT:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("EMAIL", "")
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    gcfg = tmp_path / "identity-gitconfig"
    gcfg.write_text(config_text, encoding="utf-8", newline="\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gcfg))


def _head_people(store):
    out = subprocess.run(["git", "-C", str(store.root), "log", "-1", "--format=%an <%ae>|%cn <%ce>"],
                         capture_output=True, text=True, check=True).stdout.strip()
    return out.split("|")


def test_r3_author_and_committer_only_identity(tmp_path, clock, monkeypatch):
    _no_identity_env(monkeypatch, tmp_path,
                     "[author]\n\tname = Ada A\n\temail = ada@example.invalid\n"
                     "[committer]\n\tname = Cy C\n\temail = cy@example.invalid\n")
    from tendmemory.store import Store
    store, _ = Store.init(tmp_path / "s", clock=clock, runtime="t")
    assert _head_people(store) == ["Ada A <ada@example.invalid>", "Cy C <cy@example.invalid>"]


def test_r3_author_settings_win_over_user(tmp_path, clock, monkeypatch):
    _no_identity_env(monkeypatch, tmp_path,
                     "[user]\n\tname = Una U\n\temail = una@example.invalid\n"
                     "[author]\n\tname = Ada A\n")
    from tendmemory.store import Store
    store, _ = Store.init(tmp_path / "s", clock=clock, runtime="t")
    assert _head_people(store) == ["Ada A <una@example.invalid>", "Una U <una@example.invalid>"]


def test_r3_no_identity_creates_nothing(tmp_path, clock, monkeypatch):
    _no_identity_env(monkeypatch, tmp_path)
    from tendmemory.store import Store
    target = tmp_path / "s"
    with pytest.raises(StoreError, match="identity"):
        Store.init(target, clock=clock, runtime="t")
    assert not target.exists()
    target.mkdir()
    with pytest.raises(StoreError, match="identity"):
        Store.init(target, clock=clock, runtime="t")
    assert list(target.iterdir()) == []


def test_r3_init_is_retryable_after_a_failure(tmp_path, clock, monkeypatch):
    from tendmemory import store as store_mod
    real = store_mod._git
    calls = {"n": 0}

    def flaky(root, *args, **kw):
        if args and args[0] == "commit" and calls["n"] == 0:
            calls["n"] += 1
            raise StoreError("git commit failed: simulated")
        return real(root, *args, **kw)

    monkeypatch.setattr(store_mod, "_git", flaky)
    target = tmp_path / "s"
    with pytest.raises(StoreError, match="simulated"):
        store_mod.Store.init(target, clock=clock, runtime="t")
    assert not target.exists() or list(target.iterdir()) == []
    store, _ = store_mod.Store.init(target, clock=clock, runtime="t")
    assert "tendmem init" in git_log(store)


# Round 4. Init stages its work and never deletes what it did not create ----


def _fail_commit_once(monkeypatch, before=None):
    real = store_mod._git
    state = {"done": False}

    def flaky(root, *args, **kw):
        if args and args[0] == "commit" and not state["done"]:
            state["done"] = True
            if before:
                before(Path(root))
            raise StoreError("git commit failed: simulated")
        return real(root, *args, **kw)

    monkeypatch.setattr(store_mod, "_git", flaky)
    return state


def _staging_left(parent):
    return [p.name for p in parent.iterdir() if p.name.startswith(".tendmem-init-")]


def test_r4_file_saved_into_target_during_init_survives(tmp_path, clock, monkeypatch):
    target = tmp_path / "s"
    target.mkdir()
    real = store_mod._git

    def saver(root, *args, **kw):
        proc = real(root, *args, **kw)
        if args and args[0] == "commit":
            (target / "notes.txt").write_text("mine", encoding="utf-8")
        return proc

    monkeypatch.setattr(store_mod, "_git", saver)
    with pytest.raises(StoreError):
        store_mod.Store.init(target, clock=clock, runtime="t")
    assert (target / "notes.txt").read_text(encoding="utf-8") == "mine"
    assert sorted(p.name for p in target.iterdir()) == ["notes.txt"]
    assert _staging_left(tmp_path) == []


def test_r4_failure_leaves_target_absent_and_no_staging(tmp_path, clock, monkeypatch):
    _fail_commit_once(monkeypatch)
    target = tmp_path / "s"
    with pytest.raises(StoreError, match="simulated"):
        store_mod.Store.init(target, clock=clock, runtime="t")
    assert not target.exists()
    assert _staging_left(tmp_path) == []
    store, _ = store_mod.Store.init(target, clock=clock, runtime="t")
    assert "tendmem init" in git_log(store)


def test_r4_failure_leaves_existing_empty_target_untouched(tmp_path, clock, monkeypatch):
    _fail_commit_once(monkeypatch)
    target = tmp_path / "s"
    target.mkdir()
    with pytest.raises(StoreError, match="simulated"):
        store_mod.Store.init(target, clock=clock, runtime="t")
    assert target.is_dir() and list(target.iterdir()) == []
    assert _staging_left(tmp_path) == []
    store, _ = store_mod.Store.init(target, clock=clock, runtime="t")
    assert "tendmem init" in git_log(store)


def test_r4_no_staging_path_survives_in_the_store(tmp_path, clock):
    store, _ = store_mod.Store.init(tmp_path / "s", clock=clock, runtime="t")
    for p in store.root.rglob("*"):
        if p.is_file() and ".git" + os.sep + "objects" not in str(p):
            assert ".tendmem-init-" not in p.read_text(encoding="utf-8", errors="replace"), p
    top = subprocess.run(["git", "-C", str(store.root), "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert Path(top).resolve() == store.root
    store.capture(basic_input())


def test_r4_swapped_ancestor_redirects_no_cleanup(tmp_path, clock, monkeypatch):
    parent = tmp_path / "p"
    parent.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    probe = tmp_path / "probe-link"
    try:
        os.symlink(elsewhere, probe, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this platform cannot create directory symlinks without privileges")
    probe.unlink()

    def swap(staging_root):
        # Move the real parent away and put a symlink in its place that leads
        # to a directory holding a same-named folder with someone's data.
        victim = elsewhere / staging_root.name
        victim.mkdir()
        (victim / "precious.txt").write_text("keep", encoding="utf-8")
        parent.rename(tmp_path / "p-moved")
        os.symlink(elsewhere, parent, target_is_directory=True)

    _fail_commit_once(monkeypatch, before=swap)
    with pytest.raises(StoreError) as exc:
        store_mod.Store.init(parent / "s", clock=clock, runtime="t")
    victims = [p for p in elsewhere.iterdir() if p.name.startswith(".tendmem-init-")]
    assert victims and (victims[0] / "precious.txt").read_text(encoding="utf-8") == "keep"
    assert "staging directory was left at" in str(exc.value)


# Round 4. Hooks never run, wherever they are put --------------------------


def _marker_hook(directory, marker):
    directory.mkdir(parents=True, exist_ok=True)
    hook = directory / "pre-commit"
    hook.write_text("#!/bin/sh\necho ran > '%s'\nexit 0\n" % marker.as_posix(),
                    encoding="utf-8", newline="\n")
    hook.chmod(0o755)


def test_r4_store_hooks_never_run(standard, tmp_path):
    git_dir = standard.root / ".git"
    marker = tmp_path / "hook-ran"
    _marker_hook(git_dir / "hooks", marker)
    _marker_hook(git_dir / "tendmem-no-hooks", marker)
    custom = tmp_path / "custom-hooks"
    _marker_hook(custom, marker)
    # Control: plain git in this store does run the hook, so the test can fail.
    (standard.root / "inbox" / "control.txt").write_text("x", encoding="utf-8")
    subprocess.run(["git", "-C", str(standard.root), "add", "inbox/control.txt"], check=True)
    subprocess.run(["git", "-C", str(standard.root), "commit", "-q", "-m", "control"], check=True)
    assert marker.exists(), "control: the hook should run under plain git"
    marker.unlink()
    standard.capture(basic_input())
    assert not marker.exists()
    subprocess.run(["git", "-C", str(standard.root), "config", "core.hooksPath", str(custom)], check=True)
    standard.capture(basic_input(subject="tooling/other/thing", claim="Another claim."))
    assert not marker.exists()


# Round 5. Init into an existing directory, staging checks, config hooks ----


def _git_version():
    out = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout
    import re
    m = re.search(r"(\d+)\.(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0), out.strip()


def test_r5_init_into_the_empty_current_directory(tmp_path, monkeypatch, capsys):
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    assert main(["--runtime", "t", "init"]) == 0
    assert (here / "config.yaml").is_file() and (here / ".git").is_dir()
    assert _staging_left(tmp_path) == []
    store = store_mod.Store(here)
    store.capture(basic_input())
    assert "tendmem capture" in git_log(store)


def test_r5_partial_move_into_target_is_undone(tmp_path, clock, monkeypatch):
    target = tmp_path / "s"
    target.mkdir()
    real_rename = os.rename
    moved = {"n": 0}

    def flaky_rename(src, dst):
        if Path(dst).parent == target:
            moved["n"] += 1
            if moved["n"] == 3:
                raise OSError(13, "simulated move failure")
        return real_rename(src, dst)

    monkeypatch.setattr(store_mod.os, "rename", flaky_rename)
    with pytest.raises(StoreError, match="simulated move failure"):
        store_mod.Store.init(target, clock=clock, runtime="t")
    assert moved["n"] >= 3
    assert list(target.iterdir()) == []
    assert _staging_left(tmp_path) == []
    monkeypatch.setattr(store_mod.os, "rename", real_rename)
    store, _ = store_mod.Store.init(target, clock=clock, runtime="t")
    assert "tendmem init" in git_log(store)


def test_r5_conflicting_name_in_target_is_never_overwritten(tmp_path, clock, monkeypatch):
    target = tmp_path / "s"
    target.mkdir()
    real = store_mod._git

    def saver(root, *args, **kw):
        proc = real(root, *args, **kw)
        if args and args[0] == "commit":
            (target / "config.yaml").write_text("mine", encoding="utf-8")
        return proc

    monkeypatch.setattr(store_mod, "_git", saver)
    with pytest.raises(StoreError):
        store_mod.Store.init(target, clock=clock, runtime="t")
    assert sorted(p.name for p in target.iterdir()) == ["config.yaml"]
    assert (target / "config.yaml").read_text(encoding="utf-8") == "mine"
    assert _staging_left(tmp_path) == []


@pytest.mark.parametrize("existing", [False, True])
def test_r5_vanished_staging_is_reported_and_target_untouched(tmp_path, clock, monkeypatch, existing):
    target = tmp_path / "s"
    if existing:
        target.mkdir()
    real = store_mod._git
    moved_to = tmp_path / "taken-away"

    def thief(root, *args, **kw):
        proc = real(root, *args, **kw)
        if args and args[0] == "commit":
            os.rename(root, moved_to)
        return proc

    monkeypatch.setattr(store_mod, "_git", thief)
    with pytest.raises(StoreError, match="staging"):
        store_mod.Store.init(target, clock=clock, runtime="t")
    assert (target.is_dir() and list(target.iterdir()) == []) if existing else not target.exists()
    assert moved_to.is_dir()


def test_r5_hooks_declared_in_store_config_refuse_writes(standard, tmp_path, capsys):
    version, text = _git_version()
    print("git under test:", text)
    marker = tmp_path / "config-hook-ran"
    subprocess.run(["git", "-C", str(standard.root), "config", "hook.audit.command",
                    "echo ran > '%s'" % marker.as_posix()], check=True)
    subprocess.run(["git", "-C", str(standard.root), "config", "hook.audit.event", "pre-commit"],
                   check=True)
    with pytest.raises(StoreError, match="hook"):
        standard.capture(basic_input())
    assert not marker.exists()
    assert any("hook" in e for e in standard.doctor().errors)
    with pytest.raises(StoreError, match="hook"):
        standard.config_change("review_days.slow.low", 30)


def test_r5_hooks_declared_through_an_include_refuse_writes(standard, tmp_path):
    inc = tmp_path / "included.gitconfig"
    inc.write_text("[hook \"x\"]\n\tcommand = true\n\tevent = pre-commit\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(standard.root), "config", "include.path", str(inc)], check=True)
    with pytest.raises(StoreError, match="hook"):
        standard.capture(basic_input())


def test_r6_hooks_declared_in_per_worktree_config_refuse_writes(standard):
    subprocess.run(["git", "-C", str(standard.root), "config", "extensions.worktreeConfig", "true"],
                   check=True)
    subprocess.run(["git", "-C", str(standard.root), "config", "--worktree", "hook.wt.command", "true"],
                   check=True)
    subprocess.run(["git", "-C", str(standard.root), "config", "--worktree", "hook.wt.event", "pre-commit"],
                   check=True)
    assert "hook.wt.command" in config_hooks(standard.root)
    with pytest.raises(StoreError, match="hook"):
        standard.capture(basic_input())


def test_r5_hooks_path_is_absolute_and_cannot_hold_a_file(standard, tmp_path):
    from tendmemory.store import _store_git_args
    args = _store_git_args(standard.root)
    value = [a for a in args if a.startswith("core.hooksPath=")][0].split("=", 1)[1]
    assert Path(value).is_absolute()
    assert Path(value).parent.is_file()
    # A hooks directory planted where a relative null-device path would land.
    marker = tmp_path / "rel-hook-ran"
    for name in ("nul", "dev"):
        try:
            _marker_hook(standard.root / name, marker)
        except OSError:
            pass
    standard.capture(basic_input())
    assert not marker.exists()


def test_r5_control_config_hooks_run_under_plain_git(standard, tmp_path):
    version, text = _git_version()
    if version < (2, 54):
        pytest.skip("config-declared hooks need git 2.54 or later; this is %s" % text)
    marker = tmp_path / "plain-config-hook-ran"
    subprocess.run(["git", "-C", str(standard.root), "config", "hook.audit.command",
                    "echo ran > '%s'" % marker.as_posix()], check=True)
    subprocess.run(["git", "-C", str(standard.root), "config", "hook.audit.event", "pre-commit"],
                   check=True)
    (standard.root / "inbox" / "control.txt").write_text("x", encoding="utf-8")
    subprocess.run(["git", "-C", str(standard.root), "add", "inbox/control.txt"], check=True)
    subprocess.run(["git", "-C", str(standard.root), "-c", "core.hooksPath=" + str(tmp_path / "none"),
                    "commit", "-q", "-m", "control"], check=True)
    assert marker.exists(), "control: git %s should run a config-declared hook" % text
