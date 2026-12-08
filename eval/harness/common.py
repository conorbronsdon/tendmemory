"""Paths, the manifest, the shared grader code, and the three-state status.

The rule grader is not reimplemented here. `grade_fixed`, `grade_tool` and the
selectors come from eval/tools/check_fixtures.py, which RULES.md section 7
names as the rule grader's code.
"""
from __future__ import annotations

import contextlib
import os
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
