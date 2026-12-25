"""A fast reader for the plain block YAML that record files are written in.

read() either returns exactly what yaml.safe_load returns or returns None.
It knows mappings and lists in block form, whose values are plain or
single-quoted on one line, a literal block (`|` or `|-`), `[]` or `{}`. Any
other line, and any indentation it does not expect, is None: the caller runs
the YAML loader on the whole text, which decides and reports the errors.
tests/test_frontmatter.py holds the two to the same answer.
"""
from __future__ import annotations

import re

import yaml

# Left to the YAML loader wherever they appear: control characters, the
# Unicode line breaks, surrogates, the byte-order mark and noncharacters.
_BARRED = r"\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff\ufeff\ufffe\uffff"
# No colon before a space or at the end, no # after a space, no space last.
_PLAIN = r"[a-zA-Z0-9_(](?:[^%s:#]|:(?=[^ ])|(?<! )#)*(?<! )" % _BARRED
_QUOTED = r"'((?:[^%s']|'')*)'" % _BARRED
_LINE = re.compile(
    r"( {0,32})(- )?(?:([a-zA-Z_][a-zA-Z0-9_]{0,99}):(?: (?:(%s)|%s|(\|-?|\[\]|\{\})))?|(%s)|%s)"
    % (_PLAIN, _QUOTED, _PLAIN, _QUOTED))
_BLOCK_LINE = re.compile(r"[^%s]*" % _BARRED)
_INTEGER = re.compile(r"0|[1-9][0-9]{0,17}")
_WORDS = {"true": True, "false": False, "null": None}
_RESOLVERS = yaml.SafeLoader.yaml_implicit_resolvers


class _Unusual(Exception):
    """The YAML loader has to read this text."""


def _scalar(text: str):
    """The value of a plain scalar. Only the usual spellings of an integer,
    a boolean and null are read here."""
    for _, pattern in _RESOLVERS.get(text[0], ()):
        if pattern.match(text):
            if _INTEGER.fullmatch(text):
                return int(text)
            if text in _WORDS:
                return _WORDS[text]
            raise _Unusual
    return text


class _Reader:
    """One line at a time: its column, whether it starts a list item, and the
    parts _LINE found. Past the end the column is -1."""

    def __init__(self, text: str):
        self.lines, self.at = text.split("\n"), 0
        self.step()

    def step(self) -> None:
        if self.at == len(self.lines):
            self.column, self.item = -1, False
            return
        found = _LINE.fullmatch(self.lines[self.at])
        if found is None:
            raise _Unusual
        self.at += 1
        spaces, dash, *self.parts = found.groups()
        self.column, self.item = len(spaces), dash is not None

    def leave(self, column: int) -> None:
        """A deeper line here would continue the value just read."""
        if self.column > column:
            raise _Unusual

    def mapping(self, column: int) -> dict:
        out = {}
        while True:
            key, plain, quoted, mark, _, _ = self.parts
            if key is None or type(_scalar(key)) is not str:
                raise _Unusual
            if mark in ("|", "|-"):
                value = self.block(column, mark)
                self.step()
            else:
                self.step()
                if plain is not None:
                    value = _scalar(plain)
                elif quoted is not None:
                    value = quoted.replace("''", "'")
                elif mark is not None:
                    value = [] if mark == "[]" else {}
                else:
                    value = self.nested(column)
            self.leave(column)
            out[key] = value
            if self.column != column or self.item:
                return out

    def nested(self, column: int):
        """What follows a key with nothing after its colon."""
        if self.item and self.column >= column:
            return self.sequence(self.column)
        if self.column > column:
            return self.mapping(self.column)
        return None

    def sequence(self, column: int) -> list:
        out = []
        while self.item and self.column == column:
            key, _, _, _, plain, quoted = self.parts
            if key is not None:
                self.column, self.item = column + 2, False
                out.append(self.mapping(column + 2))
            else:
                out.append(_scalar(plain) if plain is not None else quoted.replace("''", "'"))
                self.step()
            self.leave(column)
        return out

    def block(self, column: int, mark: str) -> str:
        """A literal block, up to the first line indented less than its first."""
        first = self.lines[self.at] if self.at < len(self.lines) else ""
        width = len(first) - len(first.lstrip(" "))
        if width <= column or width == len(first):
            raise _Unusual
        pad, out = " " * width, []
        for at in range(self.at, len(self.lines)):
            line = self.lines[at]
            if line and not line.startswith(pad):
                break
            if not _BLOCK_LINE.fullmatch(line):
                raise _Unusual
            out.append(line[width:])
        else:
            raise _Unusual  # The text ends inside the block, with no last line break.
        self.at += len(out)
        while not out[-1]:
            out.pop()
        return "\n".join(out) + ("" if mark == "|-" else "\n")


def read(text: str) -> dict | None:
    """The mapping text holds, or None when the YAML loader has to read it."""
    try:
        reader = _Reader(text)
        if reader.column != 0 or reader.item:
            return None
        out = reader.mapping(0)
        return out if reader.column == -1 else None
    except _Unusual:
        return None
