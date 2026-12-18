"""The `ci` module (docs/MODULES.md section 17): `impact` and `check --since`
as a pre-push hook and a GitHub Action, with a report for a pull request.

Three commands, all behind `tendmem ci`:

- `report --base REF`: the records whose selected spans the diff from REF to
  the head commit changes, as markdown: each record's id, its read state and
  whether a proposal for it is open. No claim text, locator or quote, because
  the people who can read a pull request are not always the people who can
  read the store. `--with-text` is for teams where the two audiences match;
  it adds each open proposal's diff, and this version has no proposals yet,
  so it adds a line saying so. Exit codes are those of `impact --ci`
  (DESIGN section 5): 0 nothing affected, 1 affected records with no
  accepted proposal, 2 a configuration error.
- `pre-push`: what the hook runs. It reads git's pre-push lines from
  standard input and runs the same comparison for every ref being pushed,
  from what the remote has to what is pushed; for the ref at HEAD it also
  runs `check --since`, which records the last check of the records whose
  span changed. The exit code is the worst of the refs', so a push that
  changes a span some record selects stops with 1 until someone looks.
- `install-hook`: writes `.git/hooks/pre-push` (wherever git keeps hooks for
  the source repository) to run `tendmem ci pre-push` against this store.
  It refuses a source repository inside the store, and an existing hook it
  did not write, unless `--force`.

Nothing here applies anything or changes a record. The Action, in
`ci/github-action/action.yml`, runs `report` and fails the job on exit 1 or 2.
"""
from __future__ import annotations

import os
import re
import shlex
import stat
import tempfile
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .store import Store, StoreError

EXIT_NONE, EXIT_AFFECTED, EXIT_CONFIG = 0, 1, 2
ZERO = "0" * 40
_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_REMOTE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
HOOK_MARK = "# tendmem ci pre-push hook"
HOOK_HEADER = "#!/bin/sh" + chr(10) + HOOK_MARK + chr(10)
NO_PROPOSALS = "no proposal can be open in this version: the curator and apply path is not built"


def _git(repo, *args) -> subprocess.CompletedProcess:
    from .store import git_env

    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=git_env())


def _regular_or_absent(path: Path, what: str) -> None:
    """Refuse a destination that is a link (dangling ones included) or
    anything but a regular file: writing through it would land elsewhere."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise StoreError("%s %s is a link or not a regular file; refusing to write through it" % (what, path))


def replace_file(path, text: str, what: str) -> Path:
    """Write `text` to `path` through a fresh file in the same directory,
    then rename it into place, so the write never follows a link there."""
    path = Path(path)
    _regular_or_absent(path, what)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=chr(10)) as fh:
            fh.write(text)
        _regular_or_absent(path, what)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def open_proposals(store: Store) -> dict:
    """Record id -> open proposal ids. Empty in this version (no proposals
    exist until the curator and apply path lands); the report says so."""
    return {}


@dataclass
class Report:
    base: str | None = None
    head: str | None = None
    exit_code: int = EXIT_NONE
    affected: list = field(default_factory=list)      # [{"id", "state", "proposal"}]
    unreadable: list = field(default_factory=list)    # [{"id", "end"}]
    error: str | None = None
    notes: list = field(default_factory=list)

    def markdown(self, with_text: bool = False) -> str:
        lines = ["### Memory impact", ""]
        if self.error:
            lines += ["Configuration error: %s" % self.error, ""]
            return "\n".join(lines) + "\n"
        lines.append("Compared %s to %s: %d records with a changed span, %d could not be read."
                     % ((self.base or "?")[:12], (self.head or "?")[:12], len(self.affected), len(self.unreadable)))
        lines.append("")
        if self.affected:
            lines += ["| Record | Read state | Proposal |", "|---|---|---|"]
            for a in self.affected:
                lines.append("| `%s` | %s | %s |" % (a["id"], a["state"], a["proposal"] or "none open"))
            lines.append("")
        for u in self.unreadable:
            lines.append("- could not read a source of `%s` at %s" % (u["id"], u["end"]))
        if with_text:
            lines += ["", "Proposal diffs: " + NO_PROPOSALS]
        for n in self.notes:
            lines.append("- note: %s" % n)
        return "\n".join(lines).rstrip("\n") + "\n"


def report(store: Store, base: str, head: str = "HEAD", repo=None) -> Report:
    """impact --ci for one range, as a Report."""
    from . import config as cfg
    from .checking import diff_spans

    try:
        found = diff_spans(store, base, head, repo)
    except (StoreError, cfg.ConfigError, ValueError) as exc:
        return Report(base=base, head=head, exit_code=EXIT_CONFIG, error=str(exc))
    proposals = open_proposals(store)
    out = Report(found.base, found.head)
    for a in found.affected:
        open_ = proposals.get(a.id)
        out.affected.append({"id": a.id, "state": a.state, "proposal": ", ".join(open_) if open_ else None})
    out.unreadable = [{"id": u["id"], "end": u["end"]} for u in found.unreadable]
    # Exit 1 when an affected record has no accepted proposal. None can be
    # accepted in this version, so every affected record counts.
    out.exit_code = EXIT_AFFECTED if out.affected else EXIT_NONE
    return out


# -------------------------------------------------------------- pre-push


def _source_repo(store: Store, repo=None) -> Path:
    root = Path(repo).resolve() if repo is not None else store.source_root().root
    if root is None:
        raise StoreError("no source_root is configured for this store")
    return root


def _base_for_new_ref(repo: Path, local_sha: str, remote: str) -> str | None:
    """For a ref the remote does not have yet: the one commit where what is
    pushed leaves what the remote already has, or None when there is not
    exactly one (nothing to compare against)."""
    if not _SHA.match(local_sha) or not _REMOTE.match(remote):
        return None
    proc = _git(repo, "rev-list", "--boundary", local_sha, "--not", "--remotes=%s" % remote)
    if proc.returncode != 0:
        return None
    boundary = sorted({line[1:].strip() for line in proc.stdout.decode("ascii", "replace").splitlines()
                       if line.startswith("-")})
    return boundary[0] if len(boundary) == 1 else None


def pre_push(store: Store, lines, remote: str = "origin", repo=None) -> tuple:
    """(exit code, [Report]) for git's pre-push input lines
    `<local ref> <local sha> <remote ref> <remote sha>`."""
    from .checking import check_since

    try:
        source = _source_repo(store, repo)
    except StoreError as exc:
        return EXIT_CONFIG, [Report(exit_code=EXIT_CONFIG, error=str(exc))]
    head = _git(source, "rev-parse", "--verify", "--quiet", "HEAD").stdout.decode("ascii", "replace").strip()
    worst, reports = EXIT_NONE, []
    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            continue
        _, local_sha, _, remote_sha = parts
        if not _SHA.match(local_sha) or not _SHA.match(remote_sha):
            continue
        if local_sha == ZERO:
            continue   # a deleted ref changes no span
        base = remote_sha if remote_sha != ZERO else _base_for_new_ref(source, local_sha, remote)
        if base is None:
            r = Report(head=local_sha, notes=["%s: no commit the remote has to compare with; nothing checked"
                                              % local_sha[:12]])
            reports.append(r)
            continue
        r = report(store, base, local_sha, repo)
        if r.exit_code != EXIT_CONFIG and local_sha == head:
            try:
                check_since(store, base, repo)
            except StoreError as exc:
                r.notes.append("check --since did not run: %s" % exc)
        reports.append(r)
        worst = max(worst, r.exit_code)
    return worst, reports


def hook_text(store_root: Path, command: str = "tendmem") -> str:
    return (HOOK_HEADER + "# Runs memory impact on every push. Written by `tendmem ci install-hook`.\n"
            "exec %s --store %s ci pre-push --remote \"$1\"\n"
            % (command, shlex.quote(Path(store_root).as_posix())))


def install_hook(store: Store, repo=None, force: bool = False, command: str = "tendmem") -> Path:
    """Write the pre-push hook into the source repository's hooks directory."""
    source = _source_repo(store, repo)
    try:
        Path(source).resolve().relative_to(store.root)
        raise StoreError("the source repository is inside the store; the hook belongs to the code repository")
    except ValueError:
        pass
    proc = _git(source, "rev-parse", "--git-path", "hooks")
    if proc.returncode != 0:
        raise StoreError("the source root is not a git work tree")
    hooks = Path(proc.stdout.decode("utf-8", "replace").strip())
    if not hooks.is_absolute():
        hooks = source / hooks
    try:
        hooks.resolve().relative_to(store.root)
        raise StoreError("the hooks directory is inside the store")
    except ValueError:
        pass
    path = hooks / "pre-push"
    # Ours only when it starts with exactly the header tendmem writes; a
    # link that points nowhere still counts as a hook that exists.
    if os.path.lexists(path) and not force:
        try:
            with open(path, "rb") as fh:
                head = fh.read(len(HOOK_HEADER.encode("utf-8")))
        except OSError:
            head = b""
        if head != HOOK_HEADER.encode("utf-8"):
            raise StoreError("a pre-push hook that tendmem did not write exists at %s; pass --force to replace it"
                             % path)
    hooks.mkdir(parents=True, exist_ok=True)
    # Never through a link, even with --force, and never in place: a fresh
    # file renamed over the old hook.
    replace_file(path, hook_text(store.root, command), "the pre-push hook")
    os.chmod(path, 0o755)
    return path
