"""Escaping for everything the kernel prints (DESIGN section 5, Frames; test 34).

Stored and source text reaches a terminal or a model's context through the
kernel's renderers. A control character could move the cursor (ANSI escape
sequences), start a new line without a newline (U+2028, U+2029, U+0085), or
reorder or hide text (bidirectional and zero-width characters), and so make
stored text pass for a frame the kernel wrote. Every such character is
printed as a visible `\\uXXXX` escape. The newline is the one control kept,
because frames are built line by line and every content line is already
escaped against looking like a frame. Records are never rewritten: escaping
happens only on output, so quotes and span digests stay as stored.
"""
from __future__ import annotations

import re
import unicodedata

# C0 controls except LF, DEL, and C1 controls (U+0080 to U+009F, which holds
# U+0085 NEL and U+009B CSI).
_CONTROLS = "\x00-\x09\x0b-\x1f\x7f-\x9f"
# Line and paragraph separators.
_SEPARATORS = "  "
# Zero-width and bidirectional formatting characters.
INVISIBLE = ("؜᠎​-‏‪-‮⁠-⁤⁦-⁩﻿")

# Other format characters that render as nothing: the soft hyphen, and the
# unassigned and deprecated formats beside the bidi isolates. Escaped on
# output, but not reported by invisible_characters.
_OTHER_FORMAT = "­⁥⁪-⁯"

_UNSAFE = re.compile("[" + _CONTROLS + _SEPARATORS + INVISIBLE + _OTHER_FORMAT + "]")
_UNSAFE_LINE = re.compile("[\n" + _CONTROLS + _SEPARATORS + INVISIBLE + _OTHER_FORMAT + "]")
_INVISIBLE = re.compile("[" + INVISIBLE + "]")


def visible(text) -> str:
    """text with every unsafe character replaced by a visible \\uXXXX escape."""
    return _UNSAFE.sub(lambda m: "\\u%04x" % ord(m.group()), str(text))


def line(text) -> str:
    """visible(text) for a field shown on one line: the newline is escaped
    too, so the field cannot start a line of its own."""
    return _UNSAFE_LINE.sub(lambda m: "\\u%04x" % ord(m.group()), str(text))


def invisible_characters(text) -> list:
    """(offset, code point) of each zero-width or bidirectional character."""
    if not isinstance(text, str):
        return []
    return [(m.start(), "U+%04X" % ord(m.group())) for m in _INVISIBLE.finditer(text)]


class SafeStream:
    """A text stream wrapper that escapes everything written through it."""

    def __init__(self, raw):
        self._raw = raw

    def write(self, s):
        return self._raw.write(visible(s))

    def flush(self):
        return self._raw.flush()

    def __getattr__(self, name):
        return getattr(self._raw, name)


def fold(text: str) -> str:
    """text as compared for sameness, not shown: zero-width and
    bidirectional formatting characters removed, NFKC, case folded, runs of
    whitespace collapsed. Used to match a claim against a retracted one."""
    text = _INVISIBLE.sub("", text)
    text = unicodedata.normalize("NFKC", text).casefold()
    text = unicodedata.normalize("NFKC", text)
    return " ".join(text.split())
