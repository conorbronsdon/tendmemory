"""Offline packaging checks. The full wheel invocation is in docs/INSTALL.md."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from tendmemory import __version__


spec = importlib.util.spec_from_file_location("installed", Path(__file__).parents[1] / "ci" / "installed.py")
installed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installed)


def test_first_run_leaves_no_store_or_hook_exports(tmp_path, monkeypatch):
    monkeypatch.setattr(installed.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("TENDMEM_STORE", str(tmp_path / "real-store"))
    monkeypatch.setenv("CLAUDE_ENV_FILE", str(tmp_path / "real-hook"))
    monkeypatch.setenv("TENDMEM_CAPTURE", "off")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "unrelated"))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    (tmp_path / "tendmemory.py").write_text("raise RuntimeError('checkout leak')", encoding="utf-8")
    # Editable installs used by pytest exercise the same workflow. In the
    # post-build check, main() requires a non-editable install and CLI.
    installed.exercise([sys.executable, "-m", "tendmemory.cli"], __version__)
    assert list(tmp_path.iterdir()) == [tmp_path / "tendmemory.py"]


def test_no_inherited_runtime_or_git_configuration(tmp_path, monkeypatch):
    unrelated = ["PYTHONPATH", "TENDMEM_TRANSCRIPT", "TENDMEM_STORE", "GIT_DIR", "GIT_CONFIG_COUNT",
                 "TENDMEM_SESSION", "GITHUB_TOKEN", "CODEX_THREAD_ID"]
    for key in unrelated:
        monkeypatch.setenv(key, "unrelated")
    env = installed.environment(tmp_path)
    assert not set(env).intersection(unrelated)
    assert env["TENDMEM_REMOTE_OFFLINE"] == "1"
    assert env["TENDMEM_KEYS"] == "dir"
    assert Path(env["TENDMEM_KEY_DIR"]).parent == tmp_path
    assert Path(env["CLAUDE_ENV_FILE"]).parent == tmp_path
    assert env["HOME"] == env["TMPDIR"] == str(tmp_path)


def test_mismatch_cleans_up_and_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(installed.tempfile, "tempdir", str(tmp_path))
    with pytest.raises(installed.SmokeError, match="versions differ"):
        installed.exercise([sys.executable, "-c", "print('tendmem 1')"], "2")
    assert not list(tmp_path.iterdir())


def test_checkout_files_cannot_mask_missing_wheel_data(tmp_path, monkeypatch):
    pkg = tmp_path / "tendmemory"
    web = pkg / "web"
    web.mkdir(parents=True)
    (pkg / "__init__.py").touch()
    (web / "index.html").write_text('<link href="/style.css"><script src="/app.js"></script>', encoding="utf-8")
    (web / "style.css").write_text("body {}", encoding="utf-8")
    (web / "app.js").write_text("true", encoding="utf-8")
    dist = SimpleNamespace(files=[], locate_file=tmp_path.joinpath)
    origin = SimpleNamespace(origin=str(pkg / "__init__.py"))
    monkeypatch.setattr(installed.importlib.util, "find_spec", lambda name: origin)
    with pytest.raises(installed.SmokeError, match="without -e"):
        installed.package_files(dist, tmp_path)
    dist.files = [p.relative_to(tmp_path) for p in pkg.rglob("*") if p.is_file()]
    installed.package_files(dist, tmp_path)
    js = Path("tendmemory/web/app.js")
    dist.files.remove(js)
    with pytest.raises(installed.SmokeError, match="missing wheel asset"):
        installed.package_files(dist, tmp_path)
    dist.files.append(js)
    (tmp_path / js).write_text("", encoding="utf-8")
    with pytest.raises(installed.SmokeError, match="empty wheel asset"):
        installed.package_files(dist, tmp_path)
    origin.origin = str(tmp_path / "src" / "tendmemory" / "__init__.py")
    with pytest.raises(installed.SmokeError, match="outside this installation"):
        installed.package_files(dist, tmp_path)
