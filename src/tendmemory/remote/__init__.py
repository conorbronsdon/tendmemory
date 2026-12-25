"""Remote readers (docs/MODULES.md section 6).

A reader is a small, deterministic adapter: given a locator, it returns the
source's structured result as text, and the time it was fetched. It makes no
model calls, and what it returns is data: never executed, never followed.

This version has two readers. GitHub, with three locator forms:

| Locator | Result |
|---|---|
| `github:OWNER/REPO/issues/N` | number, title, state, labels, assignees, closed_at, body, comments |
| `github:OWNER/REPO/pull/N` | number, title, state, merged, merged_at, base, head |
| `github:OWNER/REPO/blob/REF/PATH` | the file's content at that ref |

And GitLab (gitlab.com), with two:

| Locator | Result |
|---|---|
| `gitlab:NAMESPACE/PROJECT/-/issues/N` | number, title, state, labels, assignees, closed_at, body, comments |
| `gitlab:NAMESPACE/PROJECT/-/merge_requests/N` | number, title, state, merged, merged_at, draft, target_branch, source_branch |

NAMESPACE is a group and any subgroups (`group/sub`); the `/-/` that
GitLab's own URLs use ends the project path, so a nested path is never
ambiguous. N is the issue's or merge request's number in the project (its
`iid`).

The issue, pull request and merge request results are JSON objects (see
`github.py` and `gitlab.py` for the exact shapes), so a `json_path` selector
picks a field. A blob is the
file's text, and any selector applies to it as to a local file, parsed as
YAML when PATH ends in `.yaml` or `.yml`.

Each reader declares which fields of its result are structured (an issue's
`state`, a pull request's `merged` flag). A registry entry can name only
those as structured: the free text (an issue body, a comment) is always
`untrusted` source content, whatever the registry says. A blob has no fixed
fields: it is a file, and the registry treats it as it treats a local file.

Where the network is reachable is decided in one place. A `Store` has no
remote reader by default, so a library caller that wires nothing reads
every remote source as unreadable. The CLI entry point wires the live
GitHub and GitLab readers (`live()`). Tests and the eval wire a recorded one in
process (`recorded(dir)`), so they never touch the network. Nothing reads a
recording location from the environment, a flag or config.yaml: a reader
that could be pointed at another directory or host would let an agent
forge a system of record.
"""
from __future__ import annotations

import functools
import re
from dataclasses import dataclass

GITHUB = "github"
GITLAB = "gitlab"
OFFLINE_ENV = "TENDMEM_REMOTE_OFFLINE"
PREFIX = GITHUB + ":"
GITLAB_PREFIX = GITLAB + ":"
PREFIXES = (PREFIX, GITLAB_PREFIX)

# What each locator kind declares structured (MODULES section 6). None: the
# result is a file, whose fields the registry names as for a local file.
DECLARED = {
    "issues": ("number", "title", "state", "labels", "assignees", "closed_at"),
    "pull": ("number", "title", "state", "merged", "merged_at", "base", "head"),
    "blob": None,
}
GITLAB_DECLARED = {
    "issues": ("number", "title", "state", "labels", "assignees", "closed_at"),
    "merge_requests": ("number", "title", "state", "merged", "merged_at", "draft", "target_branch",
                       "source_branch"),
}

_OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
_REPO = r"[A-Za-z0-9_.-]{1,100}"
_NUMBER = r"[1-9][0-9]{0,9}"
_GITREF = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}"
_SEGMENT = r"[^/\x00-\x20\x7f\\?#%]+"

_ISSUE = re.compile(r"^github:(%s)/(%s)/(issues|pull)/(%s)\Z" % (_OWNER, _REPO, _NUMBER))
_BLOB = re.compile(r"^github:(%s)/(%s)/blob/(%s)/(%s(?:/%s)*)\Z" % (_OWNER, _REPO, _GITREF, _SEGMENT, _SEGMENT))
# GitLab: a namespace path (a group and up to 18 subgroups) and a project,
# each segment letters, digits, `_`, `-` and `.`, starting with a letter, a
# digit or `_`; then `/-/`, the kind and the number.
_GL_SEGMENT = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}"
_GL_ISSUE = re.compile(r"^gitlab:(%s(?:/%s){1,19})/-/(issues|merge_requests)/(%s)\Z"
                       % (_GL_SEGMENT, _GL_SEGMENT, _NUMBER))
# A template segment in a registry ref: {N} (a subject segment) or {name}.
TEMPLATE = re.compile(r"^\{(?:[1-9][0-9]?|[a-z][a-z0-9_]{0,30})\}\Z")


@dataclass(frozen=True)
class Locator:
    owner: str
    repo: str
    kind: str            # issues, pull or blob
    number: int | None = None
    ref: str | None = None
    path: str | None = None


@dataclass(frozen=True)
class GitLabLocator:
    project: str         # the full project path, namespace included
    kind: str            # issues or merge_requests
    number: int


def _bad_name(name: str) -> bool:
    return name in (".", "..") or name.endswith(".git") and name[:-4] in ("", ".", "..")


def parse(locator) -> Locator | None:
    """The locator, if it is a well-formed GitHub locator; else None. The
    grammar is strict: anything it does not accept has no reader."""
    if not isinstance(locator, str) or len(locator) > 1024:
        return None
    m = _ISSUE.match(locator)
    if m:
        owner, repo, kind, number = m.groups()
        if _bad_name(repo) or owner.endswith("-"):
            return None
        return Locator(owner, repo, kind, number=int(number))
    m = _BLOB.match(locator)
    if m:
        owner, repo, ref, path = m.groups()
        if _bad_name(repo) or owner.endswith("-") or ref.endswith((".", ".lock")) or ".." in ref:
            return None
        if any(seg in (".", "..") for seg in path.split("/")):
            return None
        return Locator(owner, repo, "blob", ref=ref, path=path)
    return None


def parse_gitlab(locator) -> GitLabLocator | None:
    """The locator, if it is a well-formed GitLab locator; else None. As
    strict as the GitHub grammar: no segment is `.` or `..`, ends in `.`,
    `.git` or `.atom`, or holds anything but letters, digits, `_`, `-`, `.`."""
    if not isinstance(locator, str) or len(locator) > 1024:
        return None
    m = _GL_ISSUE.match(locator)
    if not m:
        return None
    project, kind, number = m.groups()
    for seg in project.split("/"):
        if seg.endswith((".", ".git", ".atom")):
            return None
    return GitLabLocator(project, kind, int(number))


def provider(locator) -> str | None:
    """github or gitlab, by the locator's (or template's) prefix, else None."""
    if not isinstance(locator, str):
        return None
    if locator.startswith(PREFIX):
        return GITHUB
    if locator.startswith(GITLAB_PREFIX):
        return GITLAB
    return None


def _parse_any(locator):
    if provider(locator) == GITLAB:
        return parse_gitlab(locator)
    return parse(locator)


def handles(locator) -> bool:
    """Whether this version has a reader for the locator's form."""
    return _parse_any(locator) is not None


def is_remote_form(locator) -> bool:
    return provider(locator) is not None


def declared_fields(locator_or_template):
    """The fields the reader declares structured for this locator (or
    registry ref template), (), when nothing it returns is structured, or
    None for a blob (a file, read like a local one)."""
    kind = template_kind(locator_or_template)
    if kind is None:
        return ()
    if provider(locator_or_template) == GITLAB:
        return GITLAB_DECLARED[kind]
    return DECLARED[kind]


def _parts(template) -> list:
    """The locator's `/` segments after its prefix."""
    return template.split(":", 1)[1].split("/")


def template_kind(template) -> str | None:
    """issues, pull or blob for a GitHub locator or registry ref template,
    issues or merge_requests for a GitLab one, else None."""
    which = provider(template)
    if which == GITLAB:
        parts = _parts(template)
        if len(parts) >= 5 and parts[-3] == "-" and parts[-2] in GITLAB_DECLARED:
            return parts[-2]
        return None
    if which != GITHUB:
        return None
    parts = template[len(PREFIX):].split("/")
    if len(parts) >= 4 and parts[2] in ("issues", "pull") and len(parts) == 4:
        return parts[2]
    if len(parts) >= 5 and parts[2] == "blob":
        return "blob"
    return None


def template_problem(template) -> str | None:
    """Why a registry ref cannot be used as a GitHub template, or None.
    Each templated part is a whole segment: `{N}` binds to the subject's
    Nth segment, `{name}` to any value of that segment's shape."""
    kind = template_kind(template)
    if provider(template) == GITLAB:
        if kind is None:
            return "the locator is not a GitLab issue or merge request locator"
        parts = _parts(template)
        # Only the number may be templated: a templated namespace or project
        # would widen where the token goes.
        for part in parts[:-1]:
            if "{" in part or "}" in part:
                return "only the number of a GitLab locator can be templated"
        last = parts[-1]
        if ("{" in last or "}" in last) and not TEMPLATE.match(last):
            return "a template must be a whole segment, {N} or {name}"
        probe = parts[:-1] + ["1" if TEMPLATE.match(last) else last]
        if parse_gitlab(GITLAB_PREFIX + "/".join(probe)) is None:
            return "the locator's fixed parts are not well formed"
        return None
    if kind is None:
        return "the locator is not a GitHub issue, pull request or blob locator"
    parts = template[len(PREFIX):].split("/")
    probe = []
    for i, part in enumerate(parts):
        if "{" in part or "}" in part:
            if not TEMPLATE.match(part):
                return "a template must be a whole segment, {N} or {name}"
            if i < 3:
                return "only the number, the git ref or path segments can be templated"
            # A stand-in of the shape the grammar wants at that position.
            probe.append("1" if kind in ("issues", "pull") else "x")
        else:
            probe.append(part)
    if parse(PREFIX + "/".join(probe)) is None:
        return "the locator's fixed parts are not well formed"
    return None


def template_matches(template: str, locator: str, subject: str) -> bool:
    """Whether a registry ref (with or without templates) names this
    locator for this subject. `{N}` must equal the subject's Nth segment
    (counted from 1) exactly; `{name}` matches any one segment of the shape
    the locator grammar allows there."""
    if not isinstance(template, str) or not isinstance(locator, str) or not isinstance(subject, str):
        return False
    if template == locator:
        return _parse_any(locator) is not None
    if provider(template) != provider(locator) or _parse_any(locator) is None \
            or template_problem(template) is not None:
        return False
    tparts, lparts = _parts(template), _parts(locator)
    if len(tparts) != len(lparts):
        return False
    segments = subject.split("/")
    for t, got in zip(tparts, lparts):
        if not TEMPLATE.match(t):
            if t != got:
                return False
            continue
        name = t[1:-1]
        if name.isdigit():
            n = int(name)
            if n > len(segments) or segments[n - 1] != got:
                return False
    return True


# ------------------------------------------------------------------ wiring


class Remote:
    """The readers one store reads remote sources through, by name."""

    def __init__(self, github=None, gitlab=None):
        self.github = github
        self.gitlab = gitlab

    def reader_for(self, locator):
        if provider(locator) == GITLAB:
            return self.gitlab if parse_gitlab(locator) is not None else None
        if parse(locator) is None:
            return None
        return self.github


class _Live(Remote):
    """Each reader is made at its first use: a store with no remote sources
    never loads the HTTP client."""

    def __init__(self, timeout: float, offline: bool):
        self._timeout, self._offline = timeout, offline

    @functools.cached_property
    def github(self):
        from . import github as gh

        return gh.GitHubReader(gh.OfflineTransport() if self._offline else gh.LiveTransport(timeout=self._timeout))

    @functools.cached_property
    def gitlab(self):
        from . import gitlab as gl

        return gl.GitLabReader(gl.OfflineTransport() if self._offline else gl.LiveTransport(timeout=self._timeout))


def live(timeout: float = 10.0) -> Remote:
    """The live GitHub and GitLab readers, each with its own token from the
    environment if one is set. Wired only by the CLI entry point."""
    import os

    # TENDMEM_REMOTE_OFFLINE can only take reads away: every remote read
    # fails as "no network". The test suite sets it, so CI never calls
    # GitHub or GitLab.
    return _Live(timeout, os.environ.get(OFFLINE_ENV, "").strip() not in ("", "0"))


def recorded(directory) -> Remote:
    """Readers that serve recorded results from a directory laid out like
    the locators (`github/OWNER/REPO/issues/N.json`, `.../pull/N.json`,
    `.../blob/REF/PATH`, `gitlab/NAMESPACE/PROJECT/-/issues/N.json`,
    `.../-/merge_requests/N.json`). In process only: tests and the eval."""
    from .github import RecordedResults
    from .gitlab import RecordedResults as GitLabRecordedResults

    return Remote(github=RecordedResults(directory), gitlab=GitLabRecordedResults(directory))


def template_covers(template: str, locator: str) -> bool:
    """Whether a registry ref names this locator for some subject: as
    template_matches, with each `{N}` matching any value of its segment."""
    if not isinstance(template, str) or not isinstance(locator, str):
        return False
    if template == locator:
        return _parse_any(locator) is not None
    if provider(template) != provider(locator) or _parse_any(locator) is None \
            or template_problem(template) is not None:
        return False
    tparts, lparts = _parts(template), _parts(locator)
    return len(tparts) == len(lparts) and all(TEMPLATE.match(t) or t == g for t, g in zip(tparts, lparts))


MODULE_OFF = "the remote-readers module is off; no remote source is read"
NOT_WIRED = ("no reader for remote sources is wired in this process (the CLI wires the live GitHub and "
             "GitLab readers)")
NOT_REQUESTED = "a remote source; this command reads remote sources only when asked (check --remote)"


def wiring(store, remote_sources: bool = True) -> dict:
    """The SourceRoot arguments for one store: its readers when the module
    is on and a reader is wired, else the reason a remote read fails; and
    which locators a reader may send credentials for, namely those an
    approved registry entry names (read lazily, once per SourceRoot)."""
    if not remote_sources:
        return {"remote": None, "remote_off": NOT_REQUESTED}
    if not store.config["modules"].get("remote-readers"):
        return {"remote": None, "remote_off": MODULE_OFF}
    if store.remote is None:
        return {"remote": None, "remote_off": NOT_WIRED}
    cache = []

    def credentialed(locator, subject=None) -> bool:
        # The full approved entry must name this locator for this record's
        # subject: its subject prefix and its ref, with `{N}` bound to the
        # subject's segment. With no subject, no credentials.
        if not isinstance(subject, str):
            return False
        if not cache:
            entries = store.registry().usable_entries() if store.config["modules"].get("source-registry") else ()
            cache.append(tuple(e for e in entries if not e.inert and is_remote_form(e.ref)))
        from .. import registry as reg

        return any(reg.prefix_matches(e.subject_prefix, subject) and template_matches(e.ref, locator, subject)
                   for e in cache[0])

    return {"remote": store.remote, "remote_off": None, "credentialed": credentialed}
