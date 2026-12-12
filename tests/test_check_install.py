"""Launcher check preconditions and isolation, without downloading dependencies."""
import importlib.util
import os
from pathlib import Path
import sys

import pytest

spec = importlib.util.spec_from_file_location("check_install", Path(__file__).parents[1] / "ci/check_install.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def test_tools_use_private_homes_and_local_wheels(tmp_path, monkeypatch):
    root = tmp_path / "private"
    wheels = tmp_path / "wheel house"
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GITHUB_TOKEN", "PIP_INDEX_URL",
                "PIPX_HOME", "UV_INDEX_URL", "TENDMEM_STORE", "PYTHONPATH"):
        monkeypatch.setenv(key, "unrelated")
    env = check.tools_env(root, wheels)
    assert "unrelated" not in env.values()
    assert env["HOME"] == env["TMPDIR"] == str(root)
    for key in ("PIPX_HOME", "PIPX_BIN_DIR", "PIPX_MAN_DIR", "TENDMEM_KEY_DIR"):
        assert Path(env[key]).parent == root
    assert env["PIP_CONFIG_FILE"] == os.devnull
    assert env["PIP_FIND_LINKS"] == wheels.as_uri()
    assert env["PIP_NO_INDEX"] == env["UV_OFFLINE"] == env["TENDMEM_REMOTE_OFFLINE"] == "1"
    assert env["UV_PYTHON_DOWNLOADS"] == "never"


@pytest.mark.parametrize("names, error", [
    ([], "one tendmemory wheel"),
    (["tendmemory-1.whl"], "pip wheel"),
    (["tendmemory-1.whl", "tendmemory-2.whl", "pip-1.whl"], "one tendmemory wheel"),
])
def test_incomplete_or_ambiguous_wheelhouse_fails_before_launch(tmp_path, monkeypatch, capsys, names, error):
    for name in names:
        (tmp_path / name).touch()
    monkeypatch.setattr(check, "check", lambda *a: pytest.fail("unexpected invocation"))
    assert check.main([str(tmp_path)]) == 1
    assert error in capsys.readouterr().err


@pytest.mark.parametrize("tool", ["pipx", "uvx"])
def test_missing_launcher_is_reported(monkeypatch, tmp_path, tool):
    monkeypatch.setattr(check.shutil, "which", lambda name: None)
    with pytest.raises(check.installed.SmokeError, match=tool):
        check.check(tool, tmp_path / "tendmemory-1.whl", "1")


def test_failure_discards_private_installer_state(monkeypatch, tmp_path):
    monkeypatch.setattr(check.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(check.shutil, "which", lambda name: sys.executable)

    def fail(command, **kwargs):
        root = kwargs["cwd"]
        assert root.parent == tmp_path and kwargs["env"]["HOME"] == str(root)
        (root / "partial").touch()
        raise check.subprocess.TimeoutExpired(command, 1)

    monkeypatch.setattr(check.subprocess, "run", fail)
    with pytest.raises(check.subprocess.TimeoutExpired):
        check.check("pipx", tmp_path / "tendmemory-1.whl", "1")
    assert not list(tmp_path.iterdir())
