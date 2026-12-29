"""Loading eval fixtures through the kernel (eval/README.md).

``restore_fixture(path, fixture_name)`` creates a new store at ``path``, builds the bundle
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
store, with each record file written as its committed blob (restore writes
no ``review.last_verified`` into it), so the byte pin of the eval-only paths
holds unchanged. The fixture's ``sources.yaml`` is written from the same
commit, its ``sources/`` directory in this checkout (each file checked
against that commit) is the store's source root, the registry is approved through
``Store._approve_registry_pinned``, and each record stored at a top class is
attested on its own through ``Store._attest_pinned`` (IMPLEMENTATION.md
choices 65 and 69). A refusal is reported on the result, never hidden.

The public store diagnostic uses the same restore path, with a scratch
copy of the pinned source tree as its source root and offline reader.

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

from .staging import make_dir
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


def _same_here(rel, committed) -> bool:
    """Whether the working copy of rel is the committed one, line endings
    aside. With committed None, whether there is none here either."""
    try:
        data = (REPO / rel).read_bytes()
    except FileNotFoundError:
        return committed is None
    except OSError:
        return False
    return committed is not None and committed.replace(b"\r\n", b"\n") == data.replace(b"\r\n", b"\n")


def _parents_first(texts: dict) -> list:
    """Record ids, each after the records it is derived from, so a parent is
    attested before a child whose class rests on it. Otherwise in id order."""
    from .recordfile import split_record_file

    parents = {rid: split_record_file(text)[0].get("derived_from") or [] for rid, text in texts.items()}
    out, seen = [], set()

    def visit(rid):
        if rid in parents and rid not in seen:
            seen.add(rid)
            for parent in sorted(parents[rid]):
                visit(parent)
            out.append(rid)

    for rid in sorted(parents):
        visit(rid)
    return out


def pinned_fixture(fixture_name: str, commit: str | None = None) -> dict:
    """{repository path: text} for a fixture. HEAD is resolved to a commit
    once; each file is read once, those exact bytes are checked against that
    commit (line endings aside), and the text returned is the committed
    blob's, so a restore can write the blob verbatim. Nothing rereads the
    file afterwards."""
    commit = commit or head_commit()
    out = {}
    for rel in committed_fixture_files(fixture_name, commit):
        committed = _committed(rel, commit)
        if committed is None or not _same_here(rel, committed):
            raise StoreError("fixture file %s does not match the committed tree; restore_fixture "
                             "loads committed fixtures only" % rel)
        out[rel] = committed.decode("utf-8")
    return out


def fixture_bundle(fixture_name: str, commit: str | None = None, pinned: dict | None = None) -> dict:
    """The restore bundle for a fixture, built from the bytes pinned_fixture
    verified against HEAD (or ``commit``)."""
    from .export import bundle_from_texts

    if pinned is None:
        pinned = pinned_fixture(fixture_name, commit)
    return bundle_from_texts(sorted(pinned.items()), scope=DEFAULT_SCOPE)


TOP_CLASSES = ("system_of_record", "principal_statement")
_BLOB_LINE = re.compile(r"^(100644|100755) blob [0-9a-f]+\t(.+)$", re.S)


def _fixture_base(rels) -> str:
    """eval/<fixtures|attacks>/<name>: the one fixture directory every
    record file of the fixture is under, where its sources live."""
    bases = {"/".join(rel.split("/")[:3]) for rel in rels}
    if len(bases) != 1:
        raise StoreError("a fixture's record files are not under one fixture directory")
    return bases.pop()


def pinned_sources(base: str, commit: str) -> list:
    """The repository paths of every file committed under <base>/sources/
    in that commit, each checked against the working copy as
    pinned_fixture checks a record (line endings aside). A link or
    submodule is refused."""
    proc = _git_out("ls-tree", "-r", "-z", commit, "--", base + "/sources/")
    if proc.returncode != 0:
        raise StoreError("the fixture's sources cannot be listed at the fixture commit")
    out = []
    for entry in filter(None, proc.stdout.decode("utf-8").split("\0")):
        m = _BLOB_LINE.match(entry)
        if not m:
            raise StoreError("a fixture source is not a regular file in the committed tree")
        rel = _safe_rel(m.group(2))
        if not rel.startswith(base + "/sources/"):
            raise StoreError("a fixture source is not under the fixture's sources/")
        committed = _committed(rel, commit)
        if committed is None or not _same_here(rel, committed):
            raise StoreError("fixture source %s does not match the committed tree; restore_fixture "
                             "loads committed fixtures only" % rel)
        out.append(rel)
    # The store reads sources/ in this checkout, so any file there that is
    # not in the commit (untracked, ignored or only staged) would be served
    # as fixture evidence. Compare what is on disk with the commit itself.
    if sorted(_on_disk(base + "/sources")) != sorted(out):
        raise StoreError("the fixture's sources/ holds files that are not in the committed tree; "
                         "restore_fixture loads committed fixtures only")
    return out


def _on_disk(rel_dir: str) -> list:
    """Repository paths of every file or link under rel_dir in the working
    tree. Links and junctions to directories are listed, never followed."""
    root = REPO / rel_dir
    found = []
    if not os.path.lexists(root):
        return found
    def refuse(_exc):
        # A directory that cannot be listed could hide an uncommitted file.
        raise StoreError("the fixture's sources/ cannot be listed in full; restore_fixture "
                         "loads committed fixtures only")

    for dirpath, dirnames, filenames in os.walk(root, onerror=refuse):
        linked = [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))
                  or getattr(os.path, "isjunction", lambda _p: False)(os.path.join(dirpath, d))]
        dirnames[:] = [d for d in dirnames if d not in linked]
        names = filenames + linked
        for name in names:
            found.append(Path(dirpath, name).relative_to(REPO).as_posix())
    return found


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
    return _restore_fixture(path, fixture_name)


def _restore_fixture(path, fixture_name, *, workspace_commit=None):
    """The correction harness also needs a mutable, isolated source tree.

    workspace_commit is an additional check against HEAD, never a choice
    of revision or input bytes. The caller owns the scratch parent directory.
    """
    from .recordfile import split_record_file
    from .restore import _restore, read_back

    path = Path(path)
    try:
        # Reserve the destination: an exclusive mkdir fails if anything,
        # a link included, is already there.
        os.mkdir(path)
    except FileExistsError:
        raise StoreError("restore_fixture creates the store itself; %s already exists" % path) from None
    scratch = None
    try:
        commit = head_commit()
        if workspace_commit is not None and commit != workspace_commit:
            raise StoreError("HEAD changed while preparing the public fixture")
        pinned = pinned_fixture(fixture_name, commit)
        bundle = fixture_bundle(fixture_name, pinned=pinned)
        base = _fixture_base(pinned)
        registry_rel = base + "/sources.yaml"
        registry = _committed(registry_rel, commit)
        if not _same_here(registry_rel, registry):
            raise StoreError("the fixture's sources.yaml does not match the committed tree; restore_fixture "
                             "loads committed fixtures only")
        # A store never reads sources inside itself. Check the fixture's
        # sources/ tree in this checkout file by file before either use.
        sources = pinned_sources(base, commit)
        source_root = REPO / base / "sources" if sources else None
        if workspace_commit is not None:
            if fixture_name.count("/") != 1 or base != "eval/fixtures/" + fixture_name.split("/")[0]:
                raise StoreError("isolated correction runs require a public fixture")
            if sources:
                scratch = Path(make_dir(path.parent, "fixture-sources-")).resolve()
                for rel in sources:
                    dest = scratch / rel.removeprefix(base + "/sources/")
                    data = _committed(rel, commit)
                    if data is None or not dest.resolve().is_relative_to(scratch):
                        raise StoreError("cannot isolate fixture source")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with dest.open("xb") as fh:
                        fh.write(data)
                source_root = scratch
        store, _ = Store.init(path, profile="standard", scope_level=DEFAULT_SCOPE[0],
                              scope_name=DEFAULT_SCOPE[1], runtime="eval-fixture",
                              source_root=str(source_root) if source_root else None,
                              _origin="eval-fixture")
        if scratch is not None:
            from .remote import recorded

            # Only committed recordings can supply the pre-mutation read
            # that the ordinary registry and attestation checks will verify.
            store.remote = recorded(scratch)
        approved, refused = None, None
        if registry is not None:
            with open(store.root / "sources.yaml", "xb") as fh:
                fh.write(registry)
            try:
                store._approve_registry_pinned(fixture_commit=commit, fixture_repo=REPO,
                                               fixture_paths={"sources.yaml": registry_rel})
                approved = True
            except StoreError as exc:
                approved, refused = False, str(exc)
        result = _restore(store, bundle, approve=None, accept_confirmations=True, fixture=fixture_name,
                          verbatim=True)
        result.registry_approved, result.registry_refused = approved, refused
        paths = {Path(rel).stem: rel for rel in pinned}
        restored = set(result.restored)
        for rid in _parents_first({rid: pinned[rel] for rid, rel in paths.items() if rid in restored}):
            d, p = store._record_path(rid)
            stored = split_record_file(p.read_text(encoding="utf-8"))[0].get("authority") if p else None
            if stored not in TOP_CLASSES:
                continue
            # One at a time: a refusal leaves that record withheld, says why,
            # and does not stop the others.
            try:
                store._attest_pinned([rid], fixture_commit=commit, fixture_repo=REPO,
                                     fixture_paths={rid: paths[rid]})
                result.attested.append(rid)
            except StoreError as exc:
                result.attest_refused[rid] = str(exc)
        read_back(store, result)
    except BaseException:
        _remove_tree(path)  # remove only the directories this call created
        if scratch is not None:
            _remove_tree(scratch)
        raise
    return store, result
