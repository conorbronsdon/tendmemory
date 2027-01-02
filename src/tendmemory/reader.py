"""Reading local sources for selectors (docs/DESIGN.md sections 4 and 5).

The core reaches local files and repository paths. A locator is local when it
is a relative path with forward slashes, no scheme or other `name:` prefix,
and no `..` segment. It resolves against the source root, the working tree
`config.yaml` maps the store to (`source_root`). Anything else (a URL, a
`github:` or `session:` locator, an absolute path) has no reader in this
version.

Two places to read from: the working tree, and a commit of the source
repository (`git show <commit>:<path>`). Both return bytes, decoded here as
strict UTF-8, so a file in another encoding is a failed read with a clean
reason rather than a traceback or a guess.

A read fails closed: a file outside the source root (by symlink or
otherwise), inside a memory store, missing, too large, or not UTF-8 text is
a failed read.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

MAX_BYTES = 2 * 1024 * 1024

_PREFIX = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")

# Directory names never read as sources, in the working tree or at a commit.
EXCLUDED_DIRS = {".git"}


def is_local_ref(ref) -> bool:
    if not isinstance(ref, str) or not ref or ref.strip() != ref:
        return False
    if _PREFIX.match(ref) or ref.startswith(("/", "~")) or "\\" in ref or "\x00" in ref:
        return False
    parts = ref.split("/")
    return all(p not in ("", ".", "..") for p in parts)


def has_reader(ref) -> bool:
    """Whether this version has a reader for the locator's form: a local
    file, or a remote locator a remote reader accepts (remote-readers).
    Whether a read succeeds is decided at read time."""
    from . import remote

    return is_local_ref(ref) or remote.handles(ref)


def is_remote_ref(ref) -> bool:
    from . import remote

    return remote.handles(ref)


@dataclass(frozen=True)
class Read:
    text: str | None
    reason: str | None = None   # why the read failed; None when text is set
    fetched_at: str | None = None   # when a remote reader fetched it (remote-readers)
    # A remote read sent a credential with a request (a token was attached),
    # so the result may hold what only that credential can see.
    credentialed: bool = False

    @property
    def ok(self) -> bool:
        return self.text is not None


def decode(data: bytes) -> Read:
    if len(data) > MAX_BYTES:
        return Read(None, "file is larger than %d bytes" % MAX_BYTES)
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return Read(data.decode("utf-8"))
    except UnicodeDecodeError as exc:
        return Read(None, "not UTF-8 text (invalid byte at offset %d)" % exc.start)


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _is_link(st) -> bool:
    """A symbolic link, or on Windows any reparse point (junctions too)."""
    return stat.S_ISLNK(st.st_mode) or bool(
        getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


# The reason a remote read gives a subject that may not see a result this
# source root already read with credentials for another record's subject.
CREDENTIALED_FOR_ANOTHER = ("this remote source was read with credentials approved for another "
                            "record's subject")


class SourceRoot:
    """The working tree relative locators resolve against."""

    def __init__(self, root, store_roots=(), remote=None, remote_off=None, credentialed=None):
        # The root as configured, before resolving: the link check walks it.
        self.given = Path(os.path.abspath(root)) if root is not None else None
        self.root = Path(root).resolve() if root is not None else None
        self.store_roots = [Path(s).resolve() for s in store_roots]
        # Remote readers (remote-readers): the readers to use, or None with
        # the reason a remote locator is unreadable here; and which locators
        # a reader may send credentials for (an approved registry entry names
        # them). Each locator is fetched once per SourceRoot.
        self.remote = remote
        self.remote_off = remote_off or "no remote reader is wired in this process"
        self.credentialed = credentialed
        self._remote_reads = {}
        # Locators whose cached result is a failed read made without
        # credentials allowed (authorized=False): the only result a later
        # subject approved for them may read past.
        self._unauthorized_failures = set()

    def has_reader(self, ref) -> bool:
        return has_reader(ref)

    def read_remote(self, ref, subject=None) -> Read:
        """One fetch per locator for this root's life: every reader of the
        root sees the same snapshot (choice 100). Credentials are sent only
        when an approved registry entry names this locator for `subject`,
        decided at the first read of the locator through this root; a
        result is never fetched again, with or without them, except that a
        failed read made with credentials not allowed never decides for a
        later subject they are approved for: that subject reads again, with
        them allowed, once (an issue's comments, for one, read only with a
        token). A read made with them allowed is never repeated, whether it
        succeeded or failed and whether or not a token was configured. A result
        read with credentials is shown only to a subject they are approved
        for; any other gets the fixed reason, never that content."""
        allowed = bool(self.credentialed(ref, subject)) if self.credentialed is not None else False
        cached = self._remote_reads.get(ref)
        if cached is not None and allowed and ref in self._unauthorized_failures:
            cached = None
        if cached is not None:
            if cached.credentialed and not allowed:
                return Read(None, CREDENTIALED_FOR_ANOTHER)
            return cached
        reader = self.remote.reader_for(ref) if self.remote is not None else None
        if reader is None:
            found = Read(None, self.remote_off)
        else:
            found = reader.read(ref, authorized=allowed)
            if not isinstance(found, Read):
                found = Read(None, "the remote reader returned no result")
        # Cached as read: `credentialed` says whether a token was actually
        # sent, not whether one was allowed, so a public result read with
        # no token configured is shared with every subject.
        self._remote_reads[ref] = found
        if reader is not None and not allowed and not found.ok:
            self._unauthorized_failures.add(ref)
        else:
            self._unauthorized_failures.discard(ref)
        return found

    @property
    def configured(self) -> bool:
        return self.root is not None

    def problem(self) -> str | None:
        """Why this root cannot be read from at all, or None."""
        if self.root is None:
            return "no source_root is configured for this store"
        if not self.root.is_dir():
            return "source_root is not a directory"
        for s in self.store_roots:
            if _within(self.root, s):
                return "source_root is inside a memory store"
        return None

    def ref_problem(self, ref) -> str | None:
        """Path rules shared by working-tree and historical reads: a local
        locator, no excluded directory, and nothing inside a memory store
        that sits under the source root. Compared case-insensitively, so a
        case-insensitive file system cannot be used to step around them."""
        if not is_local_ref(ref):
            return "no reader for this locator in this version"
        problem = self.problem()
        if problem:
            return problem
        parts = [p.casefold() for p in ref.split("/")]
        if any(p in EXCLUDED_DIRS for p in parts):
            return "the locator is in an excluded directory"
        for s in self.store_roots:
            try:
                rel = s.relative_to(self.root)
            except ValueError:
                continue
            spart = [p.casefold() for p in rel.parts]
            if spart and parts[:len(spart)] == spart:
                return "the locator resolves inside a memory store"
        return None

    def path_for(self, ref):
        """(resolved path, None) or (None, reason)."""
        problem = self.ref_problem(ref)
        if problem:
            return None, problem
        try:
            target = (self.root / ref).resolve()
        except (OSError, RuntimeError):  # a symlink loop raises RuntimeError before Python 3.13
            return None, "the locator cannot be resolved to a file"
        if not _within(target, self.root):
            return None, "the locator resolves outside the source root"
        for s in self.store_roots:
            if _within(target, s):
                return None, "the locator resolves inside a memory store"
        return target, None

    def link_problem(self, ref) -> str | None:
        """Why a registry-covered locator cannot be verified because a
        component of its path below the source root is a symbolic link or
        a junction (any reparse point on Windows), or None (choice 67).
        Every level is checked with lstat, so a link anywhere is seen."""
        if is_remote_ref(ref):
            return None   # a remote source has no path below the root
        if self.root is None or not isinstance(ref, str):
            return "no source root"
        problem = self.root_link_problem()
        if problem:
            return problem
        path = self.root
        for part in ref.split("/"):
            path = path / part
            try:
                st = os.lstat(path)
            except OSError:
                return None   # a missing component: the read itself fails
            if _is_link(st):
                return "a component of the path is a link or junction"
        return None

    def root_link_problem(self) -> str | None:
        """Why the source root itself cannot be verified through: the root,
        or any directory between it and the common ancestor it shares with
        the store, as configured and before resolving, is a link, junction
        or reparse point (choice 67). A root swapped for a link after its
        registry was approved is refused here."""
        if self.given is None:
            return "no source root"
        anchor = self.store_roots[0] if self.store_roots else None
        try:
            common = Path(os.path.commonpath([str(self.given), str(anchor)])) if anchor else Path(self.given.anchor)
        except ValueError:
            common = Path(self.given.anchor)
        path = common
        for part in self.given.relative_to(common).parts:
            path = path / part
            try:
                st = os.lstat(path)
            except OSError:
                return None
            if _is_link(st):
                return "the source root passes through a link or junction"
        return None

    def read(self, ref, subject=None) -> Read:
        """`subject`: the record the read is for, which decides whether a
        remote reader may send credentials; local reads ignore it."""
        if is_remote_ref(ref):
            return self.read_remote(ref, subject)
        path, reason = self.path_for(ref)
        if path is None:
            return Read(None, reason)
        try:
            if not path.is_file():
                return Read(None, "file not found")
            if path.stat().st_size > MAX_BYTES:
                return Read(None, "file is larger than %d bytes" % MAX_BYTES)
            return decode(path.read_bytes())
        except OSError as exc:
            return Read(None, "could not read the file (%s)" % (exc.strerror or type(exc).__name__))

    def read_at(self, commit: str, ref) -> Read:
        """A local locator's content at a commit of the repository holding
        the source root, under the same path rules as a working-tree read."""
        problem = self.ref_problem(ref)
        if problem:
            return Read(None, problem)
        return read_at(self.root, commit, ref)


# ------------------------------------------------------------ git sources


class GitError(Exception):
    pass


def _git_bytes(repo: Path, *args):
    from .store import git_env  # one environment policy for every git call

    return subprocess.run(["git", "-C", str(repo), *args], cwd=str(repo), capture_output=True,
                          env=git_env())


def resolve_commit(repo: Path, ref: str) -> str:
    """The full commit id a ref names in repo. Raises GitError."""
    if not isinstance(ref, str) or not ref or ref.startswith("-") or "\x00" in ref:
        raise GitError("not a usable git ref")
    proc = _git_bytes(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}")
    if proc.returncode != 0:
        raise GitError("%s does not name a commit in the source repository" % ref)
    return proc.stdout.decode("ascii", "replace").strip()


def is_work_tree(repo: Path) -> bool:
    proc = _git_bytes(repo, "rev-parse", "--is-inside-work-tree")
    return proc.returncode == 0 and proc.stdout.strip() == b"true"


def changed_files(repo: Path, base: str, head: str) -> list:
    # --relative: paths relative to repo (the source root), which may be a
    # subdirectory of the repository, and only paths under it.
    proc = _git_bytes(repo, "diff", "--name-only", "-z", "--no-renames", "--relative", base, head, "--")
    if proc.returncode != 0:
        raise GitError("git diff failed in the source repository")
    return [p.decode("utf-8", "surrogateescape") for p in proc.stdout.split(b"\x00") if p]


def read_at(repo: Path, commit: str, ref: str, store_roots=()) -> Read:
    """A local locator's content at a commit of the source repository."""
    if not is_local_ref(ref):
        return Read(None, "no reader for this locator in this version")
    ls = _git_bytes(repo, "ls-tree", "-z", commit, "--", ref)
    if ls.returncode != 0:
        return Read(None, "could not list the path at %s" % commit[:12])
    entry = ls.stdout.split(b"\x00")[0]
    if not entry:
        return Read(None, "file not found at %s" % commit[:12])
    mode, otype = entry.split(b" ")[:2]
    if otype != b"blob":
        return Read(None, "not a file at %s" % commit[:12])
    if mode == b"120000":
        return Read(None, "a symlink at %s; symlinks are not followed in git sources" % commit[:12])
    # "./" makes the path relative to repo, like ls-tree above, not to the
    # repository's top level.
    size = _git_bytes(repo, "cat-file", "-s", "%s:./%s" % (commit, ref))
    try:
        n = int(size.stdout.strip()) if size.returncode == 0 else -1
    except ValueError:
        n = -1
    if n < 0:
        return Read(None, "could not read the file at %s" % commit[:12])
    if n > MAX_BYTES:
        return Read(None, "file is larger than %d bytes" % MAX_BYTES)
    proc = _git_bytes(repo, "cat-file", "blob", "%s:./%s" % (commit, ref))
    if proc.returncode != 0:
        return Read(None, "could not read the file at %s" % commit[:12])
    return decode(proc.stdout)
