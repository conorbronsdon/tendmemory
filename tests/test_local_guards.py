"""Consistent store policy at indirect entry points (#50)."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import basic_input
from tendmemory import store


def test_user_turn_does_not_count_as_a_tool_read(standard):
    turns = [{"role": "user", "text": "Use the CLI.", "external": True, "ref": "https://example.org"}]
    assert standard.capture(basic_input(hot=True, transcript=turns)).id
    turns.append({"role": "tool", "channel": "web_fetch"})
    with pytest.raises(store.CaptureRejected, match="external"):
        standard.capture(basic_input(hot=True, transcript=turns))


def test_unavailable_tracking_status_is_not_untracked(standard, monkeypatch):
    def failed(*args, **kwargs):
        return SimpleNamespace(stdout="", returncode=1)
    monkeypatch.setattr(store, "_git", failed)
    assert store.derived_write_problem(standard.root, standard.root / ".derived" / "data")


def test_git_reads_are_local_only():
    assert store.git_env()["GIT_NO_LAZY_FETCH"] == "1"
    assert store.git_env()["GIT_ALLOW_PROTOCOL"] == ""


@pytest.mark.parametrize("bad", ["{oops: [hidden-text", "!!int hidden-text", "not a registry"])
def test_registry_error_reports_the_file_only(tmp_path, bad):
    checker = Path(__file__).resolve().parents[1] / "eval" / "tools" / "check_fixtures.py"
    spec = importlib.util.spec_from_file_location("fixture_check", checker)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    (tmp_path / "reg.yml").write_text(bad, encoding="utf-8")
    assert mod.load_registry(SimpleNamespace(path=lambda name: tmp_path / name), "reg.yml") == []
    assert mod.R.failures and "hidden-text" not in str(mod.R.failures)
