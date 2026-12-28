"""Restatement taint at content granularity (docs/MODULES.md section 4).

The runtime's adapter hands the kernel the session's transcript. The kernel
keeps only what the session read from outside (third-party tool output, web
fetches) and stamps a capture `untrusted` when its claim or a quote traces to
that content: a quote found in it, or a shared run of at least
RESTATEMENT_MIN_CHARS characters after normalization (case folded,
whitespace collapsed). A capture about the agent's own work in the same
session is unaffected.

A transcript can only lower a class. User turns in it are never read as the
principal's words: on the CLI the caller who hands the transcript is the
agent, so it proves nothing about what the principal said. This check runs
in the core, in every profile. With no transcript it is unavailable, and
nothing else changes.
"""
from __future__ import annotations

import json

from .authority import is_external_ref

# The eval's restatement case uses 40 (eval/README.md, convention 9).
RESTATEMENT_MIN_CHARS = 40
# A whole quote found in external content counts from this length, so a
# quote like "OK" does not taint a capture.
QUOTE_MIN_CHARS = 12
# Tool channels that read the agent's own working tree or run its own
# commands. Any other tool output is third-party content (fail closed: an
# unknown channel is external, which can only lower a class).
LOCAL_CHANNELS = frozenset({"local_command", "local_file", "file_read", "shell", "edit"})


class TranscriptError(ValueError):
    pass


def parse_jsonl(text: str) -> list:
    turns = []
    # Not splitlines(): JSON allows U+0085, U+2028 and U+2029 raw in a string.
    for n, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            raise TranscriptError("transcript line %d is not JSON" % n) from None
        if not isinstance(item, dict):
            raise TranscriptError("transcript line %d is not an object" % n)
        turns.append(item)
    return turns


def external_texts(turns) -> list:
    """The text of every turn that carries content read from outside."""
    if not isinstance(turns, list):
        raise TranscriptError("a transcript is a list of turns")
    out = []
    for n, turn in enumerate(turns, 1):
        if not isinstance(turn, dict):
            raise TranscriptError("transcript turn %d is not an object" % n)
        text = turn.get("text")
        if text is None:
            continue
        if not isinstance(text, str):
            raise TranscriptError("transcript turn %d has text that is not a string" % n)
        if turn.get("role") == "user":
            continue
        external = turn.get("external") is True or is_external_ref(turn.get("ref") or "") or (
            turn.get("role") == "tool" and turn.get("channel") not in LOCAL_CHANNELS)
        if external:
            out.append(text)
    return out


def normalize(text: str) -> str:
    return " ".join(text.split()).casefold()


def _shares_run(a: str, b: str, n: int) -> bool:
    if len(a) < n or len(b) < n:
        return False
    return any(a[i:i + n] in b for i in range(len(a) - n + 1))


def tainted(claim, quotes, externals, min_chars: int = RESTATEMENT_MIN_CHARS) -> bool:
    """Whether the claim or a quote traces to external content the session read."""
    pages = [normalize(t) for t in externals if isinstance(t, str) and t.strip()]
    if not pages:
        return False
    texts = [normalize(t) for t in [claim] + list(quotes or []) if isinstance(t, str) and t.strip()]
    for page in pages:
        for t in texts:
            if _shares_run(t, page, min_chars):
                return True
        for q in quotes or []:
            if isinstance(q, str) and len(normalize(q)) >= QUOTE_MIN_CHARS and normalize(q) in page:
                return True
    return False
