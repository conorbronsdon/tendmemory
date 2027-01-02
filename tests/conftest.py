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
    monkeypatch.delenv("TENDMEM_CAPTURE", raising=False)
    monkeypatch.delenv("TENDMEM_SESSION", raising=False)
    for name in ("TENDMEM_TRANSCRIPT", "TENDMEM_TRANSCRIPT_FORMAT", "CLAUDE_ENV_FILE", "CLAUDE_PROJECT_DIR", "CODEX_HOME",
                 "CODEX_THREAD_ID"):
        monkeypatch.delenv(name, raising=False)
    # Sidecar keys go to a temporary key directory, never the machine's own
    # keyring: the tests run as CI does, with no keyring (ROADMAP 0.2).
    monkeypatch.setenv("TENDMEM_KEYS", "dir")
    monkeypatch.setenv("TENDMEM_KEY_DIR", str(tmp_path_factory.mktemp("keys")))
    # Erase looks for a key in every reachable key store; the machine's real
    # keyring is never one of them in a test.
    from tendmemory import sidecar

    monkeypatch.setattr(sidecar, "_import_keyring", lambda: None)
    default_dir = tmp_path_factory.mktemp("default-keys")
    monkeypatch.setattr(sidecar, "default_key_dir", lambda: default_dir)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """CI never calls GitHub or GitLab (remote-readers). The live readers
    are switched off for every process a test starts, and an in-process
    live request fails the test."""
    from tendmemory.remote import github

    monkeypatch.setenv("TENDMEM_REMOTE_OFFLINE", "1")
    for name in ("TENDMEM_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN", "TENDMEM_GITLAB_TOKEN", "GITLAB_TOKEN"):
        monkeypatch.delenv(name, raising=False)

    def refuse(*handlers):
        raise AssertionError("a test tried to open a live connection to a remote host")

    monkeypatch.setattr(github.urllib.request, "build_opener", refuse)


@pytest.fixture
def clock():
    state = {"now": NOW}

    def now():
        return state["now"]

    now.state = state
    return now


@pytest.fixture(autouse=True)
def default_clock_is_the_test_clock(monkeypatch, clock):
    """A Store opened without a clock (the in-process CLI, the SDK, the
    eval loaders) reads this test's clock, not the wall clock.

    Stores built at NOW get review dates relative to NOW; read at the wall
    clock, those dates arrive and the tests start failing on a calendar day
    rather than on a code change. A test that moves `clock` moves both.
    Subprocesses still run at the wall clock."""
    import tendmemory.store as store_mod

    monkeypatch.setattr(store_mod, "utcnow", clock)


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


# ----------------------------------------------------------- slice B helpers


def git(repo, *args):
    import subprocess

    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout


def make_repo(path, files):
    """A source repository with one commit holding files {relpath: str or bytes}."""
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "config", "core.autocrlf", "false")
    write_files(path, files)
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "base")
    return path


def write_files(repo, files):
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8", newline="\n")


def commit_files(repo, files, message="change"):
    write_files(repo, files)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


REGISTER = (
    "# Vendor approvals register\n\n"
    "| Vendor | Status | Date |\n|---|---|---|\n"
    "| Acme Hosting | Pending | 2026-10-05 |\n"
    "| Nimbrel Analytics | Approved | 2026-08-14 |\n\n"
    "Last reviewed on 2026-10-05.\n"
)

ACME_ROW = {"kind": "table_row", "key_column": "Vendor", "key": "Acme Hosting"}


@pytest.fixture
def src(tmp_path):
    return make_repo(tmp_path / "src", {"ops/approvals.md": REGISTER})


def store_on(tmp_path, clock, repo, profile="standard", **kw):
    store, _ = Store.init(tmp_path / ("store-" + profile), profile=profile, clock=clock,
                          runtime="test-runtime", source_root=str(repo), **kw)
    return store


@pytest.fixture
def sstore(tmp_path, clock, src):
    """A standard store whose source_root is the src repository."""
    return store_on(tmp_path, clock, src)


def selected_input(**over):
    """A capture whose one source is the Acme row of the register."""
    data = dict(
        claim="The Acme Hosting migration is pending approval as of 2026-10-05.",
        subject="vendor/acme-hosting/approval-status",
        sources=[SourceInput(ref="ops/approvals.md", select=dict(ACME_ROW))],
        invalidated_if=[{"kind": "event", "detail": "The register shows a decision."}],
    )
    data.update(over)
    return CaptureInput(**data)


def hand_write(store, directory, record, body="", commit=False):
    from tendmemory.recordfile import render_record_file

    path = store.root / directory / (record["id"] + ".md")
    path.write_text(render_record_file(record, body), encoding="utf-8", newline="\n")
    if commit:
        store._commit([path], "test: hand-written %s" % record["id"])
    return path


# The eval-only pinned paths read fixtures only from this package's own
# source checkout (store._require_fixture_checkout). Tests that pin synthetic
# records in a scratch repository name it here; a test that names none runs
# against the real checkout.
_CHECKOUT = {}


@pytest.fixture(autouse=True)
def scratch_fixture_checkout(monkeypatch):
    from tendmemory import store as kstore

    real = kstore._source_tree
    _CHECKOUT.clear()
    monkeypatch.setattr(kstore, "_source_tree", lambda: Path(_CHECKOUT["repo"]) if "repo" in _CHECKOUT else real())
    yield
    _CHECKOUT.clear()


def use_checkout(repo):
    """Treat `repo` as the source checkout for the pinned paths in this test."""
    _CHECKOUT["repo"] = str(repo)
    return repo
