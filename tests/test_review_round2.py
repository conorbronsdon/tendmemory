"""Regression tests for the second adversarial review of slice A. All but
three failed before the fixes; those three (environment config injection,
a parent source stamped with a number, and the missing identity) pin
behaviour the fixes must keep."""
import json
import subprocess

import pytest

from tendmemory.cli import main
from tendmemory.recordfile import render_record_file
from tendmemory.store import CaptureRejected, SourceInput, StoreError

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
