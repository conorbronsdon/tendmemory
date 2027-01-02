"""The file backend: a store directory that is its own git repository.

Layout (docs/DESIGN.md section 3):

    records/ history/ review/ inbox/ proposals/ receipts/ eval/fixtures/
    config.yaml, .gitignore covering .sidecar/ .local/ .derived/

The kernel is the only writer to records/ and history/. Commit messages and
receipts carry ids, counts and digests, never record text.
"""
from __future__ import annotations

import contextlib
import copy
import functools
import hashlib
import json
import os
import re
import secrets
import shutil
import string
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from . import ancestry
from . import audit_json
from . import authority as auth
from . import claim_details
from . import config as cfg
from .credentials import credential_findings
from .eligibility import core_reasons, eligibility_reasons
from . import selectors
from . import sidecar_capture
from . import storelock
from .reader import SourceRoot, is_local_ref
from .recordfile import (
    RecordFileError, create_file, parsed_file_errors, read_text, render_record_file, replace_file,
    split_record_file, write_text_lf,
)
from .schema import RECORD_SCHEMA, key_label, surely_valid
from .spans import file_digest, span_digest
from .staging import make_dir
from .textsafe import invisible_characters

LAYOUT = ("records", "history", "review", "inbox", "proposals", "receipts", "eval/fixtures")
ACTIVE_DIRS = ("records", "review")
RECORD_DIRS = ("records", "review", "history")
# What the kernel writes and commits: checked after a write that ended partway.
WRITTEN_PATHS = (*RECORD_DIRS, "inbox", "proposals", "receipts", "config.yaml", "rejections.jsonl",
                 "remotes.jsonl")
GITIGNORE_ENTRIES = (".sidecar/", ".local/", ".derived/")
PLACEHOLDER = ".gitkeep"
RECORD_ID_RE = re.compile(RECORD_SCHEMA["$defs"]["record_id"]["pattern"])
_ALNUM = string.ascii_lowercase + string.digits


class StoreError(Exception):
    """An operation was refused. The message says why."""


class NoStore(StoreError):
    """The directory holds no store."""


class NoRecord(StoreError):
    """The text given as a record id names no record."""


_HELD_KEYS = {"confirmation", "claim_sha256"}
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_STAMP = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")


def held_confirmation_problems(entry) -> list:
    """Why a confirmation held in a restore receipt cannot be written into a
    record: the entry is projected onto exactly its two fields, the digest
    must be a digest (or null, for a stub with no claim), and the
    confirmation is exactly a by and an at, rescanned for credentials, local
    paths and control characters. `by` is held to the core schema's rule for
    a confirming principal, a non-empty string (an identifier on a
    sensitive stub, which the schema check of the whole record enforces),
    not to the scope pattern: export, restore planning and restore-confirm
    all apply this one check."""
    from .export import _LOCAL
    from .credentials import find_credentials
    from .textsafe import line

    if not (isinstance(entry, dict) and set(entry) == _HELD_KEYS):
        return ["it is not exactly a confirmation and a claim digest"]
    problems = []
    digest = entry["claim_sha256"]
    if digest is not None and not (isinstance(digest, str) and _DIGEST.fullmatch(digest)):
        problems.append("the claim digest is not a digest")
    conf = entry["confirmation"]
    if not (isinstance(conf, dict) and set(conf) == {"by", "at"}):
        return problems + ["the confirmation is not exactly a by and an at"]
    by, at = conf["by"], conf["at"]
    if not (isinstance(at, str) and _STAMP.fullmatch(at)):
        problems.append("at is not a UTC timestamp")
    if not isinstance(by, str) or not by:
        problems.append("by is not a non-empty principal name")
    for value in (by, at):
        if isinstance(value, str):
            if line(value) != value:
                problems.append("it holds control or line-break characters")
            if _LOCAL.match(value):
                problems.append("it names a place on a machine")
            if find_credentials(value):
                problems.append("it holds a credential shape")
    return sorted(set(problems), key=problems.index)


def claim_block(claim) -> str:
    """A claim as the person confirming it sees it: an indented block, every
    line prefixed and escaped, so no part of it can look like a prompt."""
    from .textsafe import line

    text = claim if isinstance(claim, str) else str(claim)
    return "Claim:\n" + "\n".join("    | " + line(part) for part in text.split("\n"))


def refuses_unfinished_restore(fn):
    """For a read entry point whose first argument is the store: refuse while
    a restore is unfinished, and refuse at the end when a restore started,
    finished or rolled back while it ran: the restore epoch and the marker are
    read when the read starts and checked again when it ends
    (IMPLEMENTATION.md choice 50)."""

    @functools.wraps(fn)
    def guarded(store, *args, **kwargs):
        epoch = store._read_begin()
        result = fn(store, *args, **kwargs)
        store._read_end(epoch)
        return result

    return guarded


# The hot set loads at every session start and lives in .derived/, outside
# the sidecar: a sensitive record never gets a line there (hotset.lines).
HOT_SENSITIVE = ("a sensitive record never enters the hot set; capture it without --hot "
                 "and recall it by query")


class CaptureRejected(StoreError):
    pass


class CredentialRejected(CaptureRejected):
    pass


class SubjectHeld(CaptureRejected):
    def __init__(self, existing_id: str, scope):
        self.existing_id = existing_id
        self.scope = scope
        super().__init__(
            "an active record already holds this subject in scope %s/%s: %s. Nothing was written."
            % (scope[0], scope[1], existing_id)
        )


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _withhold_locator(warning: str) -> str:
    """A pointer warning with its locator digest replaced, for a sensitive
    capture: the reason stays (a fixed vocabulary), the digest does not."""
    head = POINTER_NO_READER.split("%s")[0]
    if not warning.startswith(head):
        return warning
    return head + "(withheld: sensitive record)" + _LOCATOR_DIGEST.sub("", warning[len(head):], count=1)


_LOCATOR_DIGEST = re.compile(r"^sha256 [0-9a-f]+")


def _ts(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rand(n: int) -> str:
    return "".join(secrets.choice(_ALNUM) for _ in range(n))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Variables that make git act on a repository, index or object store other
# than the one named by -C, or inject configuration for one invocation.
_GIT_REDIRECT_VARS = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_PREFIX",
    "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM", "GIT_SHALLOW_FILE",
    "GIT_GRAFT_FILE", "GIT_REPLACE_REF_BASE", "GIT_NO_REPLACE_OBJECTS", "GIT_QUARANTINE_PATH",
)

_IDENTITY_VARS = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")


def _without_redirects() -> dict:
    return {k: v for k, v in os.environ.items()
            if k not in _GIT_REDIRECT_VARS and k != "GIT_CONFIG_PARAMETERS"
            and k != "GIT_CONFIG" and not k.startswith("GIT_CONFIG_")}


def git_env() -> dict:
    """The environment every kernel git call runs in.

    No redirection variables, no configuration injected through the
    environment, and no system or global configuration file: settings there
    (hooks, a moved work tree, filters, fsmonitor) could change what a store
    commit does. Only the store's own .git/config is read, and the commands
    pin the git dir, the work tree and the hooks path on top of it.
    """
    env = _without_redirects()
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    # A missing object in a partial clone is an unavailable local read.
    # Do not let Git silently reach a remote during a local-only operation.
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["GIT_ALLOW_PROTOCOL"] = ""
    # Paths handed to git are names, never patterns: `inbox/new[1].json`
    # cannot match `inbox/new1.json` in any kernel git call.
    for k in ("GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"):
        env.pop(k, None)
    env["GIT_LITERAL_PATHSPECS"] = "1"
    return env


def commit_identity(root) -> dict:
    """GIT_AUTHOR_* and GIT_COMMITTER_* for a store commit.

    The identity is the one piece of the person's own git configuration the
    kernel uses. It is resolved with git's own precedence: for the author,
    GIT_AUTHOR_NAME, then author.name, then user.name (and GIT_AUTHOR_EMAIL,
    author.email, user.email, then EMAIL); the committer the same way with
    committer.*. Configuration is read from the person's normal files, with
    only the repository redirection variables removed, and the result is
    passed to the commit as environment variables, so nothing else from those
    files reaches the commit. Git's last resort, a name and address made up
    from the machine, is not used: with no identity the write is refused.
    Works before the store exists (reads from the nearest existing parent).
    """
    probe = Path(root)
    while not probe.exists():
        probe = probe.parent
    env = {k: v for k, v in os.environ.items() if k not in _GIT_REDIRECT_VARS}

    def conf(key):
        proc = subprocess.run(["git", "-C", str(probe), "config", "--get", key], cwd=str(probe),
                              capture_output=True, text=True, encoding="utf-8", env=env)
        return proc.stdout.strip() if proc.returncode == 0 else ""

    cache = {}

    def lookup(key):
        if key not in cache:
            cache[key] = conf(key)
        return cache[key]

    found = {}
    for role in ("AUTHOR", "COMMITTER"):
        lower = role.lower()
        found["GIT_%s_NAME" % role] = (os.environ.get("GIT_%s_NAME" % role)
                                       or lookup(lower + ".name") or lookup("user.name"))
        found["GIT_%s_EMAIL" % role] = (os.environ.get("GIT_%s_EMAIL" % role)
                                        or lookup(lower + ".email") or lookup("user.email")
                                        or os.environ.get("EMAIL", ""))
    missing = sorted(k for k, v in found.items() if not v)
    if missing:
        raise StoreError("no commit identity (%s): set user.name and user.email in your git "
                         "configuration, or GIT_AUTHOR_* and GIT_COMMITTER_*" % ", ".join(missing))
    return found


def _is_junction(path) -> bool:
    if hasattr(os.path, "isjunction"):
        return os.path.isjunction(path)
    return _junction_stat(os.lstat(path))


def _junction_stat(st) -> bool:
    """_is_junction, from an lstat result already in hand."""
    if hasattr(os.path, "isjunction"):
        return getattr(st, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    return bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def config_hooks(root) -> list:
    """Hook settings (hook.<name>.*) in the store's own git configuration,
    includes followed. Newer git runs hooks declared this way whatever the
    hooks path says, so the kernel refuses to write while any exist. No
    scope flag is passed: system and global config are already off in the
    kernel's git environment, so git reads the repository config and the
    per-worktree config (extensions.worktreeConfig), which --local would
    leave out."""
    proc = _git(root, "config", "--includes", "--get-regexp", r"^hook\.", check=False)
    if proc.returncode not in (0, 1):
        raise StoreError("could not read the store's git configuration for hooks: %s"
                         % (proc.stderr.strip() or proc.returncode))
    return sorted({line.split(None, 1)[0] for line in proc.stdout.splitlines() if line.strip()})


def _refuse_config_hooks(root) -> None:
    found = config_hooks(root)
    if found:
        raise StoreError("the store's git configuration declares hooks (%s); the kernel will "
                         "not write while git could run them. Remove them from .git/config, "
                         ".git/config.worktree, and any file either includes."
                         % ", ".join(found))


def _store_git_args(root) -> list:
    dot_git = Path(root) / ".git"
    # A folder without a .git of its own still gets the settings below: git
    # then uses whatever repository is around it, and that one's configuration.
    place = ["--git-dir", str(dot_git), "--work-tree", str(root)]
    if not dot_git.exists() and not dot_git.is_symlink():
        place = []
    elif dot_git.is_symlink() or not dot_git.is_dir():
        raise StoreError("the store's .git is not a directory; refusing to follow it")
    return [*place,
            # HEAD is always a regular file in a git dir, so nothing can exist
            # under this absolute path on any OS: no hook can be found there.
            "-c", "core.hooksPath=" + str(dot_git / "HEAD" / "no-hooks"),
            "-c", "core.fsmonitor=false",
            # git log checks signatures with a program the configuration names.
            "-c", "log.showSignature=false",
            # Keep any automatic Git maintenance inside the writer's
            # lifetime. Detached jobs outlive the lock and accumulate in
            # containers whose PID 1 does not collect exited children.
            "-c", "maintenance.autoDetach=false", "-c", "gc.autoDetach=false"]


def _crosses_a_link(root, path) -> bool:
    """True when a parent of path under the store is a symlink or a
    junction. The leaf is not opened; the caller checks the leaf itself."""
    root = Path(os.path.abspath(str(root)))
    try:
        rel = Path(os.path.abspath(str(path))).relative_to(root)
    except ValueError:
        return True
    current = str(root)
    for part in rel.parts[:-1]:
        current = os.path.join(current, part)
        try:
            st = os.lstat(current)
        except OSError:
            return True
        if stat.S_ISLNK(st.st_mode) or _junction_stat(st) or not stat.S_ISDIR(st.st_mode):
            return True
    return False


def plain_file_under(root, path) -> bool:
    """True when path is a regular file reached through no link: the
    leaf and each parent under the store are checked with lstat, and
    neither a symlink nor a junction counts. The file is not opened."""
    if _crosses_a_link(root, path):
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode) and not _junction_stat(st)


def derived_write_problem(root, path) -> str | None:
    """Why `path`, a file under the store's .derived/, must not be written,
    or None. .derived/ is an untracked cache: a link there (one committed
    in a checkout, say) could carry a write onto a tracked file, so the
    file's directory must resolve to the same place under the store's own
    .derived/, and git must not track the file. Check before any mkdir."""
    return derived_write_problems(root, [path])[path]


def derived_write_problems(root, paths) -> dict:
    """{path: derived_write_problem} for several files, asking git once when
    it tracks none of them."""
    root = Path(root)
    found = {path: _derived_path_problem(root, path) for path in paths}
    clear = [path for path, problem in found.items() if problem is None]
    if clear and (len(clear) == 1 or _tracking_problem(root, clear)):
        found.update((path, _tracking_problem(root, [path])) for path in clear)
    return found


def _derived_path_problem(root, path) -> str | None:
    root = Path(root)
    rel = Path(path).relative_to(root)
    try:
        if rel.parts[0] != ".derived" or Path(path).parent.resolve() != (root.resolve() / rel).parent:
            return ".derived resolves outside the store's .derived directory"
        if os.path.lexists(path) and not plain_file_under(root, path):
            return "the derived destination is not an ordinary file"
    except (OSError, RuntimeError):
        return "cannot resolve the derived destination"
    return None


def _tracking_problem(root, paths) -> str | None:
    names = [Path(path).relative_to(root).as_posix() for path in paths]
    try:
        listing = _git(root, "ls-files", "--", *names, check=False)
        if listing.returncode:
            return "cannot verify that the derived file is untracked"
        tracked = listing.stdout.strip()
    except StoreError as exc:
        return str(exc)
    if tracked:
        return "%s is tracked by git" % ", ".join(names)
    return None


def _git(root, *args, check=True, store=True, identity=None, extra_env=None):
    env = git_env()
    if identity:
        env.update(identity)
    if extra_env:
        env.update(extra_env)
    pinned = _store_git_args(root) if store else []
    proc = subprocess.run(
        ["git", "-C", str(root), *pinned, *args], cwd=str(root), capture_output=True, text=True,
        encoding="utf-8", env=env, **storelock.child_kwargs(),
    )
    if check and proc.returncode != 0:
        raise StoreError("git %s failed: %s" % (args[0], proc.stderr.strip() or proc.stdout.strip()))
    return proc


def inside_git_work_tree(path: Path) -> bool:
    probe = path
    while not probe.exists():
        probe = probe.parent
    proc = _git(probe, "rev-parse", "--is-inside-work-tree", check=False, store=False)
    return proc.returncode == 0 and proc.stdout.strip() == "true"


@dataclass
class SourceInput:
    ref: str
    quote: str | None = None
    channel: str = auth.CHANNEL_AGENT
    select: dict | None = None
    expected_sha256: str | None = None  # optional preview binding, never stored


@dataclass
class CaptureInput:
    """The six fields (id is optional and generated from the subject), plus
    the fields stricter profiles ask a capture to supply."""

    claim: str
    subject: str
    sources: list
    id: str | None = None
    mode: str = "value"
    status: str = "active"
    type: str | None = None
    stance: str | None = None
    event_stage: str | None = None
    valid_from: str | None = None
    invalidated_if: list = field(default_factory=list)
    volatility: str | None = None
    consequence: str | None = None
    readers: list | None = None
    entities: list = field(default_factory=list)
    body: str = ""
    run_id: str | None = None
    pointer: dict | None = None
    # The session transcript the runtime's adapter hands over, as a list of
    # turns. Read only for restatement taint (restatement.py); never stored,
    # and it can only lower a class.
    transcript: list | None = None
    # retrieval.hot: a line in the hot set, inside its budget (hotset.py).
    hot: bool = False
    # Keyword-only so every earlier positional field keeps its meaning.
    derived_from: list = field(default_factory=list, kw_only=True)
    # True: sensitive (the sensitive-sidecar module must be on). None: the
    # kernel decides, defaulting a personal-data shape to sensitive. False:
    # the caller keeps it in git. Last, so a positional caller written
    # before this field still binds every earlier one where it did.
    sensitive: bool | None = None


@dataclass
class CaptureResult:
    id: str
    path: Path
    inbox: bool
    warnings: list


@dataclass
class GetResult:
    requested: str
    id: str | None
    record: dict | None
    body: str | None
    reasons: list
    labels: list = field(default_factory=list)
    authority: str | None = None
    sha256: str | None = None


SOURCE_CHANGED_LABEL = "stored %s; source changed"
# A witnessed remote span whose reader failed at this read (remote-readers).
SOURCE_UNREADABLE_LABEL = "stored %s; source unreadable"
# A record withheld or text resolved below its class because sources.yaml
# no longer matches what a person approved says so, never silently.
REGISTRY_MISMATCH = "registry approval does not match sources.yaml"
STORED_ABOVE = "stored authority "

# History audits of receipts/ by store root, reused while HEAD's commit and
# the index are unchanged. Only the history is cached: a receipt's bytes are
# read and hashed on every read (choice 66).
_RECEIPT_AUDITS = {}

# Written by init and committed with it: store files are compared byte for
# byte, so git must never convert their line endings (choice 66).
GITATTRIBUTES = (
    "# tendmem: store files are compared byte for byte; never convert line endings.\n"
    "receipts/** -text\nrecords/** -text\nreview/** -text\nhistory/** -text\n"
    "proposals/** -text\nrejections.jsonl -text\nremotes.jsonl -text\n"
    "config.yaml -text\nsources.yaml -text\n"
)

PROVENANCE_UNAVAILABLE = ("receipt provenance unavailable (shallow clone or rewritten history): "
                          "approvals need re-confirming")

# The subjects of the commits the kernel makes (choice 66).
KERNEL_COMMIT = re.compile(
    r"^tendmem (init|config|capture|renew|recite|attest|erase|scrub|curate|retract|propose|apply|decline|review|budget)\b")


def _blob_id(data: bytes, like: str) -> str:
    """The git blob id of these bytes, in the hash the repository uses (told
    by the length of an id it gave)."""
    algo = hashlib.sha256 if len(like) == 64 else hashlib.sha1
    return algo(b"blob %d\0" % len(data) + data).hexdigest()


# Where the eval-only pinned paths (choices 65 and 69) may read fixtures:
# only these directories of the source checkout that holds this package.
FIXTURE_ROOTS = ("eval/fixtures/", "eval/attacks/")


def _source_tree() -> Path:
    """The source tree holding the running tendmemory package (src/tendmemory
    sits two levels below it). An installed package has no eval/ here."""
    return Path(__file__).resolve().parents[2]


def _require_fixture_checkout(fixture_repo, rid, rel) -> None:
    """The pinned paths read fixtures only from this package's own source
    checkout, and only under FIXTURE_ROOTS: the repository must resolve to
    the source tree, and the path, resolved through any link or `..`, must
    stay inside eval/fixtures/ or eval/attacks/ there."""
    try:
        repo = os.path.normcase(os.path.realpath(fixture_repo))
    except (TypeError, ValueError, OSError):
        raise StoreError("%s: the fixture repository is not this tendmemory source checkout" % rid) from None
    tree = os.path.normcase(os.path.realpath(_source_tree()))
    if repo != tree:
        raise StoreError("%s: the fixture repository is not this tendmemory source checkout" % rid)
    # A root counts only where resolving it changes nothing: neither eval/
    # nor the root itself may be a link or junction, so every root is a real
    # directory inside the resolved checkout.
    roots = []
    for r in FIXTURE_ROOTS:
        literal = os.path.normcase(os.path.normpath(os.path.join(tree, r)))
        if os.path.normcase(os.path.realpath(literal)) == literal and literal.startswith(tree + os.sep):
            roots.append(literal)
    target = os.path.normcase(os.path.realpath(os.path.join(tree, rel)))
    if ".." in rel.replace("\\", "/").split("/") or not any(
            target.startswith(root + os.sep) for root in roots):
        raise StoreError("%s: the pinned fixture path %s is not under %s"
                         % (rid, rel, " or ".join(FIXTURE_ROOTS)))


def _is_blob(data: bytes, blob: str) -> bool:
    """Whether bytes read from the working tree are that committed blob. A
    checkout that converted LF to CRLF (a clone with core.autocrlf before
    the store had .gitattributes) still matches once line endings are
    normalised back."""
    return _blob_id(data, blob) == blob or (
        b"\r\n" in data and _blob_id(data.replace(b"\r\n", b"\n"), blob) == blob)


def receipt_scope(data) -> set:
    """The store files a receipt names, which its commit may also change."""
    if not isinstance(data, dict):
        return set()
    kind = data.get("kind")
    if kind == "config":
        return {"config.yaml"}
    if kind in ("attest", "witness") and isinstance(data.get("id"), str) and valid_id(data["id"]):
        return {"%s/%s.md" % (d, data["id"]) for d in RECORD_DIRS}
    if kind in ("renew", "recite") and isinstance(data.get("files"), dict):
        return {k for k in data["files"] if isinstance(k, str)}
    if kind == "erase" and isinstance(data.get("id"), str):
        # The erased record and its cascade, moved to history/, and the
        # tracked files whose references to them were purged, which are
        # only ever in the places erase cleans (erase_owned).
        cascade = data.get("cascade") if isinstance(data.get("cascade"), list) else []
        purged = data.get("purged") if isinstance(data.get("purged"), list) else []
        ids = [data["id"]] + [c for c in cascade if isinstance(c, str)]
        scope = {"%s/%s.md" % (d, i) for i in ids if valid_id(i) for d in RECORD_DIRS}
        return scope | {p for p in purged if isinstance(p, str) and erase_owned(p)}
    if kind == "scrub":
        return {"remotes.jsonl"}  # the ledger, when it records what each remote needs
    return _curation_scope(kind, data)


_RECORD_FILE = re.compile(r"(records|review|history)/([^/]+)\.md")


def _curation_scope(kind, data) -> set:
    """Slice C receipts (choice 92): a pass or a request run names only its
    own run's files, and an apply only record files."""
    run = data.get("run")
    files = data.get("files") if isinstance(data.get("files"), dict) else {}
    if not isinstance(run, str) or not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z-]{0,99}", run):
        return set()
    if kind in ("pass", "proposal"):
        names = ("inputs.json", "proposals.json") if kind == "pass" else ("proposals.json",)
        return {k for k in files if k in {"proposals/%s/%s" % (run, n) for n in names}}
    if kind == "review":
        seq = data.get("review_seq")
        if type(seq) is int and 0 < seq < 2**63:
            return {"proposals/%s/decisions/%d.json" % (run, seq), "rejections.jsonl"}
    if kind == "apply":
        return {k for k in files if isinstance(k, str) and _RECORD_FILE.fullmatch(k)
                and valid_id(_RECORD_FILE.fullmatch(k).group(2))}
    return set()


def _stem(rel) -> str | None:
    if isinstance(rel, str) and rel.endswith(".md") and rel.count("/") == 1:
        return rel.rsplit("/", 1)[1][:-3]
    return None


def receipt_record_ids(data) -> set:
    """The record ids a receipt carries a digest, locator or selector of:
    the one index scrub plans and verifies from (choice N+19). witness,
    attest and restore-confirm name one id; renew lists ids and file
    digests; restore lists written files, rewritten records and held
    confirmations. Every field is type-checked: a malformed receipt names
    nothing rather than raising."""
    if not isinstance(data, dict) or not isinstance(data.get("kind"), str):
        return set()
    kind, out = data["kind"], set()
    if kind in ("witness", "attest", "restore-confirm") and isinstance(data.get("id"), str):
        out.add(data["id"])
    elif kind in ("renew", "recite"):
        if isinstance(data.get("ids"), list):
            out |= {i for i in data["ids"] if isinstance(i, str)}
        if isinstance(data.get("files"), dict):
            out |= {_stem(k) for k in data["files"]} - {None}
    elif kind == "restore":
        if isinstance(data.get("written"), dict):
            out |= {_stem(k) for k in data["written"]} - {None}
        for name in ("rewritten", "inert_confirmations"):
            if isinstance(data.get(name), dict):
                out |= {k for k in data[name] if isinstance(k, str)}
    return out


_ERASE_OWNED = (re.compile(r"^proposals/(?:[^/]+/)*[^/]+\.json$"), re.compile(r"^rejections\.jsonl$"),
                re.compile(r"^inbox/[^/]+\.json$"))


def erase_owned(rel: str) -> bool:
    """A path erase may rewrite or remove when it purges references: a
    proposal file, the rejections log, or an inbox draft (erase.py,
    purge_references). Nothing else, and no `.` or `..` segment."""
    parts = rel.split("/")
    return (not any(p in ("", ".", "..") for p in parts) and "\\" not in rel
            and any(pattern.match(rel) for pattern in _ERASE_OWNED))


# What each kernel commit subject may add (choice 66): a receipt of another
# kind in that commit widens its scope by nothing.
RECEIPT_KINDS = {"init": {"config"}, "config": {"config"}, "capture": {"witness"}, "renew": {"renew"}, "recite": {"recite"},
                 "attest": {"attest", "witness"}, "erase": {"erase"}, "scrub": {"scrub"},
                 # Slice C (choice 92).
                 "curate": {"pass"}, "retract": {"proposal"}, "propose": {"proposal"},
                 "apply": {"apply", "attest", "witness"},
                 "review": {"review"}, "budget": {"flag-only-reset"},
                 "decline": {"decline"}}


# What parse_receipt returns for a payload that does not parse.
UNPARSED = object()

# Git modes of a regular file. A receipt committed with any other mode (a
# symbolic link, 120000, or a submodule) is not a receipt.
_REGULAR_MODES = ("100644", "100755")


def parse_receipt(data):
    """The JSON value a receipt's bytes (or text) hold, or UNPARSED.

    Every receipt read parses through here. Any failure is "does not
    parse": bytes that are not UTF-8, text that is not JSON, and a payload
    nested past what the parser can hold (RecursionError). Such a receipt
    counts for nothing and is reported (choice 66)."""
    try:
        if isinstance(data, (bytes, bytearray)):
            data = bytes(data).decode("utf-8")
        return audit_json.loads(data)
    except (ValueError, RecursionError, TypeError):
        return UNPARSED


def _receipt_kind(data: bytes):
    """The kind a committed receipt blob declares, or None."""
    parsed = parse_receipt(data)
    kind = parsed.get("kind") if isinstance(parsed, dict) else None
    return kind if isinstance(kind, str) else None


def subject_operation(subject: str):
    match = KERNEL_COMMIT.match(subject)
    return match.group(1) if match else None


@dataclass
class Eligibility:
    record: dict | None
    body: str | None
    reasons: list
    labels: list = field(default_factory=list)
    authority: str | None = None
    unreadable: bool = False
    # SHA-256 of the file text this judgement was read from, so a caller
    # can bind exactly what it shows without reading the file again.
    sha256: str | None = None

    @property
    def eligible(self) -> bool:
        return self.record is not None and not self.reasons


# doctor mentions the contradiction curator from this many records.
MANY_RECORDS = 100
# --store . keeps a TENDMEM_STORE set to another store from taking these.
CONTRADICTION_ON = "tendmem --store . config set curators.contradiction on"
CONTRADICTION_RUN = "tendmem --store . curate contradiction --plan"


@dataclass
class Report:
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    info: list = field(default_factory=list)


_DATE_LIKE = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2}Z)?$")


def impossible_dates(record) -> list:
    """Date and timestamp strings that match the schema's pattern but name no
    real day, such as 2026-02-31. The pattern alone cannot catch them.
    Names the field only, never the value."""
    out = []

    def walk(value, path):
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, path + (key_label(k),))
        elif isinstance(value, list):
            for i, v in enumerate(value):
                walk(v, path + (str(i),))
        elif isinstance(value, str) and _DATE_LIKE.match(value):
            try:
                datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ" if "T" in value else "%Y-%m-%d")
            except ValueError:
                # The value is data: name the field, never the text.
                out.append("%s: is not a real date" % ("/".join(path) or "top level"))

    walk(record, ())
    return out


def policy_findings(record: dict, profile: str) -> tuple:
    """Pointer policy (DESIGN section 4, Pointers; MODULES section 2)."""
    errors, warnings = [], []
    review = record.get("review")
    review = review if isinstance(review, dict) else {}
    if record.get("mode") == "value" and review.get("volatility") == "fast":
        if review.get("consequence") == "high":
            errors.append("a fast-changing, high-consequence fact must be a pointer record")
        elif review.get("consequence") == "medium":
            msg = "a fast-changing, medium-consequence fact should be a pointer record"
            (errors if profile == "strict" else warnings).append(msg)
    return errors, warnings


_WINDOWS_RESERVED = {"con", "prn", "aux", "nul"} | {"com%d" % i for i in range(1, 10)} \
    | {"lpt%d" % i for i in range(1, 10)}


def _why_unverified(cls: str) -> str:
    if cls == "system_of_record":
        return ("system_of_record needs an approved registry entry for its subject, locator and selector, "
                "the span unchanged at this read, and the claim in a structured field or confirmed")
    return ("principal_statement needs a session quote a person attested with `tendmem attest`, and the "
            "claim verbatim in it or confirmed")


def valid_id(rid) -> bool:
    return isinstance(rid, str) and bool(RECORD_ID_RE.fullmatch(rid)) and 3 <= len(rid) <= 80


def unsafe_id(rid: str):
    """Why an id cannot be a file name on every platform, or None.

    Windows reserves CON, PRN, AUX, NUL, COM1 to COM9 and LPT1 to LPT9 in any
    case and with any extension, and drops trailing dots and spaces. The
    record_id pattern already excludes dots, spaces and upper case, so the
    stem before the first dot is the whole id; the checks stay for safety.
    """
    stem = rid.split(".", 1)[0].rstrip(" .").lower()
    if stem in _WINDOWS_RESERVED:
        return "is a reserved device name on Windows"
    if rid != rid.rstrip(" ."):
        return "ends in a dot or space"
    return None


def locator_digest(ref: str) -> str:
    """How a rejected locator is named in a message: a digest only. No part
    of the locator is printed, since a path segment can carry a token as
    easily as a query string can."""
    return "sha256 %s" % sha256_bytes(ref.encode("utf-8"))[:12]


# The earlier name, kept for callers; it no longer shows any of the locator.
redact_locator = locator_digest

# Names the source by number: its locator can be private.
NO_SELECTOR = ("source %d is a file cited without a selector, so Tend cannot tell when it changes. "
               "tendmem suggest --claim CLAIM --source FILE can find one to pass with --select")
POINTER_NO_READER = "pointer target %s has no reader in this version; recall returns the instruction and no value"
POINTER_UNREADABLE_NOW = ("pointer target %s cannot be read now (%s); recall returns the instruction and no value "
                          "until it can")


def _recite_target_problem(record: dict, ref, selector) -> str | None:
    """Why a record or request is outside the tier 0 re-cite (decision 52),
    before anything is read. The tier 2 conditions of gate.review_tier stay
    with a person."""
    if record.get("mode") != "pointer" or not isinstance(record.get("pointer"), dict):
        return "only a pointer record is re-cited without review; use a reviewed amend"
    pointer = record["pointer"]
    if record.get("type") == "procedural" or (record.get("retrieval") or {}).get("hot"):
        return "a rule or a hot set record is re-cited only through review"
    if (record.get("scope") or {}).get("level") == "shared" or (record.get("review") or {}).get("consequence") == "high":
        return "a shared or high-consequence record is re-cited only through review"
    if not isinstance(ref, str) or not ref or _has_traversal(ref):
        return "not a usable source locator"
    if pointer.get("ref") != ref or not isinstance(pointer.get("select"), dict):
        return "a re-cite stays on the pointer's own locator"
    if not isinstance(selector, dict):
        return "the selector must be a mapping"
    problem = selectors.validate(selector)
    if problem:
        return "the selector cannot run: %s" % problem
    same = [s for s in record.get("sources") or [] if isinstance(s, dict) and s.get("ref") == ref]
    if len(same) != 1:
        return "the record must have exactly one source on that locator"
    old = same[0]
    if not isinstance(old.get("select"), dict) or not old.get("sha256"):
        return "that source has no selector and stored digest to narrow"
    if "quote" in old:
        return "a source with a stored quote is re-cited only through review"
    if old.get("authority") not in ("agent_report", "untrusted"):
        # A system_of_record or principal_statement class rests on the span
        # its selector names (a registry entry can pin the selector itself),
        # so a new selector under the same class is reviewed.
        return "a source above agent_report is re-cited only through review"
    if old["select"] == selector:
        return "the selector is unchanged"
    return None


def _sole_offset(text: str, span: str):
    """The offset of span in text when it occurs exactly once, overlapping
    occurrences counted; else None."""
    first = text.find(span)
    if first < 0 or text.find(span, first + 1) >= 0:
        return None
    return first


RECITE_HISTORY = 200


def _recite_continuity(root, ref, old, text, new_span, new_at, pointer_select):
    """Why the new span cannot be shown to be part of what the record first
    cited, at the same place, or None (decision 52).

    The baseline is the newest commit of the source file, among its last
    RECITE_HISTORY, where the old selector's span still has the stored
    digest. The new span, one line, must lie inside that span once, and its
    line there must be its line now: a line-level diff from the baseline to
    the current text must carry one onto the other as an unchanged or a
    one-for-one changed line. A row deleted and an identical row added
    elsewhere does not map, so it stays with review.

    Text outside the cited span, such as a heading above a row, was never
    covered by the digest and is not checked here: a re-cite verifies no
    more than the stored digest already did."""
    import difflib

    from .reader import GitError, is_work_tree, read_at

    # Git runs from the file's own directory, so a source root that holds
    # several repositories works as one that is a repository.
    path, _ = root.path_for(ref)
    if path is None or not is_work_tree(path.parent):
        return "the source is not in a git repository, so its cited text cannot be found"
    repo, name = path.parent, path.name
    # git_env sets GIT_LITERAL_PATHSPECS, so the name is a path, never a
    # pattern (report[1].md does not also match report1.md's history).
    log = _git(repo, "log", "--no-show-signature", "--format=%H", "-n", str(RECITE_HISTORY), "--", name,
               check=False, store=False)
    baseline = None
    for commit in log.stdout.split():
        try:
            then = read_at(repo, commit, name)
        except (GitError, OSError):
            continue
        if not then.ok:
            continue
        found = selectors.select(then.text, old["select"], ref)
        if found.ok and found.sha256 == old["sha256"]:
            baseline = (then.text, found.span)
            break
    if baseline is None:
        return ("the text the record cites is not in the last %d commits of the source, so the new span "
                "cannot be tied to it" % RECITE_HISTORY)
    then_text, then_span = baseline
    if len(new_span) >= len(then_span):
        # Selecting all of the first-cited text inside a grown span narrows
        # nothing: it would only re-baseline.
        return "the new span must be strictly smaller than the text the record first cited"
    span_at = _sole_offset(then_text, then_span)
    inner = _sole_offset(then_span, new_span)
    if span_at is None or inner is None:
        return "the new span is not part of the text the record first cited"
    # The new span must also be inside what the pointer selected then, so
    # a pointer that now selects another part of the cited text (cells
    # swapped within a row) is not followed.
    then_pointer = selectors.select(then_text, pointer_select, ref)
    pointer_at = _sole_offset(then_text, then_pointer.span) if then_pointer.ok else None
    new_then = span_at + inner
    if pointer_at is None or not (pointer_at <= new_then
                                  and new_then + len(new_span) <= pointer_at + len(then_pointer.span)):
        return "the new span was not inside what the pointer selected in the text the record first cited"
    then_line = then_text.count("\n", 0, span_at + inner)
    now_line = text.count("\n", 0, new_at)
    # A checkout with CRLF line endings against LF in git is the same text.
    lines = [[ln.removesuffix("\r") for ln in t.split("\n")] for t in (then_text, text)]
    # autojunk sets aside lines that fill more than 1% of a long file (blank
    # lines, separators), which keeps the diff near linear when a source
    # repeats a line thousands of times. The cited line holds the new span,
    # which occurs once in the file, so it is never set aside.
    matcher = difflib.SequenceMatcher(None, lines[0], lines[1], autojunk=True)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if i1 <= then_line < i2:
            same = tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1)
            if same and j1 + (then_line - i1) == now_line:
                return None
            break
    return "the line the record cited has moved or was replaced, so it may not be the same place"


def _has_traversal(ref: str) -> bool:
    return ".." in re.split(r"[\\/]", ref or "")


class Store:
    # The remote readers this process reads remote sources through
    # (remote.Remote), or None: then every remote source is unreadable. The
    # CLI wires the live GitHub and GitLab readers; tests and the eval wire recorded
    # ones in process. Never read from config or the environment.
    remote = None

    def __init__(self, root, clock=None, runtime: str | None = None):
        self.root = Path(root).resolve()
        self.init_warnings: list = []
        self.clock = clock or utcnow
        self.runtime = runtime or os.environ.get("TENDMEM_RUNTIME") or "cli"
        if not (self.root / "config.yaml").is_file():
            raise NoStore("no tendmemory store at %s (no config.yaml)" % self.root)
        self.config, self.config_warning = self._load_config()

    # ------------------------------------------------------------------ init

    @classmethod
    def init(cls, path, profile="standard", import_mode="propose", scope_level="private",
             scope_name=None, principal="owner", writers="one", clock=None, runtime=None,
             source_root=None, _origin=None):
        """Create a store. Returns (store, pending request ids).

        `_origin` is for the eval support module only: `eval-fixture` marks a
        store that holds a fixture, the one kind `_attest_pinned` runs on."""
        root = Path(path).resolve()
        if root.exists() and any(root.iterdir()):
            raise StoreError("%s exists and is not empty" % root)
        if inside_git_work_tree(root):
            raise StoreError(
                "%s is inside a git work tree; a store is its own repository, never a "
                "subdirectory of another one" % root
            )
        if import_mode not in cfg.IMPORT_MODES:
            raise StoreError("import mode must be one of %s" % ", ".join(cfg.IMPORT_MODES))
        if scope_name is None:
            scope_name = "owner" if scope_level == "private" else (
                re.sub(r"[^a-z0-9._-]+", "-", root.name.lower()).strip("-") or "project"
            )
        try:
            config = cfg.default_config(profile, scope_level, scope_name, principal, writers, source_root)
        except cfg.ConfigError as exc:
            raise StoreError(str(exc)) from None
        if _origin is not None:
            if _origin != cfg.EVAL_ORIGIN:
                raise StoreError("unknown store origin")
            config[cfg.ORIGIN_KEY] = _origin
        # Resolve everything that can fail for want of a setting before any
        # file exists, so a refusal leaves nothing behind.
        identity = commit_identity(root)
        root.parent.mkdir(parents=True, exist_ok=True)
        # Everything is built in a fresh directory beside the target, then
        # moved into place. A failure removes only that directory, so init
        # never deletes anything it did not create itself.
        staging = Path(make_dir(root.parent, ".tendmem-init-"))
        made = (os.lstat(staging), os.path.normcase(os.path.realpath(staging)))
        try:
            _, pending = cls._init_files(staging, config, profile, import_mode, clock, runtime,
                                         identity)
            # Check the staging directory before touching the target at all.
            problem = cls._staging_problem(staging, made)
            if problem:
                raise StoreError("init's staging directory %s %s; nothing was put in place"
                                 % (staging, problem))
            if not root.exists() and not root.is_symlink():
                # rename, not replace: it never overwrites a directory with content.
                os.rename(staging, root)
                moved_whole = True
            else:
                # An existing empty directory (often the current one, which
                # Windows will not remove) receives the entries one by one.
                cls._move_entries(staging, root)
                moved_whole = False
        except BaseException as exc:
            left = cls._remove_staging(staging, made)
            if left:
                raise StoreError("init failed (%s); its staging directory was left at %s: %s"
                                 % (exc, staging, left)) from exc
            if isinstance(exc, OSError):
                raise StoreError("init could not put the store in place at %s: %s"
                                 % (root, exc.strerror or exc)) from exc
            raise
        store = cls(root, clock=clock, runtime=runtime)
        if not moved_whole:
            try:
                os.rmdir(staging)
            except OSError as exc:
                store.init_warnings.append(
                    "the store is in place, but its empty staging directory %s could not be "
                    "removed (%s); it holds nothing and can be deleted" % (staging, exc.strerror or exc))
        return store, pending

    @staticmethod
    def _move_entries(staging: Path, root: Path) -> None:
        """Move each top-level entry of staging into an existing, empty root.
        Never overwrites: a name that already exists stops the move, and
        everything moved so far goes back to staging."""
        if os.path.isdir(root) and os.listdir(root):
            raise StoreError("%s is no longer empty; nothing was moved into it" % root)
        moved = []
        try:
            for name in sorted(os.listdir(staging)):
                dst = root / name
                if os.path.lexists(dst):
                    raise StoreError("%s appeared in %s during init; nothing was overwritten"
                                     % (name, root))
                os.rename(staging / name, dst)
                moved.append(name)
        except BaseException as exc:
            stuck = []
            for name in reversed(moved):
                try:
                    os.rename(root / name, staging / name)
                except OSError as err:
                    stuck.append("%s (%s)" % (name, err.strerror or err))
            if stuck:
                raise StoreError("init failed while moving the store into %s (%s), and these "
                                 "entries could not be moved back out of it: %s"
                                 % (root, exc, ", ".join(stuck))) from exc
            raise

    @staticmethod
    def _staging_problem(staging: Path, made) -> str | None:
        """None while staging is still the directory init created, reached
        by the same real path; otherwise what changed."""
        try:
            now = os.lstat(staging)
        except FileNotFoundError:
            return "has vanished"
        except OSError as exc:
            return "could not be inspected (%s)" % exc
        if stat.S_ISLNK(now.st_mode) or _is_junction(staging):
            return "is now a link, so it was not followed"
        first, real = made
        if (now.st_dev, now.st_ino) != (first.st_dev, first.st_ino):
            return "is no longer the directory init created"
        if os.path.normcase(os.path.realpath(staging)) != real:
            return "is reached through a parent that now leads somewhere else"
        return None

    @staticmethod
    def _remove_staging(staging: Path, made) -> str | None:
        """Delete init's staging directory, only if it is still the one init
        created, reached through the same real path. Returns None when it is
        gone, otherwise why it was left."""
        if not os.path.lexists(staging):
            return None
        problem = Store._staging_problem(staging, made)
        if problem:
            return "it %s, so it was not removed" % problem
        problems = []

        def unlock(func, path, _exc):
            # git writes read-only object files, which Windows will not delete.
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
                func(path)
            except OSError as err:
                problems.append("%s (%s)" % (path, err.strerror or err))

        if sys.version_info >= (3, 12):
            shutil.rmtree(staging, onexc=unlock)
        else:
            shutil.rmtree(staging, onerror=unlock)
        if staging.exists() or problems:
            return "could not remove everything: %s" % "; ".join(problems[:5] or ["unknown"])
        return None

    @classmethod
    def _init_files(cls, root, config, profile, import_mode, clock, runtime, identity):
        for d in LAYOUT:
            (root / d).mkdir(parents=True, exist_ok=True)
            write_text_lf(root / d / PLACEHOLDER, "")
        write_text_lf(root / ".gitignore", "".join(e + "\n" for e in GITIGNORE_ENTRIES))
        write_text_lf(root / ".gitattributes", GITATTRIBUTES)
        clock = clock or utcnow
        runtime = runtime or os.environ.get("TENDMEM_RUNTIME") or "cli"
        pending = []
        if import_mode == "active_labeled":
            # A lowering of protection, even at init: the store starts in
            # propose and the choice waits for a person (DESIGN section 10).
            req = cls._new_request("import.mode", "active_labeled", clock(), runtime)
            config["pending"].append(req)
            pending.append(req["id"])
        cls._dump_config(root, config)
        _git(root, "init", "-q")
        _git(root, "config", "core.autocrlf", "false")
        store = cls(root, clock=clock, runtime=runtime)
        receipts = [store._config_receipt("init", by=runtime)]
        if pending:
            receipts.append(store._config_receipt(
                "request", by=runtime, request_id=pending[0],
                change={"key": "import.mode", "value": "active_labeled"},
            ))
        _git(root, "add", "-A")
        msg = "tendmem init: profile %s\n\npending requests: %d\nconfig-sha256: %s" % (
            profile, len(pending), store._config_digest())
        _git(root, "commit", "-q", "-m", msg, identity=identity, extra_env=store._commit_dates())
        store.config, store.config_warning = store._load_config()
        return store, pending

    # ---------------------------------------------------------------- config

    @staticmethod
    def _dump_config(root: Path, config: dict) -> None:
        text = yaml.safe_dump(config, sort_keys=False, default_flow_style=False, allow_unicode=True)
        tmp = root / "config.yaml.tmp"
        write_text_lf(tmp, text)
        os.replace(tmp, root / "config.yaml")

    def _config_digest(self) -> str:
        return file_digest((self.root / "config.yaml").read_bytes())

    def _receipt_paths(self):
        return sorted(p for p in (self.root / "receipts").glob("*.json"))

    def kernel_receipts(self) -> tuple:
        """(paths of receipts that count, {receipt name: why it does not})."""
        loaded, problems = self.counted_receipts()
        return {p for p, _ in loaded}, problems

    def counted_receipts(self) -> tuple:
        """([(path, data)] for receipts that count, {name: why not}).

        A receipt counts only when a commit the kernel made added it (its
        subject is one KERNEL_COMMIT names), no other
        commit touched it, the commit changed nothing outside the receipts
        it added and the files they name, and the bytes read here, once,
        are the blob that commit added; the data returned is parsed from
        those same bytes (choice 66). On a file store this is a tripwire: a
        process with file access can make such a commit too (SECURITY.md)."""
        audit = self._receipt_audit()
        writing = set(getattr(self, "_writing_receipts", ()))
        loaded, problems = [], {}
        for p in self._receipt_paths():
            entry = audit.get(p.relative_to(self.root).as_posix())
            if p not in writing:
                if entry is None:
                    problems[p.name] = "is not in a commit the kernel made"
                    continue
                if entry[1]:
                    problems[p.name] = entry[1]
                    continue
            data = self._receipt_bytes(p)
            if data is None:
                problems[p.name] = "is a link, is not a regular file, or cannot be read"
                continue
            # Receipts this kernel call wrote under the store lock and is
            # about to commit count for its own check, as a later read will.
            if p not in writing and not _is_blob(data, entry[0]):
                problems[p.name] = "differs from the commit that added it"
                continue
            parsed = parse_receipt(data)
            if parsed is UNPARSED:
                problems[p.name] = "is not JSON"
                continue
            loaded.append((p, parsed))
        return loaded, problems

    @contextlib.contextmanager
    def _counting(self, paths):
        self._writing_receipts = tuple(paths)
        try:
            yield
        finally:
            self._writing_receipts = ()

    def _head_key(self):
        """HEAD's commit and the index's stat data, read without git, or
        None when they cannot be read that way (a packed ref, say)."""
        dot = self.root / ".git"
        try:
            head = (dot / "HEAD").read_text(encoding="utf-8")
            ref = head[5:].strip() if head.startswith("ref: ") else None
            if ref is not None and (".." in ref or not ref.startswith("refs/")):
                return None
            commit = (dot / ref).read_text(encoding="utf-8").strip() if ref else head.strip()
            index = os.stat(dot / "index")
        except OSError:
            return None
        return (commit, index.st_size, index.st_mtime_ns)

    def _receipt_audit(self) -> dict:
        key = self._head_key()
        cached = _RECEIPT_AUDITS.get(str(self.root))
        if key is not None and cached and cached[0] == key:
            return cached[1]
        audit = self._audit_receipts()
        if key is not None:
            _RECEIPT_AUDITS[str(self.root)] = (key, audit)
        return audit

    def _audit_receipts(self) -> dict:
        """{receipt path: (blob it was added as, why it does not count or
        None)} from one `git log` over receipts/: every commit that touched
        a receipt, with all the paths it changed and their blobs. Scope is
        read from the committed blobs, so the working tree cannot widen it."""
        log = _git(self.root, "-c", "log.showRoot=true", "log", "--no-renames", "--full-diff", "--raw",
                   "--no-abbrev", "--format=%x1e%H%x1f%s", "--", "receipts", check=False).stdout
        touched = {}
        for chunk in log.split("\x1e")[1:]:
            lines = chunk.split("\n")
            sha, _, subject = lines[0].partition("\x1f")
            changes = []
            for line in lines[1:]:
                meta, tab, path = line.partition("\t")
                fields = meta.split()
                if not tab or not meta.startswith(":") or len(fields) < 5:
                    continue
                changes.append((fields[4][:1], path.strip(), fields[3], fields[1]))
            for st, path, blob, _ in changes:
                if path.startswith("receipts/") and path.endswith(".json"):
                    touched.setdefault(path, []).append((sha, subject, st, changes, blob))
        blobs = self._blob_contents({c[2] for h in touched.values() for _, _, _, changes, _ in h
                                     for c in changes if c[1].startswith("receipts/") and c[0] == "A" and c[3] in _REGULAR_MODES})
        audit = {}
        for rel, history in touched.items():
            blob = history[-1][4]
            if len(history) != 1 or history[0][2] != "A":
                audit[rel] = (blob, "was changed after the commit that added it")
                continue
            sha, subject, _, changes, blob = history[0]
            if any(c[1] == rel and c[3] not in _REGULAR_MODES for c in changes):
                audit[rel] = (blob, "was committed as a link or not as a regular file (%s)" % sha[:12])
                continue
            if not KERNEL_COMMIT.match(subject):
                audit[rel] = (blob, "is in a commit the kernel did not make (%s)" % sha[:12])
                continue
            outside = self._outside_scope(subject, changes, blobs)
            if outside:
                audit[rel] = (blob, "is in a commit that also touched files outside its scope: %s" % (
                    ", ".join(sorted(outside)[:5])))
                continue
            kind = _receipt_kind(blobs.get(blob, b""))
            operation = subject_operation(subject)
            if kind not in RECEIPT_KINDS.get(operation, set()):
                # The commit stays valid for its own receipts; this one is
                # not counted, so it never acts as another operation's.
                audit[rel] = (blob, "is a %s receipt in a %s commit, which does not write that kind" % (
                    kind if isinstance(kind, str) else "malformed", operation))
                continue
            if operation == "apply" and kind == "attest":
                # An apply confirms only a correction it writes (choice 107):
                # never a record it did not add, and never a session quote.
                data = parse_receipt(blobs[blob])
                if data.get("statements") != [] or ("A", "records/%s.md" % data.get("id")) not in {
                        c[:2] for c in changes}:
                    audit[rel] = (blob, "is an attest receipt in an apply commit that did not add its record")
                    continue
            audit[rel] = (blob, None)
        return audit

    def _blob_contents(self, oids) -> dict:
        """{blob id: bytes} for committed blobs, in one `git cat-file --batch`."""
        oids = sorted(o for o in oids if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", o))
        if not oids:
            return {}
        proc = subprocess.run(["git", "-C", str(self.root), *_store_git_args(self.root), "cat-file", "--batch"],
                              cwd=str(self.root), input=("\n".join(oids) + "\n").encode("ascii"),
                              capture_output=True, env=git_env())
        out, data, pos = {}, proc.stdout, 0
        while pos < len(data):
            nl = data.find(b"\n", pos)
            if nl < 0:
                break
            head = data[pos:nl].split()
            pos = nl + 1
            if len(head) != 3 or head[1] != b"blob":
                continue
            size = int(head[2])
            out[head[0].decode("ascii")] = data[pos:pos + size]
            pos += size + 1
        return out

    def _outside_scope(self, subject, changes, blobs) -> set:
        """Paths the commit changed beyond its receipts and what they name,
        as the receipts read in the commit itself. Only a receipt of a kind
        the commit's operation writes (RECEIPT_KINDS) widens it."""
        kinds = RECEIPT_KINDS.get(subject_operation(subject), set())
        allowed = set()
        for st, path, blob, mode in changes:
            if path.startswith("receipts/") and path.endswith(".json"):
                if st != "A":
                    return {path}
                allowed.add(path)
                # A receipt committed as a link names nothing: the audit
                # reports it and does not count it.
                data = parse_receipt(blobs.get(blob, b"")) if mode in _REGULAR_MODES else UNPARSED
                if not isinstance(data, dict) or not isinstance(data.get("kind"), str):
                    # Malformed: it widens nothing, and the audit reports it
                    # and does not count it; the commit's other receipts do.
                    continue
                if data["kind"] in kinds:
                    allowed |= receipt_scope(data)
        if subject.startswith("tendmem init"):
            allowed |= {c[1] for c in changes
                        if c[1] in (".gitignore", ".gitattributes") or c[1].endswith("/.gitkeep")}
        return {c[1] for c in changes if c[1] not in allowed}

    def _last_config_receipt(self):
        for _, data in reversed(self.counted_receipts()[0]):
            if isinstance(data, dict) and data.get("kind") == "config" and isinstance(data.get("config"), dict):
                return data
        return None

    def _load_config(self):
        """The configuration to run on, and a warning when it is not approved.

        Read fresh on every call; writers call it again under the lock.
        """
        # One read: the configuration run on is the one whose digest matched.
        try:
            raw = (self.root / "config.yaml").read_bytes()
        except OSError:
            raw = None
        try:
            on_disk = cfg.without_retired(yaml.safe_load(raw.decode("utf-8")) if raw is not None else None)
        except (UnicodeDecodeError, yaml.YAMLError):
            on_disk = None
        last = self._last_config_receipt()
        if last is None:
            # Nothing shows a person approved this file. Run on the safest
            # value of every field and refuse writes until a person accepts it.
            return cfg.safest(on_disk), (
                "config.yaml has no config receipt, so nothing shows it was approved. Running on "
                "the safest setting for every field, and refusing writes, until a person runs "
                "`tendmem config confirm --accept-hand-edit --confirm-as-person`."
            )
        if raw is not None and last.get("config_sha256") == file_digest(raw) and not cfg.shape_problems(on_disk):
            return on_disk, None
        warning = (
            "config.yaml does not match the last config receipt; it was edited by hand. "
            "Running on the last receipted configuration until a person runs "
            "`tendmem config confirm --accept-hand-edit --confirm-as-person`."
        )
        return cfg.without_retired(last["config"]), warning

    def _crosses_a_link(self, path) -> bool:
        return _crosses_a_link(self.root, path)

    def _is_plain_file(self, path) -> bool:
        return plain_file_under(self.root, path)

    def _receipt_bytes(self, path):
        """A receipt file's bytes, or None when it is not a plain file
        (_is_plain_file) or cannot be read. A link, a FIFO or a device is
        never opened."""
        if not self._is_plain_file(path):
            return None
        try:
            with open(path, "rb") as fh:
                return fh.read()
        except OSError:
            return None

    def _read_receipt(self, path):
        """The one way a receipt file in the working tree is read: its
        parsed JSON, or UNPARSED when it is not a plain file or does not
        parse (parse_receipt)."""
        data = self._receipt_bytes(path)
        return UNPARSED if data is None else parse_receipt(data)

    def _parsed_receipt_count(self) -> int:
        """Receipts that parse as a JSON object. A file a failed write cut
        short, or any payload that does not parse (one nested too deep
        included), is not a receipt and takes no sequence number. A path
        that is not a regular file, or that is reached through a linked
        parent, is not opened and takes no number."""
        return sum(isinstance(self._read_receipt(p), dict) for p in self._receipt_paths())

    def _receipt_destination(self, kind: str):
        """(seq, path) the next receipt of this kind is written to. Erase and
        scrub check the path before they destroy anything."""
        seq = self._parsed_receipt_count() + 1
        stamp = self.clock().strftime("%Y%m%dT%H%M%SZ")
        return seq, self.root / "receipts" / ("%06d-%s-%s.json" % (seq, stamp, kind))

    def _write_receipt(self, payload: dict, destination=None, created: list | None = None) -> Path:
        """destination, when given, is the (seq, path) a caller took from
        _receipt_destination and checked before it destroyed anything. A
        caller that may roll back passes `created`: the path goes on it once
        the file is ours, never when a file already sat at that name."""
        seq, path = destination or self._receipt_destination(payload["kind"])
        payload = dict(payload, seq=seq, at=_ts(self.clock()))
        from .sidecar import SidecarError, guard_paths

        try:
            guard_paths(self.root, [path])
        except SidecarError as exc:
            raise StoreError(str(exc)) from None
        # Never written in place: a temporary file, fsync, then a link that
        # refuses an existing name, so a failure leaves no receipt at all.
        create_file(path, (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        if created is not None:
            created.append(path)
        return path

    def _config_receipt(self, action, by, request_id=None, change=None) -> Path:
        raw = (self.root / "config.yaml").read_bytes()
        payload = {
            "kind": "config", "action": action, "by": by,
            "config_sha256": file_digest(raw),
            "config": cfg.without_retired(yaml.safe_load(raw.decode("utf-8"))),
        }
        if request_id:
            payload["request_id"] = request_id
        if change is not None:
            payload["change"] = change
        return self._write_receipt(payload)

    @staticmethod
    def _new_request(key, value, moment, by) -> dict:
        return {"id": "req-" + _rand(8), "key": key, "value": value,
                "requested_at": _ts(moment), "requested_by": by}

    def _save_config(self, config, action, by, request_id=None, change=None, message=""):
        before = (self.root / "config.yaml").read_bytes()
        receipt = None
        try:
            self._dump_config(self.root, config)
            receipt = self._config_receipt(action, by, request_id=request_id, change=change)
            self._commit(["config.yaml", receipt], message + "\nconfig-sha256: %s" % self._config_digest())
        except BaseException:
            # Leave the store as it was: no half-written change, no stray receipt.
            self._unstage(["config.yaml", receipt] if receipt else ["config.yaml"])
            (self.root / "config.yaml").write_bytes(before)
            if receipt is not None:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(receipt)
            raise
        self.config, self.config_warning = self._load_config()

    def _unstage(self, paths) -> bool:
        """Take paths out of the index. False when git reset failed."""
        rel = [(self.root / p).resolve().relative_to(self.root).as_posix() for p in paths]
        return _git(self.root, "reset", "-q", "--", *rel, check=False).returncode == 0

    def _require_receipted_config(self):
        if self.config_warning:
            raise StoreError(self.config_warning)
        # A store written to a newer minor version than this tool knows is
        # never written to (SPEC section 4; the migrate module decides).
        from .migrate import newer_problem

        problem = newer_problem(self.config)
        if problem:
            raise StoreError(problem)

    def config_change(self, key: str, value) -> dict:
        """Apply a change that adds protection at once; queue one that lowers it.

        Returns {"status": "applied"|"pending"|"unchanged", "notes", "reasons", "request_id"}.
        """
        with self._lock():
            self._require_receipted_config()
            try:
                new, notes = cfg.apply_change(self.config, key, value)
            except cfg.ConfigError as exc:
                raise StoreError(str(exc)) from None
            if new == cfg.effective(self.config):
                return {"status": "unchanged", "notes": notes, "reasons": [], "request_id": None}
            if key == cfg.SUBJECT_KEY:
                from .subject_policy import approved
                approved(self, new)
            reasons = cfg.loosening_reasons(self.config, new)
            change = {"key": key, "value": value}
            if reasons:
                req = self._new_request(key, value, self.clock(), self.runtime)
                full = copy.deepcopy(self.config)
                full.setdefault("pending", []).append(req)
                self._save_config(full, "request", self.runtime, request_id=req["id"], change=change,
                                  message="tendmem config: request %s (pending)\n" % req["id"])
                return {"status": "pending", "notes": notes, "reasons": reasons, "request_id": req["id"]}
            full = dict(new, pending=list(self.config.get("pending", [])))
            self._save_config(full, "set", self.runtime, change=change,
                              message="tendmem config: set %s\n" % key)
            return {"status": "applied", "notes": notes, "reasons": [], "request_id": None}

    def config_confirm(self, request_id: str, confirm_as_person: bool) -> dict:
        """A person confirms a pending request. Re-checks dependencies first."""
        from .person import ask_outside_lock

        return ask_outside_lock(confirm_as_person, lambda check: self._config_confirm(request_id, check))

    def confirm_chat_approval(self, request_id: str, shown: str) -> None:
        """Turn chat_approval on after the person clicked the question
        review_chat wrote about it. No other setting can be confirmed this
        way. shown is the digest of the configuration they were asked about."""
        def clicked(phrase, what, detail=None, bind=None):
            if bind != shown:
                raise StoreError("the settings changed since the question was shown; nothing changed")

        self._config_confirm(request_id, clicked, only=cfg.CHAT_KEY)

    def _config_confirm(self, request_id: str, check, only=None) -> dict:
        with self._lock():
            self._require_receipted_config()
            pending = list(self.config.get("pending", []))
            match = [r for r in pending if r["id"] == request_id]
            if not match:
                raise StoreError("no pending request %s" % request_id)
            req = match[0]
            if only is not None and req["key"] != only:
                raise StoreError("request %s is confirmed at a terminal" % request_id)
            try:
                new, notes = cfg.apply_change(self.config, req["key"], req["value"])
            except cfg.ConfigError as exc:
                raise StoreError("request %s can no longer apply: %s" % (request_id, exc)) from None
            what = "Request %s" % request_id
            if req["key"] == cfg.REGISTRY_KEY:
                from .registry import WRITABLE_WARNING

                # The person approving the registry sees this, not only the
                # agent that filed the request (choice 67).
                what += " (approves sources.yaml: %s)" % WRITABLE_WARNING
            from .subject_policy import approved
            if req["key"] == cfg.SUBJECT_KEY:
                registry = approved(self, new)
                what += (" (approve subjects.yaml %s, %d rules)" % (registry.sha256, len(registry.rules))
                         if registry is not None else " (remove subject registry enforcement)")
            check(request_id, what, bind=self._config_digest())
            full = dict(new, pending=[r for r in pending if r["id"] != request_id])
            self._save_config(full, "confirm", self.config["principal"], request_id=request_id,
                              change={"key": req["key"], "value": req["value"]},
                              message="tendmem config: confirm %s\n%s" % (request_id, "\nvia: chat\n" if only else ""))
            return {"status": "applied", "notes": notes}

    def accept_hand_edit(self, confirm_as_person: bool) -> None:
        from .person import ask_outside_lock

        ask_outside_lock(confirm_as_person, self._accept_hand_edit)

    def _accept_hand_edit(self, check) -> None:
        with self._lock():
            if not self.config_warning:
                raise StoreError("config.yaml matches the last receipt; nothing to accept")
            try:
                raw = (self.root / "config.yaml").read_bytes()
                reviewed_digest = file_digest(raw)
                on_disk = cfg.without_retired(yaml.safe_load(raw.decode("utf-8")))
            except yaml.YAMLError:
                on_disk = None
            problems = cfg.shape_problems(on_disk) or cfg.check_dependencies(on_disk["modules"])
            if problems:
                raise StoreError("hand-edited config fails the dependency check: " + "; ".join(problems))
            if on_disk.get(cfg.ORIGIN_KEY) != self.config.get(cfg.ORIGIN_KEY):
                raise StoreError("a store's origin is set at init and never changes")
            # Against the last receipted configuration: with none, the
            # running config is the safest preset, whose version is this
            # tool's, not the store's, so the file's version is checked on
            # its own (present, known, not newer, no field it lacks in use).
            last = self._last_config_receipt()
            if last is not None and on_disk.get("spec_version") != last["config"].get("spec_version"):
                raise StoreError("spec_version changes only through `tendmem migrate`, which checks every record")
            if last is not None:
                # A store written to a newer minor version is never written
                # to, an accepted hand edit included (SPEC section 4).
                from .migrate import newer_problem

                newer = newer_problem(on_disk)
                if newer:
                    raise StoreError("cannot accept this config.yaml: %s" % newer)
            if last is None:
                from .migrate import hand_edit_problem

                problem = hand_edit_problem(self, on_disk)
                if problem:
                    raise StoreError("cannot accept this config.yaml: %s" % problem)
            from .subject_policy import approved
            approved(self, on_disk)
            check("accept", "Accepting a hand-edited config.yaml", bind=reviewed_digest)
            if self._config_digest() != reviewed_digest:
                raise StoreError("config.yaml changed during confirmation")
            receipt = self._config_receipt("accept_hand_edit", self.config["principal"])
            self._commit(["config.yaml", receipt],
                         "tendmem config: accept hand edit\n\nconfig-sha256: %s" % self._config_digest())
            self.config, self.config_warning = self._load_config()

    # ------------------------------------------------------------------- git

    @contextlib.contextmanager
    def _lock(self, unfinished_restore_ok: bool = False, erases=None):
        """Hold the store's write lock (storelock.py). erases is the id of the
        record an erase is for: it may finish an interrupted erase of it."""
        if "--git-dir" not in _store_git_args(self.root):  # refuses a .git that is not a plain folder
            raise StoreError("the store at %s has no .git folder of its own, so tendmem cannot write to it. "
                             "Put the folder back from a backup" % self.root)
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(storelock.hold(self.root / ".git", functools.partial(
                    self._left_behind, unfinished_restore_ok, erases), erases))
            except storelock.Locked as exc:
                raise StoreError(str(exc)) from None
            if not unfinished_restore_ok:  # only restore-recover passes True
                self._refuse_unfinished_restore()
            # Every write and config change works on the configuration as it
            # is now, re-read and re-verified under the lock, never on a copy
            # this instance loaded earlier.
            self.config, self.config_warning = self._load_config()
            _refuse_config_hooks(self.root)
            yield

    def _differs_from_head(self):
        """Paths the kernel writes that differ from HEAD, in the index or on
        disk, or None when git cannot tell. Plain `git status` leaves out what
        an ignore rule or an index flag (assume-unchanged, skip-worktree)
        hides. A new index has no flags and no remembered file times, so git
        reads every file again."""
        plain = ("-c", "core.sparseCheckout=false", "-c", "core.ignoreStat=false")
        born = _git(self.root, "rev-parse", "-q", "--verify", "HEAD^{commit}", check=False).returncode == 0
        with tempfile.TemporaryDirectory(prefix="tendmem-") as tmp:
            env = {"GIT_INDEX_FILE": str(Path(tmp) / "index"), "GIT_OPTIONAL_LOCKS": "0"}
            steps = [
                _git(self.root, *plain, "read-tree", "HEAD" if born else "--empty", check=False, extra_env=env),
                _git(self.root, *plain, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all",
                     "--ignored", "--", *WRITTEN_PATHS, check=False, extra_env=env),
                _git(self.root, "diff-index", "--cached", "--no-renames", "--name-only", "-z", "HEAD", "--",
                     *WRITTEN_PATHS, check=False) if born else
                _git(self.root, "ls-files", "-z", "--", *WRITTEN_PATHS, check=False),
            ]
        if any(step.returncode for step in steps):
            return None
        return sorted({entry[3:] for entry in steps[1].stdout.split("\0") if entry}
                      | {name for name in steps[2].stdout.split("\0") if name})

    def _left_behind(self, unfinished_restore_ok, erases, owner: dict, entering: bool):
        """Why a write may not follow one that ended partway, or None. Its git
        command has ended too, or the lock would still be held. An unfinished
        restore and an erase have commands that finish them; anything else
        half-written is a person's to look at."""
        unfinished = self._unfinished_restore()
        if unfinished and not (entering and unfinished_restore_ok):
            return unfinished
        git_dir = self.root / ".git"
        who = "the last write (%s) stopped partway" % storelock.describe(owner)
        head = _git(self.root, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
        locks = [name + ".lock" for name in ("index", "HEAD", "packed-refs", head) if name]
        if owner.get("unfinished"):
            return ("store is locked: %s after it had started to rewrite history. Nothing was pushed. Check the "
                    "store with `git count-objects -v` and `tendmem doctor` before you push anything, then remove %s"
                    % (who, git_dir / storelock.LOCK))
        found = [".git/" + name for name in locks if os.path.lexists(git_dir / name)]
        if found:
            return ("store is locked: %s and git left %s. If no git command is running in the store, remove %s and "
                    "try again" % (who, ", ".join(found), "it" if len(found) == 1 else "them"))
        if unfinished or (entering and erases is not None and owner.get("erases") == erases):
            return None
        names = self._differs_from_head()
        if names is None:
            return ("store is locked: %s, and git cannot compare the store with its last commit, so what it left is "
                    "not known. Repair the repository, then remove %s" % (who, git_dir / storelock.LOCK))
        if names:
            more = " and %d more" % (len(names) - 5) if len(names) > 5 else ""
            return ("store is locked: %s, and these files have changes that are not committed: %s%s. Look at them "
                    "with `git status`, put them back or commit them, and try again (docs/INSTALL.md, The store is "
                    "locked). If they are your own edits, remove %s instead"
                    % (who, ", ".join(names[:5]), more, git_dir / storelock.LOCK))
        return None

    def _commit_dates(self) -> dict:
        """Commits carry the kernel's clock, so `history --believed-at` reads
        the store's own time from git, as the rest of the kernel does."""
        stamp = "%s +0000" % self.clock().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        return {"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}

    def _commit(self, paths, message: str, dates=None, expect=None) -> None:
        """dates, when given, are the exact author and committer dates (a
        restore records them in its marker before committing).

        Pathspecs are literal: a path git has not seen is never read as a
        glob, so `inbox/new[1].json` cannot take `inbox/new1.json` with it.
        expect, when given, is {path: (mode, blob id)} or {path: None} for a
        path that must be absent: after staging, the index must hold exactly
        that, or nothing is committed (erase binds its commit to the bytes it
        recorded this way). `git commit -- PATHS` would read the files, and run
        any filter on them, once more, so here the checked entries themselves
        are committed."""
        rel = [(self.root / p).resolve().relative_to(self.root).as_posix() for p in paths]
        if expect is not None:
            entries = {(self.root / p).relative_to(self.root).as_posix(): want for p, want in expect.items()}
            if set(rel) != set(entries):
                raise StoreError("a commit was asked for paths it cannot check; nothing was committed")
            at = self._commit_place()
            _refuse_config_hooks(self.root)
            commit_identity(self.root)  # refuses before anything is staged
            _git(self.root, "add", "-A", "--", *rel)
            problem = self._staged_mismatch(expect)
            try:
                if problem:
                    raise StoreError("%s is not the bytes erase recorded; nothing was committed" % problem)
                self._commit_entries(at, entries, message, dates)
            except StoreError:
                _git(self.root, "reset", "-q", "--", *rel, check=False)
                raise
            return
        _refuse_config_hooks(self.root)
        identity = commit_identity(self.root)
        _git(self.root, "add", "-A", "--", *rel)
        _git(self.root, "commit", "-q", "-m", message, "--", *rel, identity=identity,
             extra_env=dates or self._commit_dates())

    def _commit_place(self) -> tuple:
        """(the commit HEAD names, the branch it is on or None), for
        _commit_entries to build on. Read before the first write."""
        branch = _git(self.root, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
        return _git(self.root, "rev-parse", "HEAD").stdout.strip(), branch or None

    def _commit_entries(self, place, entries: dict, message: str, dates=None) -> None:
        """Commit exactly these entries, {path: (mode, blob id) or None to
        remove it}, on top of place, reading no file. The branch moves only if
        it is still at that commit and HEAD is still on it. The index is left
        alone, so other staged files stay staged."""
        root, (base, branch) = self.root, place
        _refuse_config_hooks(root)
        identity = commit_identity(root)
        signing = _git(root, "config", "--type=bool", "--get", "commit.gpgsign", check=False)
        if signing.returncode not in (0, 1):
            raise StoreError("could not read commit.gpgsign: %s" % signing.stderr.strip())
        for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD"):  # git refuses a commit of some paths here too
            if (root / ".git" / name).exists():
                raise StoreError("a merge or cherry-pick is in progress in the store. Finish or abort it first")
        with tempfile.TemporaryDirectory(prefix="tendmem-") as tmp:
            env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
            _git(root, "read-tree", base, extra_env=env)
            for path, entry in entries.items():
                how = ["--force-remove", "--", path] if entry is None else [
                    "--add", "--cacheinfo", "%s,%s,%s" % (*entry, path)]
                _git(root, "update-index", *how, extra_env=env)
            tree = _git(root, "write-tree", extra_env=env).stdout.strip()
        if tree == _git(root, "rev-parse", base + "^{tree}").stdout.strip():
            raise StoreError("there is nothing to commit")
        sign = ["-S"] if signing.stdout.strip() == "true" else []
        made = _git(root, "commit-tree", *sign, "-p", base, "-m", message, tree, identity=identity,
                    extra_env=dates or self._commit_dates()).stdout.strip()
        moved = StoreError("git could not move HEAD to the new commit. Another commit may have been made at the same "
                           "time, or HEAD is locked; nothing was committed")
        if self._commit_place()[1] != branch:
            raise StoreError("another program switched the store to another branch; nothing was committed")
        # The branch by name: one with the same commit can become HEAD at any
        # moment. With no branch, HEAD itself: one that becomes HEAD now and
        # is at the same commit gets this one, and is never replaced.
        if _git(root, "update-ref", "-m", "commit: " + message.split("\n")[0], branch or "HEAD", made, base,
                check=False).returncode:
            raise moved
        if (self._commit_place()[1] != branch if branch else
                _git(root, "merge-base", "--is-ancestor", made, "HEAD", check=False).returncode):
            raise StoreError("another program switched the store to another branch while this was committed to %s, so "
                             "the store does not hold it now. Switch back to that branch to have it"
                             % (branch.removeprefix("refs/heads/") if branch else "no branch"))

    def _staged_mismatch(self, expect):
        """The first path whose index entry is not what expect says, or None."""
        for p, want in expect.items():
            rel = (self.root / p).relative_to(self.root).as_posix()
            out = _git(self.root, "ls-files", "-s", "--", rel).stdout.split("\n")
            entries = [line for line in out if line.strip()]
            got = None
            if entries:
                meta = entries[0].split("\t", 1)[0].split()
                got = (meta[0], meta[1]) if len(entries) == 1 and meta[2] == "0" else ("?", "?")
            if got != want:
                return rel
        return None

    # --------------------------------------------------------------- records

    def today(self):
        return self.clock().date()

    def _record_path(self, rid: str):
        if not valid_id(rid) or unsafe_id(rid):
            return None, None
        for d in RECORD_DIRS:
            p = self.root / d / (rid + ".md")
            if p.is_file():
                return d, p
        return None, None

    def load(self, rid: str):
        """(directory, record, body) or (None, None, None). Raises on a malformed
        file, and while a restore is unfinished or ran during the load."""
        epoch = self._read_begin()
        d, p = self._record_path(rid)
        if p is None:
            self._read_end(epoch)
            return None, None, None
        if not self._is_plain_file(p):
            raise StoreError("record is not a plain file")
        record, body = split_record_file(self._read_record_text(p))
        self._read_end(epoch)
        return d, record, body

    def iter_record_files(self, dirs=RECORD_DIRS):
        for d in dirs:
            for p in sorted((self.root / d).glob("*.md")):
                yield d, p

    def _inbox_records(self, report=None):
        for p in sorted((self.root / "inbox").glob("*.json")):
            if not self._is_plain_file(p):
                if report is not None:
                    report.errors.append("inbox/%s: not a plain file" % p.name)
                continue
            try:
                data = audit_json.loads(read_text(p))
            except (ValueError, RecursionError):
                continue
            if isinstance(data, dict) and isinstance(data.get("record"), dict):
                yield p, data["record"]

    def _taken_ids(self) -> set:
        ids = {p.stem for _, p in self.iter_record_files()}
        ids |= {r.get("id") for _, r in self._inbox_records() if isinstance(r.get("id"), str)}
        return ids

    def scope_key(self, record: dict) -> tuple:
        scope = record.get("scope")
        if not isinstance(scope, dict):
            # Absent means the store's scope. A malformed scope is a lint
            # error; here it fails closed by counting as the store's scope.
            scope = self.config["scope"]
        return scope.get("level"), scope.get("name")

    def active_holder(self, subject: str, scope: tuple):
        """Id of the active record holding subject in scope, or None."""
        return next((rid for rid, _ in self.active_holders(subject, scope)), None)

    def active_holders(self, subject: str, scope: tuple):
        """(id, record) of each active record holding subject in scope."""
        for _, p in self.iter_record_files(ACTIVE_DIRS):
            try:
                record, _ = split_record_file(self._read_record_text(p))
            except (OSError, UnicodeDecodeError, RecordFileError):
                continue
            if not isinstance(record, dict) or record.get("status") != "active":
                continue
            if record.get("subject") == subject and self.scope_key(record) == scope:
                rid = record.get("id")
                yield rid if isinstance(rid, str) else p.stem, record

    def retracted_claim(self, claim):
        """Id of a retracted record in history/ that held this claim, or None."""
        return next((rid for rid, _ in self.retracted_claims(claim)), None)

    def retracted_claims(self, claim):
        """(id, record) of each retracted record in history/ that held this claim."""
        return self._history_claims(claim, "retracted")

    def superseded_claim_note(self, claim):
        """A warning when a replaced record held this claim, or None. A note
        and never a refusal: a fact can change back."""
        found = next(self._history_claims(claim, "superseded"), None)
        if found is None:
            return None
        rid, record = found
        successor = record.get("superseded_by")
        return ("a replaced record (%s) held this claim until %s%s. Check that it is true again before relying on it"
                % (rid, record.get("valid_to") or "it was replaced",
                   "; %s replaced it" % successor if isinstance(successor, str) else ""))

    def _history_claims(self, claim, status):
        """(id, record) of each history/ record with this status and claim.
        Compared after textsafe.fold: NFKC, case folded, zero-width and
        bidirectional characters removed, whitespace collapsed."""
        from .proposals import plain_file
        from .textsafe import fold

        if not isinstance(claim, str):
            return
        want = fold(claim)
        for _, p in self.iter_record_files(("history",)):
            # Each history file itself, read through no link (a linked
            # parent or the file itself); a file of the same name elsewhere
            # never stands in for it.
            if not plain_file(self, p):
                continue
            try:
                record, _ = split_record_file(self._read_record_text(p))
            except (OSError, UnicodeDecodeError, RecordFileError):
                continue
            if (isinstance(record, dict) and record.get("status") == status
                    and isinstance(record.get("claim"), str)
                    and fold(record["claim"]) == want):
                yield record.get("id") if isinstance(record.get("id"), str) else p.stem, record

    @staticmethod
    def _new_read_memo() -> dict:
        """One read call's memo: each record file is read once and each
        record's eligibility and recomputed class are decided once, however
        many children share it. Without it, every level of a derived_from
        chain checks the whole chain above it again, which grows
        exponentially. Each read entry point (get, iter_eligible, eligible)
        makes its own and passes it down the private path; it is never kept
        on the store and no public method accepts one, so concurrent or
        overlapping reads never share one and no caller can pass one that
        skips the restore checks."""
        return {"text": {}, "parent": {}, "eligible": {}, "reasons": {}, "authority": {}, "verify": {}}

    def _read_record_text(self, path, memo=None) -> str:
        """Read a regular file under this store, never through a link.

        Raise the same kind of error as an unreadable file so that callers
        that need a complete scan can refuse instead of silently skipping it.
        """
        if not self._is_plain_file(path):
            raise OSError("record path is linked or not a regular file")
        if memo is None:
            return read_text(path)
        key = str(path)
        if key not in memo["text"]:
            memo["text"][key] = read_text(path)
        return memo["text"][key]

    def _read_record_parts(self, path, memo):
        """Return the exact text used for eligibility alongside its parsed parts."""
        text = self._read_record_text(path, memo)
        return text, *split_record_file(text)

    def _lookup(self, memo):
        """The parent lookup for one read call."""
        return lambda pid: self._parent(pid, memo)

    def _parent(self, pid, memo=None):
        if not valid_id(pid) or unsafe_id(pid):
            return None
        if memo is not None and pid in memo["parent"]:
            return memo["parent"][pid]
        try:
            if self._unfinished_restore():
                return None
            _, p = self._record_path(pid)
            record = split_record_file(self._read_record_text(p, memo))[0] if p is not None else None
        except (OSError, UnicodeDecodeError, RecordFileError):
            record = None
        if memo is not None:
            memo["parent"][pid] = record
        return record

    def _generate_id(self, subject: str) -> str:
        base = re.sub(r"[^a-z0-9]+", "-", subject.lower()).strip("-")[:70].strip("-")
        if len(base) < 3:
            base = ("rec-" + base).strip("-")
        taken = self._taken_ids()
        rid = base
        while rid in taken or unsafe_id(rid):
            rid = "%s-%s" % (base, _rand(6))
        return rid

    def _validate_for_profile(self, record: dict, valid=False) -> list:
        # At the spec version the store declares (SPEC section 4), never a
        # later minor this tool also knows.
        from .migrate import declared_errors

        return declared_errors(record, self.config["profile"], self.config["modules"].get("authority"),
                               self.config.get("spec_version"), valid)

    def stamp_authority(self, record: dict, verifications=None) -> dict:
        """Recompute every source's class and the record's authority.

        Never takes either from the caller: a source keeps a class only if the
        kernel verifies it now, and the record is its weakest source and
        weakest derived_from parent. A stored record authority higher than the
        recomputed one is rejected (SPEC section 2, writer rule 1).
        """
        record = copy.deepcopy(record)
        verifications = verifications or {}
        authority_on = self._authority()
        classes = []
        for i, source in enumerate(record.get("sources") or []):
            channel = auth.CHANNEL_EXTERNAL if source.get("authority") == "untrusted" else auth.CHANNEL_AGENT
            # The same verifier every read runs: a registered source read now,
            # or a quote the person attested. Only a kernel-bound confirmation
            # counts, never the bare field (stage 2, verify.py).
            verified = verifications.get(i) or (
                authority_on.verify(record, i, source) if authority_on else auth.NOTHING_VERIFIED)
            source["authority"] = auth.stamp_source(
                source.get("ref", ""), channel, source.get("quote"), record.get("claim", ""),
                verified, bool(authority_on), confirmed=False,
            )
            classes.append(source["authority"])
        parents, amemo = [], {}
        for pid in record.get("derived_from") or []:
            parent = self._parent(pid)
            if parent is None:
                raise CaptureRejected("derived_from parent %s is not in this store" % pid)
            # The parent's class is recomputed from what it rests on, never
            # read from its stored field.
            parents.append(auth.effective_class(parent, self._parent, authority_on, memo=amemo))
        try:
            recomputed = auth.record_authority(classes, parents)
            auth.check_stored(record.get("authority"), recomputed)
        except auth.AuthorityError as exc:
            raise CaptureRejected(str(exc)) from None
        record["authority"] = recomputed
        return record

    def _reject_credentials(self, record: dict, body: str) -> None:
        found = credential_findings(record, body)
        if found:
            where = ", ".join(sorted({"%s (%s)" % f for f in found}))
            raise CredentialRejected(
                "credential-shaped content found in %s. Memory is not a secret store; "
                "nothing was written." % where
            )

    def _reject_credentials_in_input(self, inp: CaptureInput) -> None:
        """Scan every caller-supplied string before any other check, so that
        no later error message can repeat a credential."""
        raw = dict(vars(inp))
        # The transcript is read for taint and never stored, so third-party
        # text in it is no reason to refuse the capture.
        raw.pop("transcript", None)
        raw["sources"] = [dict(vars(x)) if hasattr(x, "__dict__") else x for x in (inp.sources or [])]
        body = raw.pop("body", "") or ""
        self._reject_credentials(raw, body if isinstance(body, str) else "")

    def _build(self, inp: CaptureInput) -> tuple:
        if inp.status != "active":
            raise CaptureRejected("capture writes active records only")
        if inp.mode not in ("value", "pointer"):
            raise CaptureRejected("mode must be value or pointer")
        if (inp.mode == "pointer") != (inp.pointer is not None):
            raise CaptureRejected("a pointer record needs a pointer block, and a value record has none")
        if not inp.sources:
            raise CaptureRejected("a capture needs at least one source")
        now = self.clock()
        today = now.date()
        cfg_ = self.config
        root = self.source_root()
        warnings = []
        sources = []
        cited = []   # the text each source rests on, or None, for claim_details
        for s in inp.sources:
            if not isinstance(s, SourceInput):
                s = SourceInput(**s)
            if not isinstance(s.ref, str) or not s.ref:
                raise CaptureRejected("source %d has no locator" % (len(sources) + 1))
            if _has_traversal(s.ref):
                # Never echo the locator: it can carry userinfo or a query token.
                raise CaptureRejected("source %d locator contains path traversal (locator %s)"
                                      % (len(sources) + 1, locator_digest(s.ref)))
            src = {"ref": s.ref}
            if s.channel == auth.CHANNEL_EXTERNAL:
                src["authority"] = "untrusted"
            elif s.channel != auth.CHANNEL_AGENT:
                raise CaptureRejected("unknown source channel: %s" % s.channel)
            src["observed_at"] = _ts(now)
            n = len(sources) + 1
            if s.expected_sha256 is not None and s.select is None:
                raise CaptureRejected("source %d: a preview digest requires a selector" % n)
            if s.select is not None:
                # The kernel reads the span itself and digests it. A selector
                # it cannot run against a local file now cannot be digested.
                selection = self._capture_selection("source %d" % n, s.ref, s.select, root, inp.subject)
                if s.expected_sha256 is not None and selection.sha256 != s.expected_sha256:
                    raise CaptureRejected("source %d: the selected value changed since preview" % n)
                src["select"] = s.select
                if s.quote is not None and s.quote != selection.span:
                    raise CaptureRejected("source %d: the quote differs from the selected span" % n)
                if s.quote is not None:
                    src["quote"] = s.quote
                src["sha256"] = selection.sha256
                cited.append((selection.span, s.ref, s.select))
            elif s.quote is not None:
                src["quote"] = s.quote
                src["sha256"] = span_digest(s.quote)
                cited.append((s.quote, s.ref, None))
            else:
                cited.append((None, s.ref, None))
            if s.select is None and inp.pointer is None and is_local_ref(s.ref) and root.read(s.ref).ok:
                warnings.append(NO_SELECTOR % n)
            sources.append(src)
        for what, text in [("the claim", inp.claim)] + [
                ("the quote of source %d" % (i + 1), s.get("quote")) for i, s in enumerate(sources)]:
            found = invisible_characters(text)
            if found:
                # DESIGN test 34: flagged, never rewritten (a changed quote
                # would no longer match its span digest); frames escape them.
                warnings.append("%s holds invisible characters (zero-width or bidirectional): %s"
                                % (what, ", ".join("%s at %d" % (cp, at) for at, cp in found[:5])))
        if inp.transcript is not None:
            from .restatement import TranscriptError, external_texts, tainted

            try:
                externals = external_texts(inp.transcript)
            except TranscriptError as exc:
                # A transcript the kernel cannot read cannot be checked.
                raise CaptureRejected("the transcript cannot be read: %s" % exc) from None
            if tainted(inp.claim, [s.get("quote") for s in sources], externals):
                for src in sources:
                    src["authority"] = "untrusted"
                warnings.append("stamped untrusted: the claim or a quote traces to external content "
                                "this session read (restatement taint)")
        pointer = None
        if inp.pointer is not None:
            pointer, note = self._capture_pointer(inp.pointer, root, inp.claim, inp.subject)
            if note:
                warnings.append(note)
        untrusted = any(s.get("authority") == "untrusted" or auth.is_external_ref(s["ref"]) for s in sources)
        volatility = inp.volatility or "slow"
        consequence = inp.consequence or "low"
        if volatility not in cfg.VOLATILITY or consequence not in cfg.CONSEQUENCE:
            raise CaptureRejected("volatility must be one of %s and consequence one of %s"
                                  % ("/".join(cfg.VOLATILITY), "/".join(cfg.CONSEQUENCE)))
        valid_from = inp.valid_from or today.isoformat()
        if pointer is None:
            # A date the caller gave, not the default of today.
            detail = claim_details.note(inp.claim, cited, inp.valid_from)
            if detail:
                warnings.append(detail)
        days = cfg_["review_days"][volatility][consequence]
        record = {
            "schema_version": 1,
            "id": inp.id,
            "type": inp.type or "semantic",
            "mode": inp.mode,
            "subject": inp.subject,
            "claim": inp.claim,
            "stance": inp.stance or ("reported" if untrusted else "asserted"),
            "scope": dict(cfg_["scope"]),
            "status": "active",
            "valid_from": valid_from,
            "recorded_at": _ts(now),
            "sources": sources,
            "review": {
                "volatility": volatility,
                "consequence": consequence,
                "next_review": (today + timedelta(days=days)).isoformat(),
            },
            "created_by": {"runtime": self.runtime},
        }
        if pointer is not None:
            record["pointer"] = pointer
        if inp.event_stage:
            record["event_stage"] = inp.event_stage
        if inp.invalidated_if:
            conds = []
            for c in inp.invalidated_if:
                c = dict(c)
                if c.get("kind") == "source_changed" and "ref" not in c:
                    c["ref"] = sources[0]["ref"]
                conds.append(c)
            record["invalidated_if"] = conds
        if not isinstance(inp.derived_from, list):
            raise CaptureRejected("derived_from must be a list of parent IDs")
        if inp.derived_from:
            if not self.config["modules"].get("access-inheritance"):
                raise CaptureRejected("enable modules.access-inheritance before deriving a memory")
            if (len(inp.derived_from) > 32 or any(not valid_id(pid) or unsafe_id(pid) for pid in inp.derived_from)
                    or len(set(inp.derived_from)) != len(inp.derived_from)):
                raise CaptureRejected("derived_from needs at most 32 distinct valid parent IDs")
            record["derived_from"] = list(inp.derived_from)
        if inp.readers is not None:
            from .access import valid_readers

            if not valid_readers(inp.readers):
                raise CaptureRejected("readers must be a list of distinct nonempty strings")
            record["access"] = {"readers": list(inp.readers)}
        if inp.entities:
            record["entities"] = list(inp.entities)
        if inp.hot is True:
            record["retrieval"] = {"hot": True}
        if inp.run_id:
            record["created_by"]["run_id"] = inp.run_id
        if cfg_.get("principal"):
            record["created_by"]["principal"] = cfg_["principal"]
        return record, inp.body or "", warnings

    logs_saves = True  # False where the environment may not name the caller's session (mcp.py)
    _shared_root = None   # set by shared_reads() for one read call

    @contextlib.contextmanager
    def shared_reads(self):
        """One source root, so one fetch per remote locator, for every read
        inside the block: a recall sees one snapshot of each source
        (remote-readers, choice 100)."""
        if self._shared_root is not None:
            yield self._shared_root
            return
        self._shared_root = self.source_root()
        try:
            yield self._shared_root
        finally:
            self._shared_root = None

    def source_root(self, remote_sources: bool = True) -> SourceRoot:
        """The working tree this store's relative locators resolve against
        (`source_root` in config.yaml, relative to the store directory),
        with the remote readers remote locators are read through."""
        from . import remote as rmt

        if remote_sources and self._shared_root is not None:
            return self._shared_root

        given = self.config.get("source_root")
        path = None
        if isinstance(given, str) and given.strip():
            path = Path(given)
            if not path.is_absolute():
                path = self.root / path
        return SourceRoot(path, [self.root], **rmt.wiring(self, remote_sources))

    def _derive(self, record: dict, *, default_stance=False) -> dict:
        """Bind only to current ordinary parents, never their successors."""
        from . import access

        memo = self._new_read_memo()
        memo["include_sensitive"] = False
        untrusted = False
        for pid in record["derived_from"]:
            directory, path = self._record_path(pid)
            if directory not in ACTIVE_DIRS or pid == record.get("id"):
                raise CaptureRejected("derivation requires distinct active parents in this store")
            found = self._eligible_memo(pid, path, memo)
            if not found.eligible or found.record.get("sensitive"):
                raise CaptureRejected("derivation requires eligible non-sensitive parents")
            untrusted |= found.authority == "untrusted"
        try:
            record = access.inherit(self, record)
        except access.AccessError as exc:
            raise CaptureRejected(str(exc)) from None
        # Inherited names were not necessarily present in the capture
        # input whose text was checked before derivation.
        from .sidecar import personal_data_shapes
        if any(personal_data_shapes(name) for name in record["access"]["readers"]):
            raise CaptureRejected("use non-personal reader aliases for derived captures")
        self._reject_credentials(record, "")
        if untrusted and default_stance:
            record["stance"] = "reported"
        return record

    def _capture_selection(self, what: str, ref: str, selector, root: SourceRoot, subject=None) -> selectors.Selection:
        problem = selectors.validate(selector)
        if problem:
            raise CaptureRejected("%s: the selector cannot run: %s" % (what, problem))
        if not root.has_reader(ref):
            raise CaptureRejected("%s: a selector needs a source the kernel can read; this "
                                  "version has no reader for that locator" % what)
        read = root.read(ref, subject)
        if not read.ok:
            raise CaptureRejected("%s: the kernel could not read the selected file: %s" % (what, read.reason))
        selection = selectors.select(read.text, selector, ref)
        if not selection.ok:
            raise CaptureRejected("%s: the selector must match exactly once: %s" % (what, selection.reason))
        return selection

    def _capture_pointer(self, given, root: SourceRoot, claim=None, subject=None):
        if not isinstance(given, dict):
            raise CaptureRejected("the pointer block must be a mapping")
        pointer = {k: given[k] for k in ("ref", "select", "read", "read_before", "if_unreadable") if k in given}
        pointer.setdefault("read_before", "answer")
        pointer.setdefault("if_unreadable", "say_unknown")
        ref, selector = pointer.get("ref"), pointer.get("select")
        if not isinstance(ref, str) or not ref or not isinstance(selector, dict):
            raise CaptureRejected("a pointer needs a locator and a selector")
        if _has_traversal(ref):
            raise CaptureRejected("the pointer locator contains path traversal")
        if not root.has_reader(ref) or (not is_local_ref(ref) and not root.read(ref, subject).ok):
            problem = selectors.validate(selector)
            if problem:
                raise CaptureRejected("pointer: the selector cannot run: %s" % problem)
            if root.has_reader(ref):
                # A remote target that cannot be read now (remote-readers):
                # recall reads it at read time, and says unreadable until then.
                return pointer, POINTER_UNREADABLE_NOW % (redact_locator(ref), root.read(ref, subject).reason)
            return pointer, POINTER_NO_READER % redact_locator(ref)
        self._capture_selection("pointer", ref, selector, root, subject)
        read = root.read(ref, subject)
        if read.ok and selectors.restated_value(claim, selectors.value_tokens(read.text, selector, ref)):
            raise CaptureRejected(selectors.RESTATES)
        return pointer, None

    def capture(self, inp: CaptureInput, *, proposal_only=False, expected_config=None) -> CaptureResult:
        """Six fields in, the rest by kernel default. Validates, stamps, writes, commits."""
        from .session import require_capture_on

        require_capture_on(self)
        with self._lock():
            self._require_receipted_config()
            if expected_config is not None and self._config_digest() != expected_config:
                raise CaptureRejected("configuration changed since preview")
            # Callers may require review even in a single-writer store.
            # No caller can bypass an inbox required by the store.
            inbox = proposal_only or self.config["writers"] == "several"
            if inp.hot is True and inp.transcript is not None:
                from .authority import is_external_ref
                from .restatement import external_texts

                external_texts(inp.transcript)  # validates the turns: a list of objects

                # Every non-user turn's classification counts, with or without text. A
                # recorded shell or local command can fetch anything, so for
                # the hot set those channels count as external reads too.
                def read_outside(t):
                    if t.get("role") == "user":
                        return False
                    ref = t.get("ref")
                    return (t.get("external") is True
                            or is_external_ref(ref if isinstance(ref, str) else "")
                            or (t.get("role") == "tool"
                                and t.get("channel") not in ("local_file", "file_read", "edit")))

                if any(read_outside(t) for t in inp.transcript):
                    raise CaptureRejected(
                        "a hot capture is refused in a session that read external content; the hot "
                        "set loads at every session start, so capture it without --hot")
            self._reject_credentials_in_input(inp)
            try:
                record, body, build_warnings = self._build(inp)
            except CaptureRejected as exc:
                # Sensitivity is decided after the record is built, so a capture
                # that may be sensitive gets field names and reasons only.
                if sidecar_capture.may_be_sensitive(self, inp):
                    raise CaptureRejected(sidecar_capture.redacted_reason(str(exc))) from None
                raise
            self._reject_credentials(record, body)
            sensitive, notes = sidecar_capture.decide(self, inp, record, body)
            if proposal_only:
                # Remote clients can only stage ordinary captures. Never
                # silently put personal data in git on a minimal profile.
                from .sidecar import capture_text, personal_data_shapes
                if sensitive or any(personal_data_shapes(t) for t in capture_text(inp, body)):
                    raise CaptureRejected("use the local CLI for sensitive captures")
            if sensitive and (record.get("retrieval") or {}).get("hot") is True:
                raise CaptureRejected(HOT_SENSITIVE)
            if sensitive:
                # Field names and reasons only: no locator digest either, in
                # either pointer warning, and no detail from the claim.
                build_warnings = [claim_details.withheld(_withhold_locator(w)) for w in build_warnings]
            build_warnings = build_warnings + notes
            if record["id"] is None:
                record["id"] = (sidecar_capture.new_id(self._taken_ids()) if sensitive
                                else self._generate_id(inp.subject))
            if not valid_id(record["id"]):
                raise CaptureRejected("the id is not a valid record id")
            problem = unsafe_id(record["id"])
            if problem:
                raise CaptureRejected("id %s %s" % (record["id"], problem))
            if record["id"] in self._taken_ids():
                raise CaptureRejected("id %s is already used in this store; ids are never reused" % record["id"])
            if record.get("derived_from"):
                if sensitive:
                    raise CaptureRejected("derived captures currently support ordinary records only")
                record = self._derive(record, default_stance=inp.stance is None)
            if self.config["modules"].get("access-inheritance") and record.get("access", {}).get("readers") == []:
                if inp.hot:
                    raise CaptureRejected("a memory with no readers cannot be in the hot set")
                warnings_text = "no shared readers: the record will be withheld from default reads"
                build_warnings.append(warnings_text)
            record = self.stamp_authority(record)
            errors = ((sidecar_capture.profile_errors(self, record) if sensitive
                       else self._validate_for_profile(record)) + impossible_dates(record))
            p_errors, warnings = policy_findings(record, self.config["profile"])
            warnings = build_warnings + warnings
            if errors or p_errors:
                raise CaptureRejected("record fails the %s profile: %s"
                                      % (self.config["profile"], "; ".join(errors + p_errors)))
            from .subject_policy import validate
            try:
                validate(self, record)
            except StoreError as exc:
                raise CaptureRejected(str(exc)) from None
            holder = self.active_holder(record["subject"], self.scope_key(record))
            if not holder and not proposal_only:
                # The local integrator checks private holders at inbox apply.
                holder = sidecar_capture.sensitive_holder(self, record["subject"], self.scope_key(record))
            if holder is not None:
                raise SubjectHeld(holder, self.scope_key(record))
            retracted = self.retracted_claim(record["claim"])
            if retracted is not None:
                # DESIGN test 2: the retraction is what stops an old
                # transcript putting the same claim back.
                raise CaptureRejected("a retracted record (%s) held this claim; it is not captured again. "
                                      "Nothing was written." % retracted)
            if not sensitive:
                note = self.superseded_claim_note(record["claim"])
                if note:
                    warnings = warnings + [note]
            if (record.get("retrieval") or {}).get("hot") is True:
                from .hotset import check_capture

                check_capture(self, record["id"], record, record.get("authority"))
            sealed = None
            if sensitive:
                # The stub goes to git and the text to the encrypted sidecar.
                record, body, sealed = sidecar_capture.seal(self, record, body)
            try:
                text = render_record_file(record, body)
                if inbox:
                    stamp = self.clock().strftime("%Y%m%dT%H%M%SZ")
                    runtime = re.sub(r"[^a-z0-9-]+", "-", self.runtime.lower()).strip("-") or "cli"
                    path = self.root / "inbox" / ("%s-%s-%s.json" % (stamp, _rand(6), runtime))
                    payload = json.dumps({"kind": "capture", "record": record, "body": body},
                                         indent=2, ensure_ascii=False) + "\n"
                    self._create(path, payload)
                    msg = "tendmem capture: inbox proposal %s\n\nproposals: 1\nfile-sha256: %s" % (
                        path.stem, sha256_bytes(path.read_bytes()))
                else:
                    path = self.root / "records" / (record["id"] + ".md")
                    self._create(path, text)
                    msg = "tendmem capture: %s\n\nrecords: 1\nfile-sha256: %s" % (
                        record["id"], sha256_bytes(path.read_bytes()))
                paths = [path]
                try:
                    # No witness for a sensitive stub: its claim and sources are
                    # in the sidecar, and their digests stay out of git.
                    witness = (None if inbox or sensitive
                               else self._witness_payload(record))
                    if witness:
                        paths.append(self._write_receipt(witness))
                    self._commit(paths, msg)
                except BaseException:
                    self._unstage(paths)
                    for p in paths:
                        with contextlib.suppress(FileNotFoundError):
                            os.remove(p)
                    raise
            except BaseException:
                if sealed is not None:
                    sealed.discard()  # no stub was committed: drop its entry and key
                raise
            if sealed is not None:
                warnings = warnings + sealed.notes
            from .read_receipts import record_save

            record_save(self, record["id"])
            return CaptureResult(record["id"], path, inbox, warnings)

    @staticmethod
    def _create(path: Path, text: str) -> None:
        try:
            with open(path, "x", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        except FileExistsError:
            raise CaptureRejected("%s already exists; ids are never reused" % path.name) from None
        except OSError as exc:
            with contextlib.suppress(OSError):
                if path.is_file():
                    os.remove(path)
            raise StoreError("could not create %s: %s" % (path.name, exc.strerror or type(exc).__name__)) from None

    # ------------------------------------------------------------------ read

    def get(self, rid: str) -> GetResult:
        """A default read of one record by id, through the eligibility check.

        An id in history/ follows superseded_by to the first eligible record,
        or returns no content. A cycle terminates. A record that is eligible
        under the core but falls short of the profile in force is served with
        a `below profile` label and queued for a person (DESIGN test 31).
        """
        if not valid_id(rid):
            return GetResult(rid, None, None, None, ["not a valid record id"])
        problem = unsafe_id(rid)
        if problem:
            return GetResult(rid, None, None, None, ["id %s" % problem])
        try:
            epoch = self._read_begin()
        except StoreError as exc:
            return GetResult(rid, None, None, None, [str(exc)])
        result = self._get(rid, self._new_read_memo())
        # A restore that started, finished or rolled back while this read
        # ran may have shown it a partial prefix: the read is refused.
        problem = self._read_problem(epoch)
        if problem:
            return GetResult(rid, None, None, None, [problem])
        return result

    def _get(self, rid: str, memo: dict) -> GetResult:
        seen, current, reasons = set(), rid, []
        while current and valid_id(current) and not unsafe_id(current) and current not in seen:
            seen.add(current)
            _, path = self._record_path(current)
            if path is None:
                return GetResult(rid, None, None, None, reasons + ["no record %s" % current])
            found = self._eligible_memo(current, path, memo)
            if found.record is None and found.unreadable:
                return GetResult(rid, None, None, None, reasons + ["%s: %s" % (current, found.reasons[0])])
            if found.eligible:
                return GetResult(rid, current, found.record, found.body, [], found.labels, found.authority, found.sha256)
            reasons.append("%s: %s" % (current, "; ".join(found.reasons)))
            record = found.record
            nxt = record.get("superseded_by") if record.get("status") == "superseded" else None
            current = nxt if isinstance(nxt, str) else None
        return GetResult(rid, None, None, None, reasons)

    def eligible(self, rid: str, path) -> "Eligibility":
        """The one eligibility check for every default read path (DESIGN
        section 5, Recall): get, recall, and pointer resolution all call it.

        The record must pass the predicate in eligibility.py (active, inside
        its validity window, no deadline arrived, core schema with authority
        recomputed, parents eligible, not sensitive), the file rules, and the
        file name rule. A record that passes the core but falls short of the
        profile in force is served with a `below profile` label and queued.

        A direct call is its own read, guarded like one: it refuses while a
        restore is unfinished and when one ran while it did. It takes no
        memo; the reads that share one go through _eligible_memo.
        """
        epoch = self._read_begin()
        found = self._eligible_memo(rid, path, self._new_read_memo())
        self._read_end(epoch)
        return found

    def _eligible_memo(self, rid: str, path, memo: dict) -> "Eligibility":
        """eligible() within one read call: a record's result is decided once
        (see _new_read_memo). That is sound under cycle detection: a record
        only reports a derived_from cycle when it lies on one, and then it is
        ineligible however it is reached. Only private callers that have
        already started a guarded read reach it."""
        key = (rid, str(path))
        cache = memo["eligible"]
        if key not in cache:
            def visit(node, root):
                return self._eligible(node[0], path if root else Path(node[1]), memo)

            cycle = Eligibility(None, None, ["derived_from cycle"])
            cache[key] = ancestry.fold(key, visit, memo=cache, cycle=cycle)
        return cache[key]

    def _authority(self, memo=None):
        """The authority context for one call: truthy when the module is on,
        with the verifier that re-reads registered sources and finds the
        person's attestations (verify.py). Shared by every read and write."""
        from .verify import context

        return context(self, memo["verify"] if memo is not None and "verify" in memo else None)

    def _eligible(self, rid: str, path, memo: dict):
        """Yield parent file keys to ancestry.fold before finalizing a read."""
        today = self.today()
        authority_on = self._authority(memo)
        try:
            text, record, body = self._read_record_parts(path, memo)
        except (OSError, UnicodeDecodeError, RecordFileError) as exc:
            return Eligibility(None, None, ["unreadable record file: %s" % type(exc).__name__], unreadable=True)
        invalid_file = parsed_file_errors(record, body)
        lookup = self._lookup(memo)
        # The profile check covers the core one, so a record that passes is
        # checked once. One that does not gets both, in full, as before.
        valid = surely_valid(record, self.config["profile"], self.config["modules"].get("authority"))
        stamp = []
        found = eligibility_reasons(record, today, lookup, authority_on, _memo=memo["reasons"],
                                    _auth_memo=memo["authority"], _stamp=stamp, _valid=valid)
        # Check 7: a sensitive stub is returned only with its sidecar entry.
        # Its class is recomputed from the stub, which capture stamped at the
        # class the stub alone supports (choice N+16).
        opened = (sidecar_capture.hydrate(self, record)
                  if record.get("sensitive") and memo.get("include_sensitive", True) else None)
        if opened is not None:
            found = [r for r in found if r != sidecar_capture.sidecar.UNAVAILABLE]
        if not found and self.config["modules"].get("access-inheritance"):
            from .access import read_problem
            candidate = opened[0] if opened is not None and (record.get("access") or {}).get("readers") != [] else record
            problem = read_problem(self, candidate, lookup=lookup, memo=memo.setdefault("access", {}))
            if problem:
                found.append(problem)
        if invalid_file:
            found.append("fails the file rules")
        if record.get("id") != rid:
            found.append("filename stem does not equal id")
        if not found:
            found += (yield from self._parent_file_reasons(record))
        if found:
            mismatch = self._registry_mismatch(memo) if any(r.startswith(STORED_ABOVE) for r in found) else None
            if mismatch:
                found = [r + "; " + mismatch if r.startswith(STORED_ABOVE) else r for r in found]
            return Eligibility(record, body, found)
        stamped, authority = stamp[0]
        # Never report more than the record claims for itself: a record
        # stored as untrusted stays untrusted even when its sources would
        # allow more. Returned authority is min(stored, recomputed).
        stored = record.get("authority")
        labels = []
        if isinstance(stored, str) and stored in auth.RANK:
            if auth.RANK[stored] > auth.RANK[authority]:
                # Only a changed registered span lets a record through
                # eligibility below its stored class (choice 57).
                unreadable = record.get("id") in memo.get("verify", {}).get("remote_unreadable", ())
                labels.append((SOURCE_UNREADABLE_LABEL if unreadable else SOURCE_CHANGED_LABEL) % stored)
            authority = auth.weakest([authority, stored])
        if self._validate_for_profile(record, valid):
            labels.append("below profile")
            self._queue_below_profile(rid)
        basis = ((record.get("review") or {}).get("last_verified") or {}).get("basis")
        if basis == "export":
            labels.append("checked at export")
        if opened is not None:
            labels.append("sensitive")
            record, body = opened
            # The hydrated sources carry the stub's stamps; each is returned
            # at no more than the class this read recomputed for it.
            for source, now in zip(record.get("sources") or [], stamped.get("sources") or []):
                if (isinstance(source, dict) and isinstance(now, dict) and source.get("authority") in auth.RANK
                        and now.get("authority") in auth.RANK):
                    source["authority"] = auth.weakest([source["authority"], now["authority"]])
        return Eligibility(record, body, [], labels, authority,
                           sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())

    def _parent_file_reasons(self, record: dict):
        """Every derived_from parent must pass the same full check as the
        record itself, file rules and file name included, recursively."""
        reasons = []
        for pid in record.get("derived_from") or []:
            if not valid_id(pid) or unsafe_id(pid):
                reasons.append("parent %s is not eligible" % pid)
                continue
            _, ppath = self._record_path(pid)
            if ppath is None:
                reasons.append("parent %s not found" % pid)
                continue
            parent = yield pid, str(ppath)
            if not parent.eligible:
                reasons.append("parent %s is not eligible" % pid)
        return reasons

    def iter_eligible(self):
        """Every record a default read may return, as (id, Eligibility).

        Scans every directory that can hold an active record and lets the
        predicate decide, so a file put in the wrong directory by hand is
        still judged by its content, never by where it sits."""
        epoch = self._read_begin()
        memo, judged = self._new_read_memo(), []
        for d, p in self.iter_record_files(RECORD_DIRS):
            rid = p.stem
            if not valid_id(rid) or unsafe_id(rid):
                continue
            judged.append((rid, self._eligible_memo(rid, p, memo)))
        self._read_end(epoch)
        for rid, found in judged:
            if found.eligible:
                yield rid, found

    def judge_record_files(self, *, include_sensitive=True) -> list:
        """Every record file a default read scans, as (id, Eligibility),
        eligible or not, with an unreadable file marked `unreadable` rather
        than folded into "not eligible". A directory that exists and cannot
        be listed raises, so a partial scan is never taken for a whole one.
        For callers that publish a set (the hot set) and must refuse on any
        read failure; default reads keep using iter_eligible."""
        epoch = self._read_begin()
        memo, judged = self._new_read_memo(), []
        # Public surfaces such as the hot set never need a decrypted entry,
        # even as an intermediate result while checking parents.
        memo["include_sensitive"] = include_sensitive
        for d in RECORD_DIRS:
            base = self.root / d
            # Only a truly absent path is absent: a link (dangling or not)
            # or anything but a directory makes the scan partial.
            try:
                st = os.lstat(base)
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise StoreError("%s/ cannot be read (%s)" % (d, type(exc).__name__)) from None
            if not stat.S_ISDIR(st.st_mode) or _is_junction(base):
                raise StoreError("%s/ is not a directory; refusing to follow it" % d)
            try:
                names = sorted(e.name for e in os.scandir(base) if e.name.endswith(".md"))
            except OSError as exc:
                raise StoreError("%s/ cannot be listed (%s)" % (d, type(exc).__name__)) from None
            for name in names:
                p = base / name
                rid = p.stem
                if not valid_id(rid) or unsafe_id(rid):
                    continue
                judged.append((rid, self._eligible_memo(rid, p, memo)))
        self._read_end(epoch)
        return judged

    # --------------------------------------------------------------- renewal

    def _renewable(self, rid: str, path):
        """(record, body, None) when the record may be renewed, or (None, None, reason).

        A link is refused before it is read, including a parent directory
        that is a symlink or a junction. Replacing the leaf would swap a
        link for a regular file, or write through the directory link, and
        a failed commit would put the saved bytes back as a regular file."""
        if not self._is_plain_file(path):
            if os.path.lexists(path) or self._crosses_a_link(path):
                return None, None, "the record file is a link or not a regular file"
            return None, None, "the record file cannot be read"
        try:
            text = read_text(path)
            record, body = split_record_file(text)
        except (OSError, UnicodeDecodeError, RecordFileError):
            return None, None, "the record file cannot be read"
        if record.get("id") != rid or parsed_file_errors(record, body):
            return None, None, "the record file fails the file rules"
        if record.get("status") != "active":
            return None, None, "the record is not active"
        if record.get("sensitive"):
            return None, None, "a sensitive stub has no source the kernel can read here"
        authority_on = self._authority()
        # The core schema at the version the store declares, naming a field
        # a later version added.
        reasons = core_reasons(record, self._parent, authority_on, schema_errors=self._declared_core_errors)
        if reasons:
            detail = reasons[0] if reasons[0].startswith("fails the core schema (") else "fails the core schema"
            return None, None, "the record %s" % detail
        return record, body, None

    def _declared_core_errors(self, record: dict) -> list:
        """The core schema at the spec version the store declares."""
        from .migrate import declared_errors

        return declared_errors(record, "minimal", False, self.config.get("spec_version"))

    def renew(self, ids=None) -> dict:
        """Tier 0 renewal (decision 44): move review.next_review forward only
        where the kernel itself re-read every source now and found each
        selected span equal to its stored digest.

        A source the kernel cannot re-read (a session, a page with no reader,
        a deleted file), a selector that no longer matches exactly once, a
        source with no selector or no stored digest, and a changed span all
        leave the date where it is. Only the review fields change, so the
        record's text and authority are untouched. Returns {"renewed": [ids],
        "kept": [(id, reason)]}.
        """
        from .checks import ChecksFile, VERIFIED, checkable_sources, compare, source_key

        with self._lock():
            self._require_receipted_config()
            root = self.source_root()
            now = self.clock()
            today = now.date()
            if ids:
                targets = []
                for rid in ids:
                    if not valid_id(rid) or unsafe_id(rid):
                        raise StoreError("not a usable record id")
                    d, p = self._record_path(rid)
                    if p is None or d not in ACTIVE_DIRS:
                        raise StoreError("no active record %s" % rid)
                    targets.append((rid, p))
            else:
                targets = [(p.stem, p) for _, p in self.iter_record_files(ACTIVE_DIRS)
                           if valid_id(p.stem) and not unsafe_id(p.stem)]
            renewed, kept, written, before = [], [], [], {}
            checks = ChecksFile(self.root)
            # Anything that fails after the first replace (reading or rendering
            # a later record, a later replace) puts back every record written.
            try:
                for rid, path in targets:
                    record, body, reason = self._renewable(rid, path)
                    if reason:
                        kept.append((rid, reason))
                        continue
                    sources = record.get("sources") or []
                    checkable = checkable_sources(record)
                    if len(checkable) != len(sources):
                        kept.append((rid, "a source has no local file, selector and stored digest to re-read"))
                        continue
                    outcomes = [compare(s, root.read(s["ref"], record.get("subject"))) for _, s in checkable]
                    bad = [o for o in outcomes if o.outcome != VERIFIED]
                    if bad:
                        kept.append((rid, "%s: %s" % (bad[0].ref, bad[0].reason or bad[0].outcome)))
                        continue
                    review = dict(record.get("review") or {})
                    vol = review.get("volatility", "slow")
                    con = review.get("consequence", "low")
                    new_date = (today + timedelta(days=self.config["review_days"][vol][con])).isoformat()
                    if review.get("next_review") and review["next_review"] >= new_date:
                        kept.append((rid, "next_review is already %s" % review["next_review"]))
                        continue
                    # A renewal moves next_review only. last_verified records a
                    # confirmation, which renewal is not.
                    review["next_review"] = new_date
                    record = dict(record, review=review)
                    checks.record(rid, source_key(record, root), VERIFIED, _ts(now))
                    data = render_record_file(record, body).encode("utf-8")
                    before[path] = path.read_bytes()
                    # Never written in place: a temporary file, fsync, os.replace.
                    replace_file(path, data)
                    renewed.append(rid)
                    written.append(path)
            except BaseException as exc:
                self._undo_renewal(written, before, None, exc, staged=False)
                raise
            if written:
                receipt = None
                try:
                    receipt = self._write_receipt({
                        "kind": "renew", "by": "kernel", "tier": 0, "ids": renewed,
                        "files": {p.relative_to(self.root).as_posix(): file_digest(p.read_bytes())
                                  for p in written},
                    })
                    self._commit(written + [receipt], "tendmem renew: %d records\n\nids: %s"
                                 % (len(renewed), ", ".join(renewed)))
                except BaseException as exc:
                    self._undo_renewal(written, before, receipt, exc)
                    raise
                checks.save()
            return {"renewed": renewed, "kept": kept}

    def recite(self, rid: str, ref: str, selector) -> dict:
        """Tier 0 re-cite (decision 52): narrow one source selector of a
        pointer record, in place, where the kernel itself shows the new span
        lies inside both the old selector's current span and the pointer's.

        A pointer record's answer is read live through its pointer, which
        this leaves untouched; the source span only shows the place still
        exists. Narrowing it to a part of the same place that changes less
        (a row's label rather than the whole row) cannot make a value the
        store reports wrong. A value record, or any widening, moving or
        re-baselining of a span, is refused: that goes through a reviewed
        `amend`. Returns {"id", "ref", "sha256"}."""
        from .checks import ChecksFile, VERIFIED, checkable_sources, compare, source_key

        with self._lock():
            self._require_receipted_config()
            if not valid_id(rid) or unsafe_id(rid):
                raise StoreError("not a usable record id")
            d, path = self._record_path(rid)
            if path is None or d not in ACTIVE_DIRS:
                raise StoreError("no active record %s" % rid)
            record, body, reason = self._renewable(rid, path)
            if reason:
                raise StoreError("cannot re-cite %s: %s" % (rid, reason))
            problem = _recite_target_problem(record, ref, selector)
            if problem:
                raise StoreError("cannot re-cite %s: %s" % (rid, problem))
            sources = [dict(s) for s in record["sources"]]
            index = next(i for i, s in enumerate(sources) if s.get("ref") == ref)
            old = sources[index]
            root = self.source_root()
            if not is_local_ref(ref) or not root.has_reader(ref):
                raise StoreError("cannot re-cite %s: the source is not a local file the kernel reads" % rid)
            read = root.read(ref, record.get("subject"))
            if not read.ok:
                raise StoreError("cannot re-cite %s: the kernel could not read the source: %s" % (rid, read.reason))
            spans = {}
            for name, sel in (("new", selector), ("old", old["select"]), ("pointer", record["pointer"]["select"])):
                found = selectors.select(read.text, sel, ref)
                if not found.ok:
                    raise StoreError("cannot re-cite %s: the %s selector must match exactly once: %s"
                                     % (rid, name, found.reason))
                spans[name] = found
            new_span = spans["new"].span
            if "\n" in new_span or "\r" in new_span:
                raise StoreError("cannot re-cite %s: the new span must lie on one line; narrow it further, or "
                                 "use a reviewed amend" % rid)
            if not new_span or len(new_span) >= len(spans["old"].span):
                raise StoreError("cannot re-cite %s: the new span must be strictly smaller than what the "
                                 "old selector selects now" % rid)
            # Places by offset: each span's text must occur once in the file,
            # overlapping occurrences counted, so its offset is where the
            # selector matched.
            at = {name: _sole_offset(read.text, sel.span) for name, sel in spans.items()}
            if at["new"] is None:
                raise StoreError("cannot re-cite %s: the new span's text appears more than once in the source, "
                                 "so it cannot be tied to the same place" % rid)
            if at["old"] is None or at["pointer"] is None:
                raise StoreError("cannot re-cite %s: the old or pointer span's text repeats in the source, so "
                                 "the new span cannot be placed inside it" % rid)
            end = at["new"] + len(new_span)
            if any(not (at[k] <= at["new"] and end <= at[k] + len(spans[k].span)) for k in ("old", "pointer")):
                raise StoreError("cannot re-cite %s: the new span must lie inside what both the old selector "
                                 "and the pointer select now" % rid)
            problem = _recite_continuity(root, ref, old, read.text, new_span, at["new"],
                                         record["pointer"]["select"])
            if problem:
                raise StoreError("cannot re-cite %s: %s; use a reviewed amend" % (rid, problem))
            now = self.clock()
            sources[index] = dict(old, select=copy.deepcopy(selector), sha256=spans["new"].sha256,
                                  observed_at=_ts(now))
            record = dict(record, sources=sources)
            reasons = core_reasons(record, self._parent, self._authority(),
                                   schema_errors=self._declared_core_errors)
            if reasons:
                raise StoreError("cannot re-cite %s: the result %s" % (rid, reasons[0]))
            checks = ChecksFile(self.root)
            checkable = checkable_sources(record)
            if len(checkable) == len(sources) and all(
                    compare(s, root.read(s["ref"], record.get("subject"))).outcome == VERIFIED
                    for _, s in checkable):
                checks.record(rid, source_key(record, root), VERIFIED, _ts(now))
            before = {path: path.read_bytes()}
            receipt = None
            try:
                # Never written in place: a temporary file, fsync, os.replace.
                replace_file(path, render_record_file(record, body).encode("utf-8"))
                receipt = self._write_receipt({
                    "kind": "recite", "by": "kernel", "tier": 0, "ids": [rid],
                    "files": {path.relative_to(self.root).as_posix(): file_digest(path.read_bytes())},
                })
                self._commit([path, receipt], "tendmem recite: %s\n\nids: %s" % (rid, rid))
            except BaseException as exc:
                self._undo_renewal([path], before, receipt, exc)
                raise
            try:
                checks.save()
            except OSError:
                # The re-cite is committed. The check cache is derived: left
                # stale, the record reads as its last check said until the
                # next check, which is the cautious side.
                pass
            return {"id": rid, "ref": ref, "sha256": spans["new"].sha256}

    def renew_by_person(self, rid: str, until: str, confirm_as_person: bool) -> None:
        """A person sets a new review date (decision 44: the other way the
        date moves). Needs the same person check as confirming a config change."""
        from .person import ask_outside_lock

        ask_outside_lock(confirm_as_person, lambda check: self._renew_by_person(rid, until, check))

    def _renew_by_person(self, rid: str, until: str, check) -> None:
        with self._lock():
            self._require_receipted_config()
            if not valid_id(rid) or unsafe_id(rid):
                raise StoreError("not a usable record id")
            d, path = self._record_path(rid)
            if path is None or d not in ACTIVE_DIRS:
                raise StoreError("no active record %s" % rid)
            try:
                new = datetime.strptime(until, "%Y-%m-%d").date()
            except (TypeError, ValueError):
                raise StoreError("the new review date must be YYYY-MM-DD") from None
            if new <= self.today():
                raise StoreError("the new review date must be after today")
            record, body, reason = self._renewable(rid, path)
            if reason:
                raise StoreError("cannot renew %s: %s" % (rid, reason))
            before = {path: path.read_bytes()}
            check(rid, "A new review date for %s" % rid, bind=sha256_bytes(before[path]))
            review = dict(record.get("review") or {}, next_review=new.isoformat())
            # Never written in place: a temporary file, fsync, os.replace.
            replace_file(path, render_record_file(dict(record, review=review), body).encode("utf-8"))
            receipt = None
            try:
                receipt = self._write_receipt({
                    "kind": "renew", "by": self.config["principal"], "tier": 2, "ids": [rid],
                    "files": {path.relative_to(self.root).as_posix(): file_digest(path.read_bytes())},
                })
                self._commit([path, receipt], "tendmem renew: %s by a person\n\nids: %s" % (rid, rid))
            except BaseException as exc:
                self._undo_renewal([path], before, receipt, exc)
                raise

    def _uncommitted(self) -> list:
        """A doctor error for each record or receipt file that differs from
        the last commit: what a failed write that could not be put back
        leaves (a renewal names them when it fails)."""
        out = _git(self.root, "status", "--porcelain", "-z", "--untracked-files=all", "--",
                   *RECORD_DIRS, "receipts", check=False).stdout
        return ["%s: has changes that are not committed; a failed write that could not be put "
                "back leaves this (`git diff` shows them, `git checkout -- PATH` restores a "
                "committed file)" % entry[3:]
                for entry in out.split("\0") if len(entry) > 3 and entry[2] == " "]

    def _undo_renewal(self, written, before: dict, receipt, exc, staged=True) -> None:
        """Put a failed renewal back: unstage, return each written record to
        its bytes from before through the same atomic replace, and remove the
        receipt. When any of that fails, raise a StoreError, from the first
        failure, naming every file left uncommitted; doctor lists them too."""
        staged_left = []
        if staged:
            paths = list(written) + ([receipt] if receipt else [])
            try:
                unstaged = self._unstage(paths)
            except Exception:  # noqa: BLE001 (git could not launch): reported, cleanup goes on
                unstaged = False
            if not unstaged:
                staged_left = paths
        left = []
        for p in written:
            try:
                replace_file(p, before[p])
            except OSError:
                left.append(p)
        if receipt is not None:
            try:
                os.remove(receipt)
            except FileNotFoundError:
                pass
            except OSError:
                left.append(receipt)

        def rel(ps):
            return ", ".join(Path(p).relative_to(self.root).as_posix() for p in ps)

        parts = []
        if left:
            parts.append("%s %s uncommitted, holding what the renewal wrote"
                         % (rel(left), "is" if len(left) == 1 else "are"))
        if staged_left:
            parts.append("git reset failed, so %s %s still staged"
                         % (rel(staged_left), "is" if len(staged_left) == 1 else "are"))
        if parts:
            raise StoreError(
                "renew failed (%s), and putting it back failed too: %s. `git reset` and "
                "`git checkout -- PATH` restore a record; `tendmem doctor` lists them"
                % (exc, "; ".join(parts))) from exc

    # ------------------------------------------- restore state on read paths

    def _unfinished_restore(self):
        from .restore import unfinished

        return unfinished(self.root)

    def _refuse_unfinished_restore(self) -> None:
        problem = self._unfinished_restore()
        if problem:
            raise StoreError(problem)

    def _read_problem(self, epoch=None):
        """Why a read cannot stand: a restore is unfinished, or (given the
        epoch the read started at) a restore started, finished or rolled back
        since. None when it can. The marker is checked before the epoch: a
        restore moves the epoch before it removes the marker, so a marker
        gone by the first check means the epoch has already moved."""
        from .restore import restore_epoch

        problem = self._unfinished_restore()
        if problem:
            return problem
        if epoch is not None and restore_epoch(self.root) != epoch:
            return ("a restore ran during this read, so what it read may be a partial restore "
                    "that was rolled back; read again")
        return None

    def _read_begin(self) -> int:
        """Start a read: the restore epoch now, after refusing an unfinished
        restore. The epoch is read first, so a restore that starts between
        the two checks still changes it."""
        from .restore import restore_epoch

        epoch = restore_epoch(self.root)
        self._refuse_unfinished_restore()
        return epoch

    def _read_end(self, epoch: int) -> None:
        problem = self._read_problem(epoch)
        if problem:
            raise StoreError(problem)

    def _held_confirmations(self) -> dict:
        """{id: entry} for every confirmation this store's restore receipts
        hold. Only export, doctor and confirm_restored read it; no read path
        that serves records consults receipts."""
        out = {}
        for p in self._receipt_paths():
            if not p.name.endswith("-restore.json"):
                continue
            data = self._read_receipt(p)
            held = data.get("inert_confirmations") if isinstance(data, dict) else None
            if isinstance(held, dict):
                out.update((k, v) for k, v in held.items() if isinstance(k, str))
        return out

    def pending_restore_confirmations(self) -> dict:
        """{id: True for a rule} for each held confirmation whose record is
        here without one: a person has yet to run restore-confirm on it. A
        rule (procedural) is withheld until then, and an export would carry
        it without the confirmation it needs."""
        out = {}
        for rid in sorted(self._held_confirmations()):
            if not valid_id(rid) or unsafe_id(rid):
                continue
            _, path = self._record_path(rid)
            if path is None:
                continue
            try:
                record, _ = split_record_file(self._read_record_text(path))
            except (OSError, UnicodeDecodeError, RecordFileError):
                continue
            if isinstance(record, dict) and "confirmation" not in record:
                out[rid] = record.get("type") == "procedural"
        return out

    def confirm_restored(self, rid: str, confirm_as_person: bool) -> None:
        """A person confirms, in this store, a confirmation that arrived by
        restore. Restore kept it out of the record, in its receipt, with the
        digest of the claim it was bound to. This writes it into the record,
        after checking the claim still has that digest, in one commit with a
        restore-confirm receipt. A missing receipt means nothing to confirm."""
        from .person import ask_outside_lock

        ask_outside_lock(confirm_as_person, lambda check: self._confirm_restored(rid, check))

    def _confirm_restored(self, rid: str, check) -> None:
        from .export import claim_digest

        with self._lock():
            self._require_receipted_config()
            name = rid if valid_id(rid) and not unsafe_id(rid) else None
            d, path = self._record_path(name) if name else (None, None)
            if path is not None and not self._is_plain_file(path):
                # Replacing it would swap a link for a regular file, or
                # write through a linked directory.
                raise StoreError("%s: the record file is a link or not a regular file; nothing changed"
                                 % name)
            try:
                record, body = split_record_file(self._read_record_text(path)) if path else (None, None)
            except (OSError, UnicodeDecodeError, RecordFileError):
                record = None
            held = self._held_confirmations().get(name) if name else None
            if not isinstance(record, dict) or held is None or "confirmation" in record:
                raise StoreError("%s has no restored confirmation waiting for a person"
                                 % (name or "that id"))
            if record.get("id") != name or path.stem != name:
                raise StoreError("%s: the record's id does not equal its file name and the id asked "
                                 "for; nothing changed" % name)
            problems = held_confirmation_problems(held)
            if problems:
                raise StoreError("%s: the restore receipt's held confirmation is refused (%s); "
                                 "nothing changed" % (name, "; ".join(problems)))
            if claim_digest(record.get("claim")) != held["claim_sha256"]:
                raise StoreError("%s: the claim is not the one the restored confirmation was bound to; "
                                 "nothing changed" % name)
            confirmed = dict(record, confirmation=dict(held["confirmation"]))
            errors = self._declared_core_errors(confirmed)
            if errors:
                raise StoreError("%s: the record with its confirmation fails the core schema (%s); "
                                 "nothing changed" % (name, "; ".join(errors)))
            detail = None if record.get("sensitive") else claim_block(record.get("claim"))
            before = path.read_bytes()
            check(name, "Confirming the restored confirmation on %s" % name, detail=detail,
                  bind=(sha256_bytes(before), json.dumps(held, sort_keys=True)))
            # Never written in place: a temporary file, fsync, os.replace.
            replace_file(path, render_record_file(confirmed, body).encode("utf-8"))
            receipt = None
            try:
                receipt = self._write_receipt({"kind": "restore-confirm", "by": self.config["principal"],
                                               "id": name, "claim_sha256": held["claim_sha256"],
                                               "file_sha256": sha256_bytes(path.read_bytes())})
                self._commit([path, receipt], "tendmem restore-confirm: %s\n\nreceipt: %s"
                             % (name, receipt.name))
            except BaseException:
                self._unstage([path] + ([receipt] if receipt else []))
                replace_file(path, before)
                if receipt is not None:
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(receipt)
                raise

    def _queue_below_profile(self, rid: str) -> None:
        """Queue a below-profile record for a person.

        The queue is derived data under .derived/, never tracked, so a read
        changes no record and no tracked file. lint lists the same records.
        When the destination check refuses, the queue is skipped.
        """
        qdir = self.root / ".derived" / "queue"
        path = qdir / "below-profile.json"
        if derived_write_problem(self.root, path):
            return
        try:
            qdir.mkdir(parents=True, exist_ok=True)
            try:
                queued = json.loads(read_text(path))
            except (OSError, ValueError):
                queued = {}
            if not isinstance(queued, dict):
                queued = {}
            if queued.get(rid) == self.config["profile"]:
                return
            queued[rid] = self.config["profile"]
            write_text_lf(path, json.dumps(queued, indent=2, sort_keys=True) + "\n")
        except OSError:
            pass  # The label is the control; the queue is a convenience.

    # ------------------------------------------------------- export, restore

    def export(self, out=None) -> bytes:
        """The store as one deterministic bundle (tendmemory.export). Writes
        it to ``out`` when given, and returns its bytes either way."""
        from .export import ExportError, export_store, serialize
        from .restore import RestoreRefused, plan, read_bundle

        epoch = self._read_begin()
        pending = self.pending_restore_confirmations()
        if pending:
            # A bundle now would carry these records without the confirmation
            # the receipt holds for them: a rule would be refused by restore,
            # and any other record would lose its confirmation for good.
            rules = sorted(r for r, rule in pending.items() if rule)
            raise ExportError(
                "restored confirmations wait for a person (%s%s). Run %s, then export" % (
                    ", ".join(sorted(pending)), "; rules: %s" % ", ".join(rules) if rules else "",
                    "; ".join("`tendmem restore-confirm %s --confirm-as-person`" % r for r in sorted(pending))))
        bundle = export_store(self)
        try:
            # Never produce a bundle restore will reject: check it the way a
            # restore would, against this store's configuration.
            plan(read_bundle(copy.deepcopy(bundle)), self.config, "1970-01-01T00:00:00Z")
        except RestoreRefused as exc:
            raise ExportError("restore would refuse this store's bundle, so none was produced: %s"
                              % exc) from None
        data = serialize(bundle)
        self._read_end(epoch)
        if out is not None:
            replace_file(Path(out), data)
        return data

    def erase(self, rid: str, confirm_as_person: bool = False, block_recapture: bool = False,
              key_unverified: bool = False):
        """Erase a sensitive record and its descendants (tendmemory.erase).
        Tier 3: a person, one record, typed confirmation. Returns an EraseResult."""
        from .erase import erase

        return erase(self, rid, confirm_as_person=confirm_as_person, block_recapture=block_recapture,
                     key_unverified=key_unverified)

    def scrub(self, ids, confirm_as_person: bool = False, rewrite_history: bool = False):
        """Break-glass history rewrite of the named records' paths
        (tendmemory.scrub). Never pushes. Returns a ScrubResult."""
        from .scrub import scrub

        return scrub(self, ids, confirm_as_person=confirm_as_person, rewrite_history=rewrite_history)

    def preview_restore(self, bundle):
        """Run restore validation and report counts without writing records."""
        from .restore import preview

        return preview(self, bundle)

    def restore(self, bundle, confirm_as_person: bool = False, *, expect=None):
        """Restore a bundle (bytes, a file path, or a parsed dict) into this
        store, which must be empty. Tier 3: a person confirms at an
        interactive terminal, as for `config confirm`. All or nothing, one
        commit (tendmemory.restore). Returns a RestoreResult."""
        from .restore import restore

        return restore(self, bundle, confirm_as_person=confirm_as_person, expect=expect)

    def restore_recover(self, confirm_as_person: bool = False) -> list:
        """A person clears a restore that did not finish and whose marker
        stayed (tendmemory.restore.recover). Returns a RecoverResult."""
        from .restore import recover

        return recover(self, confirm_as_person=confirm_as_person)

    # ------------------------------------------------------------------ lint

    # ------------------------------------------------------ source registry

    def registry(self):
        """The source registry as this read finds it (registry.State).
        Its entries are used only when sources.yaml matches the digest a
        person approved in the receipted configuration."""
        from . import registry as reg

        path = self.root / reg.REGISTRY_FILE
        approved = self.config.get(cfg.REGISTRY_KEY)
        if not path.is_file():
            return reg.State(False, None, approved, (), ())
        try:
            data = path.read_bytes()
            entries, problems = reg.parse(data.decode("utf-8"))
        except (OSError, UnicodeDecodeError):
            return reg.State(True, None, approved, (), ("sources.yaml cannot be read as UTF-8",))
        binding = self._source_root_binding()
        return reg.State(True, reg.approval_digest(data, binding), approved, tuple(entries), tuple(problems),
                         reg.approved_before_readers(data, binding, approved))

    def _registry_mismatch(self, memo=None):
        """REGISTRY_MISMATCH when the source-registry module is on, a
        person approved a registry, and sources.yaml is no longer it;
        otherwise None. A read that drops a class for that reason says so."""
        if memo is not None and "registry_mismatch" in memo:
            return memo["registry_mismatch"]
        found = None
        if self.config["modules"].get("source-registry") and self.config.get(cfg.REGISTRY_KEY):
            state = self.registry()
            if state.present and state.digest != state.approved_digest:
                found = REGISTRY_MISMATCH
        if memo is not None:
            memo["registry_mismatch"] = found
        return found

    def _source_root_binding(self) -> str:
        """The source root as a registry approval binds it: the path
        relative to the store root, with forward slashes and redundant
        segments collapsed (posixpath.normpath), so a store copied or cloned
        with its source tree keeps its approval (choice 67). A root on
        another drive, which has no relative path, binds as written."""
        import posixpath

        given = self.config.get("source_root")
        if not isinstance(given, str) or not given.strip():
            return ""
        path = Path(given)
        if path.is_absolute():
            try:
                given = os.path.relpath(path, self.root)
            except ValueError:
                pass
        return posixpath.normpath(given.replace("\\", "/"))

    def registry_approve(self) -> dict:
        """Ask for the current sources.yaml to become the registry. The
        request is a config change to source_registry_sha256, which only a
        person can confirm (`config confirm --confirm-as-person`)."""
        from . import registry as reg

        state = self.registry()
        if not state.present:
            raise StoreError("there is no sources.yaml in the store to approve")
        if state.problems:
            raise StoreError("sources.yaml cannot be approved: %s" % "; ".join(state.problems))
        result = self.config_change(cfg.REGISTRY_KEY, state.digest)
        result["notes"] = list(result.get("notes") or []) + [reg.WRITABLE_WARNING]
        return result

    # ------------------------------------------------- principal attestation

    def attest_preview(self, rid: str) -> dict:
        """What `attest` would show a person: the claim and every quote."""
        d, path = self._record_path(rid) if valid_id(rid) and not unsafe_id(rid) else (None, None)
        if path is None or d not in ACTIVE_DIRS:
            raise StoreError("no active record %s" % rid)
        if not self._is_plain_file(path):
            raise StoreError("record is not a plain file")
        record, _ = split_record_file(self._read_record_text(path))
        return {"id": rid, "claim": record.get("claim"),
                "quotes": [{"ref": s.get("ref"), "quote": s.get("quote")}
                           for s in record.get("sources") or [] if isinstance(s, dict) and s.get("quote")]}

    def attest(self, rid: str, confirm_as_person: bool) -> dict:
        """A person attests a record's session quotes as their own words, and
        confirms its claim when the claim is not verbatim in every quote
        (docs/MODULES.md section 4: "the principal confirms it at session
        close"). The person check is the same as confirming a config change.

        Writes one `attest` receipt binding each session quote (locator and
        quote digest) and, when a confirmation is written, the record id and
        claim digest. Reads find the class again from that receipt
        (verify.py). Authority is recomputed before anything is written, and
        the write is refused if the record would still be stored above it.
        """
        from .person import ask_outside_lock

        return ask_outside_lock(confirm_as_person, lambda check: self._attest(rid, check))

    def _attest(self, rid: str, check):
        from .verify import ATTEST_KIND, claim_digest

        with self._lock():
            self._require_receipted_config()
            path, text, record, body, statements, needs = self._attest_plan(rid)
            claim = record.get("claim", "")
            check(rid, "Attesting %s as the principal's own words" % rid,
                  bind=(text, json.dumps(statements, sort_keys=True), needs))
            now = _ts(self.clock())
            updated = copy.deepcopy(record)
            payload = {"kind": ATTEST_KIND, "by": self.config["principal"], "id": rid, "statements": statements}
            if needs:
                updated["confirmation"] = {"by": self.config["principal"], "at": now}
                payload["claim_sha256"] = claim_digest(claim)
                payload["confirmation"] = dict(updated["confirmation"])
            receipt = self._write_receipt(payload)
            written = [receipt]
            try:
                with self._counting(written):
                    stamped = self.stamp_authority(updated)
                errors = self._validate_for_profile(stamped) + impossible_dates(stamped)
                if errors:
                    raise CaptureRejected("record fails the %s profile: %s"
                                          % (self.config["profile"], "; ".join(errors)))
                witness = self._witness_payload(stamped)
                if witness:
                    written.append(self._write_receipt(witness))
                new_text = render_record_file(stamped, body)
                if new_text != text:
                    write_text_lf(path, new_text)
                self._commit([path] + written, "tendmem attest: %s\n\nreceipt: %s\nstatements: %d\nconfirmed: %s"
                             % (rid, receipt.name, len(statements), "yes" if needs else "no"))
            except BaseException:
                self._unstage([path] + written)
                write_text_lf(path, text)
                for w in written:
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(w)
                raise
            return {"id": rid, "statements": len(statements), "confirmed": needs}

    def _attest_plan(self, rid: str):
        """The checks `attest` and `_attest_pinned` share: (path, text,
        record, body, statements, needs a confirmation)."""
        from .verify import is_session_ref, quote_digest

        if not self.config["modules"].get("authority"):
            raise StoreError("principal_statement needs the authority module, which is off")
        if not valid_id(rid) or unsafe_id(rid):
            raise StoreError("not a usable record id")
        d, path = self._record_path(rid)
        if path is None or d not in ACTIVE_DIRS:
            raise StoreError("no active record %s" % rid)
        if not self._is_plain_file(path):
            raise StoreError("%s: the record file is a link or not a regular file; nothing changed" % rid)
        text = read_text(path)
        record, body = split_record_file(text)
        if record.get("status") != "active" or record.get("sensitive"):
            raise StoreError("%s is not an active, non-sensitive record" % rid)
        sources = [s for s in record.get("sources") or [] if isinstance(s, dict)]
        statements = [{"ref": s["ref"], "quote_sha256": quote_digest(s.get("quote"))}
                      for s in sources if is_session_ref(s.get("ref")) and quote_digest(s.get("quote"))]
        quotes = [s.get("quote") for s in sources if isinstance(s.get("quote"), str) and s.get("quote")]
        if not statements and not quotes:
            raise StoreError("%s has no quote to attest" % rid)
        if not statements and not any(s.get("select") for s in sources):
            raise StoreError("%s has no session quote, and no selected source a confirmation could "
                             "raise; only a session turn can be the principal's statement" % rid)
        needs = not all(auth._claim_in_quote(record.get("claim", ""), q) for q in quotes)
        return path, text, record, body, statements, needs

    def _witness_payload(self, stamped: dict):
        """A witness receipt for the registered spans the kernel just read
        live as system_of_record for this record and claim, or None. A later
        read that finds such a span changed returns the record at its
        recomputed class, labelled, instead of withholding it (choice 57)."""
        from . import registry as reg
        from .verify import WITNESS_KIND, Verifier, claim_digest, span_identity

        verifier = Verifier(self)
        spans = []
        for s in stamped.get("sources") or []:
            if not (isinstance(s, dict) and s.get("authority") == "system_of_record" and span_identity(s)):
                continue
            found = verifier.registry_check(stamped.get("subject"), s)
            fields = reg.witness_fields(found[0], s["select"], found[2]) if found else None
            if fields is not None:
                spans.append({"ref": s["ref"], "select": s["select"], "sha256": s["sha256"], "fields": fields})
        if not spans:
            return None
        # Bound to the registry approved now and to the structured fields
        # each span carried its class through (choice 57).
        return {"kind": WITNESS_KIND, "by": self.config["principal"], "id": stamped.get("id"),
                "claim_sha256": claim_digest(stamped.get("claim")),
                "registry_sha256": self.config.get(cfg.REGISTRY_KEY), "spans": spans}

    def _attest_pinned(self, record_ids, *, fixture_commit, fixture_repo, fixture_paths) -> list:
        """Eval only, never a CLI command: attest fixture records whose
        content is pinned at `fixture_commit`, without a person (choice 65).
        Only the eval support module calls this, when it restores a fixture.

        It runs only on a store whose receipted config carries `origin:
        eval-fixture`, which only init sets, and only for a record whose
        bytes equal the blob at `<fixture_commit>:<fixture path>` in
        `fixture_repo`, the repository holding the fixtures.

        Writes the receipts `attest` would write, by the store's principal,
        which must be the fixture's principal, and binds the confirmation
        the fixture already carries; record files are not changed. A record
        whose claim needs a confirmation and carries none, or that would
        still be stored above what the kernel recomputes, refuses the whole
        call and nothing is written."""
        from .verify import ATTEST_KIND, claim_digest

        if not isinstance(fixture_commit, str) or not re.fullmatch(r"[0-9a-f]{7,40}", fixture_commit):
            raise StoreError("name the fixture commit the pinned content comes from (7 to 40 hex digits)")
        principal = self.config["principal"]
        out, written, paths = [], [], []
        with self._lock():
            self._require_receipted_config()
            if self.config.get(cfg.ORIGIN_KEY) != cfg.EVAL_ORIGIN:
                raise StoreError("pinned attestation runs only on a store the eval support module made "
                                 "(origin: %s)" % cfg.EVAL_ORIGIN)
            try:
                for rid in record_ids:
                    path, text, record, body, statements, needs = self._attest_plan(rid)
                    self._require_pinned(rid, path, fixture_repo, fixture_commit, fixture_paths)
                    owner = (record.get("created_by") or {}).get("principal")
                    if owner is not None and owner != principal:
                        raise StoreError("%s belongs to principal %r, not this store's principal" % (rid, owner))
                    payload = {"kind": ATTEST_KIND, "by": principal, "id": rid, "statements": statements,
                               "via": "eval-fixture", "fixture_commit": fixture_commit}
                    if needs:
                        conf = record.get("confirmation")
                        if not isinstance(conf, dict) or not isinstance(conf.get("at"), str):
                            raise StoreError("%s needs a confirmation and carries no pinned confirmation" % rid)
                        if conf.get("by") != principal:
                            raise StoreError("%s is confirmed by %r, not this store's principal"
                                             % (rid, conf.get("by")))
                        payload["claim_sha256"] = claim_digest(record.get("claim", ""))
                        payload["confirmation"] = {"by": conf["by"], "at": conf["at"]}
                    written.append(self._write_receipt(payload))
                    with self._counting(written):
                        stamped = self.stamp_authority(record)
                    errors = self._validate_for_profile(stamped) + impossible_dates(stamped)
                    if errors:
                        raise CaptureRejected("record fails the %s profile: %s"
                                              % (self.config["profile"], "; ".join(errors)))
                    witness = self._witness_payload(stamped)
                    if witness:
                        written.append(self._write_receipt(witness))
                    paths.append(path)
                    out.append({"id": rid, "statements": len(statements), "confirmed": needs})
                if written:
                    self._commit(written, "tendmem attest (eval fixture %s): %s\n\nreceipts: %d"
                                 % (fixture_commit, ", ".join(r["id"] for r in out), len(written)))
            except BaseException:
                self._unstage(written)
                for w in written:
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(w)
                raise
        return out

    def _receipt_lines(self, report: Report, doctor: bool) -> None:
        """Receipts that count for nothing because no kernel commit made
        them as they are (choice 66). A tripwire: something wrote to the
        store outside the kernel."""
        loaded, problems = self.counted_receipts()
        for name, why in sorted(problems.items()):
            line = "receipt %s %s; it counts for nothing" % (name, why)
            (report.errors if doctor else report.warnings).append(line)
        shallow = (self.root / ".git" / "shallow").exists()
        no_config = self._receipt_paths() and not any(
            isinstance(d, dict) and d.get("kind") == "config" for _, d in loaded)
        if shallow or no_config:
            (report.errors if doctor else report.warnings).append(PROVENANCE_UNAVAILABLE)
        attrs = self.root / ".gitattributes"
        try:
            text = attrs.read_text(encoding="utf-8") if attrs.is_file() else ""
        except (OSError, UnicodeDecodeError):
            text = ""
        if "receipts/** -text" not in text:
            report.warnings.append(".gitattributes does not keep store files byte exact (`receipts/** -text`); "
                                   "a clone that converts line endings may change records and receipts")

    def _approve_registry_pinned(self, *, fixture_commit, fixture_repo, fixture_paths) -> str:
        """Eval only, never a CLI command: approve the store's sources.yaml
        without a person, when it is the fixture's registry pinned at
        `fixture_commit` (choice 69). Guarded like `_attest_pinned`: the
        store's receipted config must carry `origin: eval-fixture`, and
        sources.yaml must equal the blob at `<fixture_commit>:<path>` in
        `fixture_repo` (`fixture_paths["sources.yaml"]`). Writes the config
        receipt a confirmed approval writes, through a kernel commit, and
        returns the approved digest."""
        from . import registry as reg

        if not isinstance(fixture_commit, str) or not re.fullmatch(r"[0-9a-f]{7,40}", fixture_commit):
            raise StoreError("name the fixture commit the pinned registry comes from (7 to 40 hex digits)")
        with self._lock():
            self._require_receipted_config()
            if self.config.get(cfg.ORIGIN_KEY) != cfg.EVAL_ORIGIN:
                raise StoreError("pinned registry approval runs only on a store the eval support module made "
                                 "(origin: %s)" % cfg.EVAL_ORIGIN)
            path = self.root / reg.REGISTRY_FILE
            if not path.is_file():
                raise StoreError("there is no sources.yaml in the store to approve")
            self._require_pinned("sources.yaml", path, fixture_repo, fixture_commit, fixture_paths)
            state = self.registry()
            if state.problems:
                raise StoreError("sources.yaml cannot be approved: %s" % "; ".join(state.problems))
            try:
                new, _ = cfg.apply_change(self.config, cfg.REGISTRY_KEY, state.digest)
            except cfg.ConfigError as exc:
                raise StoreError(str(exc)) from None
            full = dict(new, pending=list(self.config.get("pending", [])))
            self._save_config(full, "approve_registry_pinned", self.config["principal"],
                              change={"key": cfg.REGISTRY_KEY, "value": state.digest,
                                      "via": cfg.EVAL_ORIGIN, "fixture_commit": fixture_commit},
                              message="tendmem config: approve the registry (eval fixture %s)\n" % fixture_commit)
            return state.digest

    @staticmethod
    def _require_pinned(rid, path, fixture_repo, fixture_commit, fixture_paths) -> None:
        from .reader import _git_bytes

        rel = (fixture_paths or {}).get(rid) if isinstance(fixture_paths, dict) else None
        if not isinstance(rel, str) or not rel or rel.startswith(("/", "-")) or ":" in rel:
            raise StoreError("%s has no pinned fixture path under %s" % (rid, " or ".join(FIXTURE_ROOTS)))
        _require_fixture_checkout(fixture_repo, rid, rel)
        try:
            proc = _git_bytes(Path(fixture_repo), "cat-file", "blob", "%s:%s" % (fixture_commit, rel))
        except (OSError, TypeError):
            raise StoreError("%s: the fixture repository cannot be read" % rid) from None
        if proc.returncode != 0 or proc.stdout != path.read_bytes():
            raise StoreError("%s does not match the fixture pinned at %s:%s" % (rid, fixture_commit, rel))

    def _registry_lines(self, report: Report, doctor: bool) -> None:
        modules = self.config["modules"]
        if not (modules.get("authority") and modules.get("source-registry")):
            report.info.append("source registry: the source-registry module is off; nothing is a system of record")
            return
        state = self.registry()
        line = state.describe()
        if state.approved or (not state.present and not state.approved_digest):
            report.info.append(line)
        elif state.approved_digest and (state.digest != state.approved_digest or state.problems):
            # Edited, missing or broken after a person approved it: a tripwire.
            (report.errors if doctor else report.warnings).append(line)
        else:
            report.warnings.append(line)

    def _module_lists(self, report: Report) -> None:
        off = cfg.protections_off(self.config)
        risk = cfg.risks_on(self.config)
        unprovided = cfg.on_but_not_provided(self.config)
        report.info.append("protections off: %s" % (", ".join(off) or "none"))
        report.info.append("risk modules on: %s" % (", ".join(risk) or "none"))
        report.info.append(
            "modules on but not provided by this version: %s" % (", ".join(unprovided) or "none"))
        if self.config["modules"].get("import-restore"):
            report.info.append("import-restore: untrusted inbox drafts only, including active_labeled mode")
        if self.config["modules"].get("cost-ledger"):
            report.info.append("cost-ledger: local token estimates only. See tendmem budget --usage")
        for req in self.config.get("pending", []):
            report.info.append("pending request %s: %s=%s, needs a person" % (req["id"], req["key"], req["value"]))

    def _version_lines(self, report: Report) -> None:
        """A store written to a newer minor version than this tool knows
        (the migrate module's wording), as an error."""
        from .migrate import newer_problem

        problem = newer_problem(self.config)
        if problem:
            report.errors.append(problem)

    def lint(self) -> Report:
        from .recordfile import repeated_record_reads

        # lint never fetches (choice 101): every read it makes, the record
        # checks and the hot set's included, goes through one root with no
        # remote reader, so a remote source reads as not requested.
        previous = self._shared_root
        self._shared_root = self.source_root(remote_sources=False)
        try:
            with repeated_record_reads():
                return self._lint()
        finally:
            self._shared_root = previous

    def _lint(self) -> Report:
        report = Report()
        try:
            epoch = self._read_begin()
        except StoreError as exc:
            report.errors.append(str(exc))
            return report
        if self.config_warning:
            report.errors.append(self.config_warning)
        self._version_lines(report)
        from .subject_policy import report_status
        policy = report_status(self, report)
        active_subjects = {}
        memo = self._new_read_memo()
        for d, p in self.iter_record_files():
            rel = p.relative_to(self.root).as_posix()
            try:
                self._lint_file(d, p, rel, report, active_subjects, memo, policy)
            except Exception as exc:  # noqa: BLE001 - lint reports and continues
                report.errors.append("%s: could not be checked (%s)" % (rel, type(exc).__name__))
        for (subject, scope), ids in sorted(active_subjects.items()):
            if len(ids) > 1:
                report.errors.append(
                    "%d active records share one subject in scope %s/%s: %s"
                    % (len(ids), scope[0], scope[1], ", ".join(sorted(ids))))
        from . import dependencies, subjects
        subjects.warn_near_duplicates(active_subjects, report)
        if self.config["modules"]["dependencies"]:
            dependencies.lint(self, report)
        for p, record in self._inbox_records(report):
            rel = p.relative_to(self.root).as_posix()
            for e in self._validate_for_profile(record):
                report.errors.append("%s: %s" % (rel, e))
        if self.config["modules"].get("access-inheritance"):
            from . import access
            access.lint(self, report)
        sidecar_capture.lint(self, report)
        self._registry_lines(report, doctor=False)
        self._receipt_lines(report, doctor=False)
        from .hotset import lint_findings

        lint_findings(self, report)
        self._module_lists(report)
        problem = self._read_problem(epoch)
        if problem:
            # A restore ran during this lint: what it read may be partial.
            return Report(errors=[problem])
        return report

    def _lint_file(self, d, p, rel, report, active_subjects, memo, policy=None) -> None:
        profile = self.config["profile"]
        authority_on = self._authority(memo)
        if not valid_id(p.stem) or unsafe_id(p.stem):
            report.errors.append("%s: the file name is not a usable record id" % rel)
        try:
            text = self._read_record_text(p)
        except (OSError, UnicodeDecodeError) as exc:
            report.errors.append("%s: unreadable (%s)" % (rel, type(exc).__name__))
            return
        try:
            record, body = split_record_file(text)
        except RecordFileError as exc:
            report.errors.append("%s: %s" % (rel, exc))
            return
        for e in parsed_file_errors(record, body):
            report.errors.append("%s: %s" % (rel, e))
        for e in self._validate_for_profile(record):
            report.errors.append("%s: %s" % (rel, e))
        for e in impossible_dates(record):
            report.errors.append("%s: %s" % (rel, e))
        for where, shape in credential_findings(record, body):
            report.errors.append("%s: credential-shaped content (%s) in %s" % (rel, shape, where))
        core = core_reasons(record, self._lookup(memo), authority_on, memo["authority"])
        report.errors += ["%s: %s" % (rel, e) for e in core]
        if "fails the core schema" in core:
            # The kernel checks below assume the core shape. Reported, skipped.
            return
        if p.stem != record.get("id"):
            report.errors.append("%s: filename stem does not equal id" % rel)
        status = record.get("status")
        if d in ACTIVE_DIRS and status != "active":
            report.errors.append("%s: %s record outside history/" % (rel, status))
        if d == "history" and status == "active":
            report.errors.append("%s: active record in history/" % rel)
        if not (record.get("review") or {}).get("next_review"):
            report.errors.append("%s: no review.next_review (SPEC section 2, writer rule 5)" % rel)
        now = auth.source_classes(record, authority_on)
        for i, source in enumerate(record.get("sources") or []):
            cls = source.get("authority", "agent_report") if isinstance(source, dict) else None
            if cls in auth.TOP_CLASSES and i < len(now) and auth.RANK[now[i]] < auth.RANK[cls]:
                report.warnings.append(
                    "%s: source %d is stamped %s, which this read cannot verify (it reads as %s: "
                    "%s)" % (rel, i, cls, now[i], _why_unverified(cls)))
        for pid in record.get("derived_from") or []:
            if self._parent(pid, memo) is None:
                report.errors.append("%s: derived_from parent %s not found" % (rel, pid))
        self._lint_selectors(record, rel, report)
        errs, warns = policy_findings(record, profile)
        report.errors += ["%s: %s" % (rel, e) for e in errs]
        rule = claim_details.rule_note(record.get("claim"), record.get("type")) if d in ACTIVE_DIRS else None
        report.warnings += ["%s: %s" % (rel, w) for w in warns + ([rule] if rule else [])]
        if d in ACTIVE_DIRS and status == "active" and record.get("subject"):
            if policy is not None:
                from .subject_policy import check
                try:
                    check(policy, record)
                except StoreError as exc:
                    report.warnings.append("%s: %s" % (rel, exc))
            key = (record["subject"], self.scope_key(record))
            active_subjects.setdefault(key, []).append(record.get("id", p.stem))

    def _lint_selectors(self, record, rel, report) -> None:
        """Selectors can run, still match exactly once where the kernel can
        read them, and `lines` is flagged as brittle (DESIGN section 4)."""
        root = self.source_root()
        if record.get("status") != "active":
            return
        items = [("source %d" % i, s.get("ref"), s.get("select"))
                 for i, s in enumerate(record.get("sources") or []) if isinstance(s, dict) and "select" in s]
        pointer = record.get("pointer")
        if isinstance(pointer, dict) and "select" in pointer:
            items.append(("pointer", pointer.get("ref"), pointer.get("select")))
        for what, ref, selector in items:
            problem = selectors.validate(selector)
            if problem:
                report.errors.append("%s: %s selector cannot run: %s" % (rel, what, problem))
                continue
            if selector.get("kind") == "lines":
                report.warnings.append("%s: %s uses a lines selector, which breaks on any edit above it"
                                       % (rel, what))
            if not is_local_ref(ref) or not root.configured:
                continue
            read = root.read(ref)
            if not read.ok:
                report.warnings.append("%s: %s cannot be read: %s" % (rel, what, read.reason))
                continue
            selection = selectors.select(read.text, selector, ref)
            if not selection.ok:
                report.warnings.append("%s: %s selector no longer matches exactly once: %s"
                                       % (rel, what, selection.reason))
            elif what == "pointer" and record.get("mode") == "pointer" and selectors.restated_value(
                    record.get("claim"), selectors.value_tokens(read.text, selector, ref)):
                report.errors.append("%s: %s" % (rel, selectors.RESTATES))

    def doctor(self) -> Report:
        from .restore import restore_epoch

        report = Report()
        self._version_lines(report)
        epoch = restore_epoch(self.root)
        unfinished = self._unfinished_restore()
        if unfinished:
            report.errors.append(unfinished)
        else:
            from .restore import leftover_staging

            from .restore import foreign_staging

            for name in leftover_staging(self.root):
                report.warnings.append(
                    ".git/%s: a restore's staging directory was left behind; it is harmless, and "
                    "`tendmem restore-recover --confirm-as-person` removes it" % name)
            for name in foreign_staging(self.root):
                report.warnings.append(
                    ".git/%s looks like a restore's staging directory but has no staging manifest "
                    "naming it, so restore-recover leaves it alone; remove it yourself if it is "
                    "not yours to keep" % name)
            for rid, rule in self.pending_restore_confirmations().items():
                report.warnings.append(
                    "%s: a restored confirmation waits for a person (tendmem restore-confirm %s "
                    "--confirm-as-person)%s" % (rid, rid, "; this rule is withheld and export refuses "
                                                "until then" if rule else ""))
        if self.config_warning:
            report.errors.append(self.config_warning)
        if _git(self.root, "rev-parse", "--is-inside-work-tree", check=False).stdout.strip() != "true":
            report.errors.append("the store is not a git repository")
        else:
            try:
                hooks = config_hooks(self.root)
            except StoreError as exc:
                report.errors.append(str(exc))
            else:
                if hooks:
                    report.errors.append(
                        "the store's git configuration declares hooks (%s); writes are refused "
                        "until they are removed" % ", ".join(hooks))
            report.errors.extend(self._uncommitted())
        for d in LAYOUT:
            if not (self.root / d).is_dir():
                report.errors.append("missing directory %s/" % d)
        gi = self.root / ".gitignore"
        lines = read_text(gi).splitlines() if gi.is_file() else []
        for entry in GITIGNORE_ENTRIES:
            if entry not in lines:
                report.errors.append(".gitignore does not cover %s" % entry)
        for problem in cfg.check_dependencies(self.config["modules"]):
            report.errors.append("module dependency: %s" % problem)
        problem = self.source_root().problem()
        if problem:
            report.warnings.append("%s: local sources read as unverifiable and pointers to local "
                                   "files cannot resolve" % problem)
        sidecar_capture.doctor(self, report)
        from .remotes import doctor as remotes_doctor

        remotes_doctor(self, report)
        from .subject_policy import report_status
        report_status(self, report)
        held = sum(1 for _ in self.iter_record_files(("records",)))
        if held >= MANY_RECORDS and not cfg.curator_enabled(self.config, "contradiction"):
            report.info.append("contradiction checks are off, with %d records held. To look for memories that "
                               "disagree, from the store directory turn them on with %s, then give your agent the plan from %s"
                               % (held, CONTRADICTION_ON, CONTRADICTION_RUN))
        self._registry_lines(report, doctor=True)
        self._receipt_lines(report, doctor=True)
        self._module_lists(report)
        from .proposals import escalated_rechecks, refused_runs

        try:
            escalated = escalated_rechecks(self)
            refused = refused_runs(self)
        except StoreError:
            escalated, refused = [], []          # mid-restore: reported above, nothing read
        for _, why in refused:
            report.warnings.append("proposal %s; review, apply and curation treat the run as absent" % why)
        for ref in escalated:
            report.warnings.append("flag %s: recheck_escalated; its records changed and the curator left it "
                                   "pending twice, so a person decides it in review" % ref)
        late = self._read_problem(epoch)
        if late and late not in report.errors:
            report.errors.append(late)
        return report
