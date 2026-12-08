"""Loading eval fixtures through the kernel (eval/README.md).

``restore_fixture(path, fixture_name)`` is the one way the eval harness
loads a fixture store. It creates a new store at ``path``, builds the bundle
itself from the fixture's record files, checks each file against the
repository's committed tree, and restores it without a person. It takes no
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


def fixture_paths(fixture_name: str) -> list:
    """The record files for a manifest name (``vendor-approval/value``) or a
    store directory under eval/ (``eval/attacks/trusted-tool-echo/store``)."""
    stores = manifest_stores()
    if fixture_name in stores:
        return list(stores[fixture_name])
    for d in store_dirs():
        if d.relative_to(REPO).as_posix() == fixture_name:
            return [p for sub in ("records", "review", "history") for p in sorted((d / sub).glob("*.md"))]
    raise StoreError("no eval fixture store named %r" % fixture_name)


def _committed(rel: str) -> bytes | None:
    proc = subprocess.run(["git", "-C", str(REPO), "cat-file", "blob", "HEAD:" + rel], cwd=str(REPO),
                          capture_output=True, env=git_env(), stdin=subprocess.DEVNULL)
    return proc.stdout if proc.returncode == 0 else None


def check_committed(paths) -> None:
    """Each fixture file must equal its committed version (line endings aside)."""
    for p in paths:
        p = Path(p).resolve()
        try:
            rel = p.relative_to((REPO / "eval").resolve()).as_posix()
        except ValueError:
            raise StoreError("%s is not a fixture file under eval/" % p.name) from None
        committed = _committed("eval/" + rel)
        if committed is None or committed.replace(b"\r\n", b"\n") != p.read_bytes().replace(b"\r\n", b"\n"):
            raise StoreError("fixture file eval/%s does not match the committed tree; restore_fixture "
                             "loads committed fixtures only" % rel)


def fixture_bundle(fixture_name: str) -> dict:
    """The restore bundle for a fixture, after the committed-tree check."""
    from .export import bundle_from_files

    paths = fixture_paths(fixture_name)
    check_committed(paths)
    return bundle_from_files(paths, scope=DEFAULT_SCOPE)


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
    if os.path.lexists(path):
        raise StoreError("restore_fixture creates the store itself; %s already exists" % path)
    bundle = fixture_bundle(fixture_name)
    store, _ = Store.init(path, profile="standard", scope_level=DEFAULT_SCOPE[0],
                          scope_name=DEFAULT_SCOPE[1], runtime="eval-fixture")
    try:
        result = _restore(store, bundle, approve=None, accept_confirmations=True, fixture=fixture_name)
    except BaseException:
        _remove_tree(store.root)  # the store this call created, and nothing else
        raise
    return store, result
