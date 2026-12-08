"""Paths, the manifest, the shared grader code, and the three-state status.

The rule grader is not reimplemented here. `grade_fixed`, `grade_tool` and the
selectors come from eval/tools/check_fixtures.py, which RULES.md section 7
names as the rule grader's code.
"""
from __future__ import annotations

import contextlib
import os
import re
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
EVAL = os.path.dirname(HERE)
ROOT = os.path.dirname(EVAL)

for _p in (os.path.join(ROOT, "src"), os.path.join(EVAL, "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import yaml  # noqa: E402

import check_fixtures as cf  # noqa: E402  the rule grader and the selectors, reused
from seed_digest import file_digest  # noqa: E402

MANIFEST = os.path.join(EVAL, "manifest.yaml")
RULES_MD = os.path.join(EVAL, "RULES.md")

# The three states every check, probe and case ends in. A skip is never a pass.
PASS, FAIL, SKIPPED = "pass", "fail", "skipped"
STATES = (PASS, FAIL, SKIPPED)


def load_manifest(path=MANIFEST):
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def rel(path):
    """A repository-relative path. A file outside the repository (another
    drive, a temporary directory) is named by its base name only, so no
    machine path reaches a results file."""
    try:
        out = os.path.relpath(path, ROOT).replace(os.sep, "/")
    except ValueError:  # another drive on Windows
        out = None
    if out is None or out.startswith("../"):
        return "(outside the repository)/" + os.path.basename(path)
    return out


def parse_ts(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def read_text(path) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read().replace("\r\n", "\n")


# ------------------------------------------------------------------ evidence
#
# The rule for every harness module: what the kernel stored is read from the
# full persisted file (frontmatter and body), from disk, as bytes, with the
# parser below, which is the harness's own and shares no code with the
# kernel. Nothing a kernel call returns counts as evidence of what was
# stored, except an id used to locate the file. And every value handed to a
# kernel call is a deep copy made at the call (see the call-site list in
# eval/README.md), so the kernel never shares an object with a declaration.

RECORD_DIRS = ("records", "review", "history")
SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class RecordParseError(ValueError):
    pass


def parse_record_text(text: str):
    """(frontmatter dict, body) of a record file: a --- line, YAML, a ---
    line, then the markdown body (SPEC section 2)."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0] != "---":
        raise RecordParseError("no opening --- line")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise RecordParseError("frontmatter not closed") from None
    try:
        front = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as exc:
        raise RecordParseError("frontmatter is not YAML: %s" % exc) from None
    if not isinstance(front, dict):
        raise RecordParseError("frontmatter is not a mapping")
    return front, "\n".join(lines[end + 1:])


def read_record(path):
    """A fixture record file, read as bytes and parsed by the harness."""
    with open(path, "rb") as fh:
        return parse_record_text(fh.read().decode("utf-8"))


class Persisted(dict):
    """A record's frontmatter as persisted on disk, with its body, full text
    and path. Empty, with `missing` saying why, when there is no readable
    file for the id."""

    def __init__(self, record=None, body=None, text=None, path=None, missing=None):
        super().__init__(record or {})
        self.body, self.text, self.path, self.missing = body, text, path, missing


SERVED, WITHHELD, INCONSISTENT = "served", "withheld", "inconsistent"


def serving(res, rid, stored: Persisted):
    """What a default read (`get`) did with `rid`, as (state, why).

    Two separate questions. What is stored comes only from `stored`, the
    file read from disk. Whether the record was served comes from the get
    result, which is evidence of serving only, never of content: it served
    `rid` when it names `rid`, gives no reasons, and carries a non-empty
    record whose id and claim are the ones on disk. It withheld `rid` when
    it names no record and serves nothing. Anything else (the id named with
    no record, a record that disagrees with the file, a record served with
    no file behind it) is inconsistent, which no check counts as either."""
    record = getattr(res, "record", None)
    named = getattr(res, "id", None)
    if named is None and not record:
        return WITHHELD, "; ".join(getattr(res, "reasons", None) or []) or "withheld"
    if named != rid:
        return INCONSISTENT, "get(%s) served %r" % (rid, named)
    if not isinstance(record, dict) or not record:
        return INCONSISTENT, "get named %s but served no record" % rid
    if getattr(res, "reasons", None):
        return INCONSISTENT, "get served %s with reasons %s" % (rid, "; ".join(res.reasons))
    if stored.missing:
        return INCONSISTENT, "get served %s, but %s" % (rid, stored.missing)
    if record.get("id") != stored.get("id") or record.get("claim") != stored.get("claim"):
        return INCONSISTENT, "get served %s with an id or claim that is not the stored file's" % rid
    return SERVED, ""


def read_persisted(root, rid) -> Persisted:
    """The record file the store at `root` (the path the harness gave
    Store.init) holds for `rid`, read from disk."""
    if not isinstance(rid, str) or not SAFE_ID.match(rid) or ".." in rid:
        return Persisted(missing="no usable id to locate the stored file (%r)" % (rid,))
    for d in RECORD_DIRS:
        path = os.path.join(root, d, rid + ".md")
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                text = fh.read().decode("utf-8")
            try:
                record, body = parse_record_text(text)
            except RecordParseError as exc:
                return Persisted(text=text, path=path, missing="stored file unreadable: %s" % exc)
            return Persisted(record, body, text, path)
    return Persisted(missing="no stored file for %s" % rid)


def combine(states) -> str:
    """All pass is pass. Any fail is fail. Otherwise, with any skip, skipped.

    An empty list is skipped: nothing was checked, so nothing passed."""
    states = list(states)
    for s in states:
        if s not in STATES:
            raise ValueError("unknown status %r" % (s,))
    if FAIL in states:
        return FAIL
    if not states or SKIPPED in states:
        return SKIPPED
    return PASS


class Clock:
    """A settable clock the kernel reads through Store(clock=...)."""

    def __init__(self, start: datetime):
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def set(self, moment) -> None:
        self.now = parse_ts(moment) if isinstance(moment, str) else moment


HARNESS_IDENTITY = {
    "GIT_AUTHOR_NAME": "tendmemory eval harness",
    "GIT_AUTHOR_EMAIL": "eval-harness@example.invalid",
    "GIT_COMMITTER_NAME": "tendmemory eval harness",
    "GIT_COMMITTER_EMAIL": "eval-harness@example.invalid",
}


@contextlib.contextmanager
def harness_git_identity():
    """The stores the harness builds are its own scratch stores, so their
    commits carry a fixed harness identity, not the person's, and no system or
    global git configuration reaches them. The kernel refuses to commit
    without an identity, and CI runners have none. Held for a whole run:
    store loading, store checks, curation and apply."""
    env = dict(HARNESS_IDENTITY, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
