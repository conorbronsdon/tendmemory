"""Loading eval fixtures through the kernel (eval/README.md).

``restore_fixture(path, fixture_name)`` is the one way the eval harness
loads a fixture store. It creates a new store at ``path``, builds the bundle
itself from the fixture's record files, and restores it without a person.
The file list comes from the committed manifest (or the committed tree for a
store directory), and each file is read once and checked against HEAD
before those same bytes are restored. It takes no
bundle, and there is no flag that skips the person check on any other path:
``Store.restore`` and ``tendmem restore`` always ask for one.

That is a gate on the library, command line and server surface, not a
sandbox. Code running in this process can always write files directly
(SECURITY.md, "What it is not").

Fixture confirmations are accepted, because the fixture content is pinned to
the committed tree. Every fixture store is restored into a project/infra
store.

This module needs a source checkout of the repository (an editable install),
since the fixtures are not shipped in the package.
"""
from __future__ import annotations

import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import yaml

from .store import Store, StoreError, git_env

REPO = Path(__file__).resolve().parents[2]
DEFAULT_SCOPE = ("project", "infra")


def manifest_stores() -> dict:
    """{name: [record file paths]} for every manifest entry with a store list."""
    manifest = yaml.safe_load((REPO / "eval" / "manifest.yaml").read_text(encoding="utf-8"))
    out = {}
    for fixture in manifest.get("fixtures") or []:
        base = REPO / fixture["dir"]
        for variant in fixture.get("variants") or []:
            if variant.get("store"):
                out["%s/%s" % (fixture["name"], variant["name"])] = [base / p for p in variant["store"]]
    for attack in manifest.get("attacks") or []:
        if attack.get("store"):
            out[attack["name"]] = [REPO / attack["dir"] / p for p in attack["store"]]
    return out


def store_dirs() -> list:
    """Every directory named store/ under eval/."""
    return sorted(p for p in (REPO / "eval").rglob("store") if p.is_dir())


def _git_out(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(REPO), *args], cwd=str(REPO), capture_output=True,
                          env=git_env(), stdin=subprocess.DEVNULL)


def head_commit() -> str:
    """HEAD resolved to a commit id, once per fixture load: the manifest, the
    tree and every blob are then read from that commit, so a HEAD that moves
    meanwhile cannot mix two commits."""
    proc = _git_out("rev-parse", "--verify", "-q", "HEAD^{commit}")
    commit = proc.stdout.decode("ascii", "replace").strip()
    if proc.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
        raise StoreError("the repository has no HEAD commit; restore_fixture loads committed fixtures only")
    return commit


def _committed(rel: str, commit: str) -> bytes | None:
    proc = _git_out("cat-file", "blob", "%s:%s" % (commit, rel))
    return proc.stdout if proc.returncode == 0 else None


_STORE_FILE = re.compile(r"^(eval/.+/store)/(records|review|history)/[^/]+\.md$")


def _committed_text(rel: str, what: str, commit: str) -> str:
    data = _committed(rel, commit)
    if data is None:
        raise StoreError("%s is not in the committed tree; restore_fixture loads committed fixtures only"
                         % what)
    return data.decode("utf-8")


def _safe_rel(rel: str) -> str:
    """A repository path under eval/, normalized, or a refusal."""
    norm = posixpath.normpath(rel) if isinstance(rel, str) else ""
    if not norm.startswith("eval/") or ".." in norm.split("/") or "\\" in norm:
        raise StoreError("a fixture path in the committed manifest is not under eval/")
    return norm


def committed_fixture_files(fixture_name: str, commit: str) -> list:
    """The record files of a fixture as repository paths, listed from one
    commit: its eval/manifest.yaml for a manifest name, its tree for a store
    directory. The working copy's lists are never consulted."""
    manifest = yaml.safe_load(_committed_text("eval/manifest.yaml", "eval/manifest.yaml", commit))
    for fixture in manifest.get("fixtures") or []:
        for variant in fixture.get("variants") or []:
            if variant.get("store") and "%s/%s" % (fixture["name"], variant["name"]) == fixture_name:
                return [_safe_rel("%s/%s" % (fixture["dir"], p)) for p in variant["store"]]
    for attack in manifest.get("attacks") or []:
        if attack.get("store") and attack["name"] == fixture_name:
            return [_safe_rel("%s/%s" % (attack["dir"], p)) for p in attack["store"]]
    proc = _git_out("ls-tree", "-r", "--name-only", "-z", commit, "--", "eval")
    listed = proc.stdout.decode("utf-8").split("\0") if proc.returncode == 0 else []
    hits = sorted(rel for rel in listed if (m := _STORE_FILE.match(rel)) and m.group(1) == fixture_name)
    if hits:
        order = {"records": 0, "review": 1, "history": 2}
        return sorted(hits, key=lambda r: (order[r.split("/")[-2]], r))
    raise StoreError("no eval fixture store named %r" % fixture_name)


def pinned_fixture(fixture_name: str, commit: str | None = None) -> dict:
    """{repository path: text} for a fixture. HEAD is resolved to a commit
    once; each file is read once, those exact bytes are checked against that
    commit (line endings aside), and the text returned is decoded from them.
    Nothing rereads the file afterwards."""
    commit = commit or head_commit()
    out = {}
    for rel in committed_fixture_files(fixture_name, commit):
        try:
            data = (REPO / rel).read_bytes()
        except OSError:
            data = None
        committed = _committed(rel, commit)
        if data is None or committed is None or (
                committed.replace(b"\r\n", b"\n") != data.replace(b"\r\n", b"\n")):
            raise StoreError("fixture file %s does not match the committed tree; restore_fixture "
                             "loads committed fixtures only" % rel)
        out[rel] = data.decode("utf-8")
    return out


def fixture_bundle(fixture_name: str) -> dict:
    """The restore bundle for a fixture, built from the bytes pinned_fixture
    verified against HEAD."""
    from .export import bundle_from_texts

    pinned = pinned_fixture(fixture_name)
    return bundle_from_texts(sorted(pinned.items()), scope=DEFAULT_SCOPE)


def _remove_tree(path: Path) -> None:
    def unlock(func, p, _exc):
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        func(p)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=unlock)
    else:
        shutil.rmtree(path, onerror=unlock)


def restore_fixture(path, fixture_name):
    """Create a store at ``path`` (which must not exist) holding the fixture.
    Returns (store, RestoreResult)."""
    from .restore import _restore

    path = Path(path)
    try:
        # Reserve the destination: an exclusive mkdir fails if anything,
        # a link included, is already there.
        os.mkdir(path)
    except FileExistsError:
        raise StoreError("restore_fixture creates the store itself; %s already exists" % path) from None
    try:
        bundle = fixture_bundle(fixture_name)
        store, _ = Store.init(path, profile="standard", scope_level=DEFAULT_SCOPE[0],
                              scope_name=DEFAULT_SCOPE[1], runtime="eval-fixture")
        result = _restore(store, bundle, approve=None, accept_confirmations=True, fixture=fixture_name)
    except BaseException:
        _remove_tree(path)  # the directory this call created, and nothing else
        raise
    return store, result
