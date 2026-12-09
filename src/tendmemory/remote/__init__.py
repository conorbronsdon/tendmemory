"""Remote readers (docs/MODULES.md section 6).

A reader is a small, deterministic adapter: given a locator, it returns the
source's structured result as text, and the time it was fetched. It makes no
model calls, and what it returns is data: never executed, never followed.

This version has one reader, GitHub, with three locator forms:

| Locator | Result |
|---|---|
| `github:OWNER/REPO/issues/N` | number, title, state, labels, assignees, closed_at, body, comments |
| `github:OWNER/REPO/pull/N` | number, title, state, merged, merged_at, base, head |
| `github:OWNER/REPO/blob/REF/PATH` | the file's content at that ref |

The issue and pull request results are JSON objects (see `github.py` for
the exact shape), so a `json_path` selector picks a field. A blob is the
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
GitHub reader (`live()`). Tests and the eval wire a recorded one in
process (`recorded(dir)`), so they never touch the network. Nothing reads a
recording location from the environment, a flag or config.yaml: a reader
that could be pointed at another directory or host would let an agent
forge a system of record.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

GITHUB = "github"
OFFLINE_ENV = "TENDMEM_REMOTE_OFFLINE"
PREFIX = GITHUB + ":"

# What each locator kind declares structured (MODULES section 6). None: the
# result is a file, whose fields the registry names as for a local file.
DECLARED = {
    "issues": ("number", "title", "state", "labels", "assignees", "closed_at"),
    "pull": ("number", "title", "state", "merged", "merged_at", "base", "head"),
    "blob": None,
}

_OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
_REPO = r"[A-Za-z0-9_.-]{1,100}"
_NUMBER = r"[1-9][0-9]{0,9}"
_GITREF = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}"
_SEGMENT = r"[^/\x00-\x20\x7f\\?#%]+"

_ISSUE = re.compile(r"^github:(%s)/(%s)/(issues|pull)/(%s)$" % (_OWNER, _REPO, _NUMBER))
_BLOB = re.compile(r"^github:(%s)/(%s)/blob/(%s)/(%s(?:/%s)*)$" % (_OWNER, _REPO, _GITREF, _SEGMENT, _SEGMENT))
# A template segment in a registry ref: {N} (a subject segment) or {name}.
TEMPLATE = re.compile(r"^\{(?:[1-9][0-9]?|[a-z][a-z0-9_]{0,30})\}$")


@dataclass(frozen=True)
class Locator:
    owner: str
    repo: str
    kind: str            # issues, pull or blob
    number: int | None = None
    ref: str | None = None
    path: str | None = None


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


def handles(locator) -> bool:
    """Whether this version has a reader for the locator's form."""
    return parse(locator) is not None


def is_remote_form(locator) -> bool:
    return isinstance(locator, str) and locator.startswith(PREFIX)


def declared_fields(locator_or_template):
    """The fields the reader declares structured for this locator (or
    registry ref template), (), when nothing it returns is structured, or
    None for a blob (a file, read like a local one)."""
    kind = template_kind(locator_or_template)
    if kind is None:
        return ()
    return DECLARED[kind]


def template_kind(template) -> str | None:
    """issues, pull or blob for a GitHub locator or a registry ref template
    whose fixed parts are well formed, else None."""
    if not isinstance(template, str) or not template.startswith(PREFIX):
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
        return parse(locator) is not None
    if parse(locator) is None or template_problem(template) is not None:
        return False
    tparts, lparts = template[len(PREFIX):].split("/"), locator[len(PREFIX):].split("/")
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

    def __init__(self, github=None):
        self.github = github

    def reader_for(self, locator):
        if parse(locator) is None:
            return None
        return self.github


def live(timeout: float = 10.0) -> Remote:
    """The live GitHub reader, with a token from the environment if one is
    set. Wired only by the CLI entry point."""
    import os

    from .github import GitHubReader, LiveTransport, OfflineTransport

    # TENDMEM_REMOTE_OFFLINE can only take reads away: every remote read
    # fails as "no network". The test suite sets it, so CI never calls GitHub.
    if os.environ.get(OFFLINE_ENV, "").strip() not in ("", "0"):
        return Remote(github=GitHubReader(OfflineTransport()))
    return Remote(github=GitHubReader(LiveTransport(timeout=timeout)))


def recorded(directory) -> Remote:
    """Readers that serve recorded results from a directory laid out like
    the locators (`github/OWNER/REPO/issues/N.json`, `.../pull/N.json`,
    `.../blob/REF/PATH`). In process only: tests and the eval."""
    from .github import RecordedResults

    return Remote(github=RecordedResults(directory))


def template_covers(template: str, locator: str) -> bool:
    """Whether a registry ref names this locator for some subject: as
    template_matches, with each `{N}` matching any value of its segment."""
    if not isinstance(template, str) or not isinstance(locator, str):
        return False
    if template == locator:
        return parse(locator) is not None
    if parse(locator) is None or template_problem(template) is not None:
        return False
    tparts, lparts = template[len(PREFIX):].split("/"), locator[len(PREFIX):].split("/")
    return len(tparts) == len(lparts) and all(TEMPLATE.match(t) or t == g for t, g in zip(tparts, lparts))


MODULE_OFF = "the remote-readers module is off; no remote source is read"
NOT_WIRED = "no reader for remote sources is wired in this process (the CLI wires the live GitHub reader)"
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
