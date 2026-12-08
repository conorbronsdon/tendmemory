import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tendmemory.store import CaptureInput, SourceInput, Store

REPO = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def isolated_git(tmp_path_factory, monkeypatch):
    """Keep store commits away from the user's git config and give them an identity.

    CI runners have no git identity, and a developer's global config can carry
    hooks, templates or signing settings that do not belong in a test store.
    """
    home = tmp_path_factory.mktemp("gitcfg")
    empty = home / "gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for k, v in {
        "GIT_AUTHOR_NAME": "Test Author", "GIT_AUTHOR_EMAIL": "author@example.invalid",
        "GIT_COMMITTER_NAME": "Test Author", "GIT_COMMITTER_EMAIL": "author@example.invalid",
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("TENDMEM_STORE", raising=False)
    monkeypatch.delenv("TENDMEM_RUNTIME", raising=False)


@pytest.fixture
def clock():
    state = {"now": NOW}

    def now():
        return state["now"]

    now.state = state
    return now


def make_store(tmp_path, clock, profile="standard", **kw):
    store, _ = Store.init(tmp_path / ("store-" + profile), profile=profile, clock=clock,
                          runtime="test-runtime", **kw)
    return store


@pytest.fixture
def standard(tmp_path, clock):
    return make_store(tmp_path, clock, "standard")


@pytest.fixture
def minimal(tmp_path, clock):
    return make_store(tmp_path, clock, "minimal")


def basic_input(**over):
    """A capture that passes the standard profile."""
    data = dict(
        claim="Run the quick test suite with make test-fast.",
        subject="project/infra/tests/fast-command",
        sources=[SourceInput(ref="session:2026-12-07-a/turn-4")],
        invalidated_if=[{"kind": "event", "detail": "The make target is renamed."}],
    )
    data.update(over)
    return CaptureInput(**data)


def git_log(store):
    import subprocess

    return subprocess.run(["git", "log", "--format=%B"], cwd=store.root, capture_output=True,
                          text=True, encoding="utf-8", check=True).stdout
