"""Deterministic selectors (docs/DESIGN.md section 4, Pointers).

One pure function, select(text, selector), picks a span out of a source's
text. Capture, recall, check, impact and renewal all call it. It makes no
model calls and reads nothing itself.

A selector must match exactly once. Zero matches or several make the source
unreadable for that selector (SPEC section 2, writer rule 3).

What each kind covers is fixed by the span conventions the correction-eval
fixtures pin, so that a digest computed by one tool verifies under another:

- `table_row`: the raw markdown line of the one row whose key column equals
  the key, with trailing whitespace trimmed. `columns` narrows what a pointer
  returns (`Selection.value`), never the digested span.
- `json_path`: applied to the parsed document at its root. A string value is
  the string itself; any other value is its JSON encoding with sorted keys
  and no spaces.
- `heading`: the text under the heading, up to the next heading of the same
  or a higher level, with leading and trailing blank lines removed.
- `regex`: the first capture group of the one match.
- `lines`: lines `from` to `to`, 1-based and inclusive.
- `whole`: the whole text.

Text is taken with line endings normalized to LF first, so a file with CRLF
endings selects the same span as the same file with LF endings.

`regex` patterns are run by a small Thompson-NFA (Pike VM) matcher in this
module rather than by Python's backtracking `re`, so a pattern is matched in
time linear in the input, as DESIGN asks. The syntax is a bounded subset:
literals, `.`, classes, `\\d \\w \\s` and their negations, groups, `(?:...)`,
alternation, `* + ?` and `{m,n}` (greedy or lazy), and `^ $` as line anchors.
Backreferences, lookaround, flags and other `(?` forms are refused.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

import yaml

from .schema import fingerprint
from .spans import span_digest

KINDS = ("regex", "heading", "table_row", "json_path", "lines", "whole")
UNKNOWN_KIND = "unknown selector kind; the kinds are " + ", ".join(KINDS)

LEGACY_TYPE = "legacy digest has no value type. Inspect with tendmem bind-json ID before changing the record"
OK = "ok"
NO_MATCH = "no_match"      # the text was read and the selector did not match exactly once
INVALID = "invalid"        # the selector itself cannot be run


@dataclass(frozen=True)
class Selection:
    status: str
    span: str | None = None
    value: str | None = None   # what a pointer returns; equals span unless columns narrow it
    reason: str | None = None
    json_string: bool | None = None  # None for a plain text selection

    @property
    def sha256(self) -> str:
        if not self.ok:
            raise ValueError("there is no span to digest")
        return span_digest(self.span, json_string=self.json_string)

    @property
    def value_type(self) -> str | None:
        """The display text alone cannot distinguish true from "true"."""
        if self.json_string is None:
            return None
        if self.json_string:
            return "string"
        if self.span.startswith("["):
            return "array"
        if self.span.startswith("{"):
            return "object"
        if self.span in ("true", "false"):
            return "boolean"
        if self.span == "null":
            return "null"
        return "number"

    def legacy_digest(self, stored) -> bool:
        """An old plain digest cannot prove which type was selected."""
        return (self.json_string is not None and stored != self.sha256
                and stored == span_digest(self.span))

    @property
    def ok(self) -> bool:
        return self.status == OK


def _no(reason: str) -> Selection:
    return Selection(NO_MATCH, reason=reason)


def _invalid(reason: str) -> Selection:
    return Selection(INVALID, reason=reason)


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def select(text: str, selector, path_hint: str = "") -> Selection:
    """Apply one selector to text. path_hint (a file name) picks the parser
    for json_path: .yaml and .yml are YAML, anything else is JSON."""
    if not isinstance(selector, dict) or selector.get("kind") not in KINDS:
        return _invalid(UNKNOWN_KIND)
    if not isinstance(text, str):
        return _invalid("source text is not text")
    text = normalize_newlines(text)
    kind = selector["kind"]
    try:
        if kind == "whole":
            return Selection(OK, text, text)
        if kind == "lines":
            return _lines(text, selector)
        if kind == "heading":
            return _heading(text, selector)
        if kind == "table_row":
            return _table_row(text, selector)
        if kind == "json_path":
            try:
                return _json_path(text, selector, path_hint)
            except (RecursionError, OverflowError, ValueError, TypeError):
                return _no("the structured value cannot be represented safely")
        return _regex(text, selector)
    except RegexError as exc:
        return _invalid("regex: %s" % exc)


def describe(selector) -> str:
    """A short description for people, used in pointer frames."""
    if not isinstance(selector, dict):
        return "an invalid selector"
    kind = selector.get("kind")
    if kind == "table_row":
        out = 'table row %s = "%s"' % (selector.get("key_column", "first column"), selector.get("key"))
        if selector.get("columns"):
            out += ", columns " + ", ".join(selector["columns"])
        return out
    if kind == "heading":
        return 'the section under heading "%s"' % selector.get("heading")
    if kind == "regex":
        return "the first capture group of /%s/" % selector.get("pattern")
    if kind == "json_path":
        return "path %s" % selector.get("path")
    if kind == "lines":
        return "lines %s to %s" % (selector.get("from"), selector.get("to"))
    if kind == "whole":
        return "the whole file"
    return "an invalid selector"


# ------------------------------------------------------------------ lines


def _lines(text: str, sel) -> Selection:
    start, end = sel.get("from"), sel.get("to")
    if not (isinstance(start, int) and isinstance(end, int)) or isinstance(start, bool) \
            or isinstance(end, bool) or start < 1 or end < start:
        return _invalid("lines needs 1 <= from <= to")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]   # a final newline does not start another line
    if end > len(lines):
        return _no("the file has %d lines; lines %d to %d asked for" % (len(lines), start, end))
    span = "\n".join(lines[start - 1:end])
    return Selection(OK, span, span)


# ---------------------------------------------------------------- heading

_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _headings(lines):
    """(index, level, text) for each ATX heading outside fenced code blocks."""
    out, fence = [], None
    for i, line in enumerate(lines):
        m = _FENCE.match(line)
        if fence is not None:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = None
            continue
        if m:
            fence = m.group(1)
            continue
        h = _ATX.match(line)
        if h:
            out.append((i, len(h.group(1)), (h.group(2) or "").strip()))
    return out


def _heading(text: str, sel) -> Selection:
    want = sel.get("heading")
    if not isinstance(want, str) or not want.strip():
        return _invalid("heading needs heading text")
    want = want.strip()
    level_wanted = None
    m = re.match(r"^(#{1,6})\s+(.*)$", want)
    if m:
        level_wanted, want = len(m.group(1)), m.group(2).strip()
    lines = text.split("\n")
    heads = _headings(lines)
    hits = [h for h in heads if h[2] == want and (level_wanted is None or h[1] == level_wanted)]
    if len(hits) != 1:
        return _no("heading matched %d times" % len(hits))
    start, level, _ = hits[0]
    span = section(lines, start, level)
    return Selection(OK, span, span)


def section(lines, start, level) -> str:
    """The text under the heading at index start, up to the next one of its
    level or higher."""
    end = len(lines)
    for i, lvl, _ in _headings(lines):
        if i > start and lvl <= level:
            end = i
            break
    body = lines[start + 1:end]
    # Blank lines, empty or whitespace-only, are trimmed from both ends.
    while body and not body[0].strip():
        body = body[1:]
    while body and not body[-1].strip():
        body = body[:-1]
    return "\n".join(body)


# -------------------------------------------------------------- table_row


def _cells(line: str) -> list:
    """Cells of a pipe-table line. A backslash-escaped pipe stays in its cell."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    parts = re.split(r"(?<!\\)\|", s)
    return [p.strip().replace("\\|", "|") for p in parts]


_SEP_CELL = re.compile(r"^:?-+:?$")


def _tables(lines):
    """Each table as (header cells, [(raw line, cells), ...])."""
    tables, i = [], 0
    while i < len(lines) - 1:
        head, sep = lines[i], lines[i + 1]
        if "|" in head and "|" in sep:
            sep_cells = _cells(sep)
            if sep_cells and all(_SEP_CELL.match(c) for c in sep_cells):
                header = _cells(head)
                rows, j = [], i + 2
                while j < len(lines) and "|" in lines[j] and lines[j].strip():
                    rows.append((lines[j], _cells(lines[j])))
                    j += 1
                tables.append((header, rows))
                i = j
                continue
        i += 1
    return tables


def _table_hits(text: str, sel) -> list:
    """(header, raw line, cells, key index) of each row whose key column equals the key."""
    key, column = sel.get("key"), sel.get("key_column")
    hits = []
    for header, rows in _tables(text.split("\n")):
        name = column if column is not None else (header[0] if header else None)
        if name not in header:
            continue
        idx = header.index(name)
        for raw, cells in rows:
            if len(cells) > idx and cells[idx] == key.strip():
                hits.append((header, raw, cells, idx))
    return hits


def table_row_cells(text: str, sel):
    """(header, cells) of the one row a table_row selector picks, or None
    when it does not match exactly once. The source registry reads which
    cells are structured from this (docs/MODULES.md section 5)."""
    if not isinstance(text, str) or not isinstance(sel, dict) or not isinstance(sel.get("key"), str):
        return None
    hits = _table_hits(normalize_newlines(text), sel)
    if len(hits) != 1:
        return None
    header, _, cells, _ = hits[0]
    return list(header), list(cells)


def _table_row(text: str, sel) -> Selection:
    key = sel.get("key")
    if not isinstance(key, str):
        return _invalid("table_row needs a key")
    columns = sel.get("columns")
    hits = _table_hits(text, sel)
    if len(hits) != 1:
        return _no("table_row matched %d times" % len(hits))
    header, raw, cells, _ = hits[0]
    span = raw.rstrip()
    value = span
    if columns:
        parts = []
        for c in columns:
            if c not in header:
                return _no("column %s is not in the table" % c)
            i = header.index(c)
            parts.append("%s: %s" % (c, cells[i] if i < len(cells) else ""))
        value = "    ".join(parts)
    return Selection(OK, span, value)


# -------------------------------------------------------------- json_path

_PATH_STEP = re.compile(r"""\.([A-Za-z_][A-Za-z0-9_-]*)|\[(\d+)\]|\[\s*"((?:[^"\\]|\\.)*)"\s*\]|\[\s*'([^']*)'\s*\]""")


class _Dup(dict):
    """A mapping that remembers keys given more than once."""

    def __init__(self, pairs=()):
        super().__init__()
        self.dups = set()
        for k, v in pairs:
            if k in self:
                self.dups.add(k)
            self[k] = v


class YamlAliasRefused(yaml.YAMLError):
    pass


class YamlKeyRefused(yaml.YAMLError):
    pass


_STR_TAG = "tag:yaml.org,2002:str"
_MERGE_TAG = "tag:yaml.org,2002:merge"


def _node_text(node) -> str:
    mark, end = node.start_mark, node.end_mark
    if mark is not None and end is not None and mark.buffer is not None:
        return mark.buffer[mark.index:end.index].strip()
    return str(node.value)


class _DupLoader(yaml.SafeLoader):
    """The safe loader with aliases refused. An alias (`*name`, including a
    `<<: *base` merge) is expanded in memory, so a few lines of nested
    aliases can name billions of nodes. Source YAML never needs one to name
    a value, so the document is refused at the first alias, before anything
    is expanded."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise YamlAliasRefused("the YAML document uses an alias (*name); aliases are not read")
        return super().compose_node(parent, index)

    def construct_document(self, node):
        _check_keys(node)
        return super().construct_document(node)


def _check_keys(root) -> None:
    """The one key check, on the composed node graph before anything is
    constructed, flattened or retagged: every key of every MappingNode
    (ordinary mappings, !!set, each !!omap and !!pairs entry, merge
    operands) must resolve to a string as the file wrote it. A merge key
    (<<) is let through, since its operand's own keys are checked here
    too; the = value key, a date, a number and any complex key are not.
    Aliases are refused at compose, so the graph is a tree."""
    stack = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                if not isinstance(key, yaml.ScalarNode) or key.tag not in (_STR_TAG, _MERGE_TAG):
                    # The key's spelling is source text: fingerprinted, never printed.
                    raise YamlKeyRefused("the YAML document has a non-string key (%s); only string keys are read"
                                         % fingerprint(_node_text(key)))
                stack += [key, value]
        elif isinstance(node, yaml.SequenceNode):
            stack += node.value


def _construct_mapping(loader, node, deep=False):
    """A mapping (or !!set, whose items are its keys). Its keys are all
    strings: _check_keys refused the document otherwise."""
    loader.flatten_mapping(node)
    pairs = [(loader.construct_object(k, deep=True), loader.construct_object(v, deep=True)) for k, v in node.value]
    return _Dup(pairs)


def _scalar_text(loader, node):
    return loader.construct_scalar(node)


_DupLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)
# The safe loader turns some scalars into values JSON has no form for: dates
# and datetimes (implicit or !!timestamp) and !!binary bytes. As values, each
# stays the text the file gives it, so its span is the selected source text;
# as keys they are refused like every other non-string key. A !!set is a
# mapping whose values are null, which is how YAML defines it.
_DupLoader.add_constructor("tag:yaml.org,2002:timestamp", _scalar_text)
_DupLoader.add_constructor("tag:yaml.org,2002:binary", _scalar_text)
_DupLoader.add_constructor("tag:yaml.org,2002:set", _construct_mapping)


def load_yaml(text: str):
    """A YAML document as the json_path selector reads it: mappings that
    remember duplicate keys, and every value one JSON can encode."""
    return yaml.load(text, Loader=_DupLoader)  # noqa: S506 - a SafeLoader subclass


def parse_path(path: str):
    """A json_path as a list of str keys and int indexes, or None if malformed.
    Only plain steps: no wildcards, filters or recursive descent, since a
    path must name one value."""
    if not isinstance(path, str) or not path.startswith("$"):
        return None
    steps, pos = [], 1
    while pos < len(path):
        m = _PATH_STEP.match(path, pos)
        if not m:
            return None
        name, index, dq, sq = m.groups()
        if name is not None:
            steps.append(name)
        elif index is not None:
            steps.append(int(index))
        elif dq is not None:
            try:
                steps.append(json.loads('"%s"' % dq))
            except ValueError:  # an invalid escape: not a path
                return None
        else:
            steps.append(sq)
        pos = m.end()
    return steps


def _json_path(text: str, sel, path_hint: str) -> Selection:
    steps = parse_path(sel.get("path"))
    if steps is None:
        return _invalid("json_path must be $ followed by .name, [index] or [\"key\"] steps")
    is_yaml = path_hint.lower().endswith((".yaml", ".yml"))
    try:
        if is_yaml:
            doc = load_yaml(text)
        else:
            doc = json.loads(text, object_pairs_hook=_Dup)
    except (YamlAliasRefused, YamlKeyRefused) as exc:
        return _no(str(exc))
    except (ValueError, yaml.YAMLError, RecursionError):
        return _no("the document does not parse as %s" % ("YAML" if is_yaml else "JSON"))
    value = doc
    for step in steps:
        if isinstance(step, int):
            if not isinstance(value, list) or step >= len(value):
                return _no("json_path matched nothing")
            value = value[step]
        else:
            if not isinstance(value, dict) or step not in value:
                return _no("json_path matched nothing")
            if isinstance(value, _Dup) and step in value.dups:
                return _no("json_path matched a key given more than once")
            value = value[step]
    # A selected container must not mask a duplicate key in a nested
    # mapping. Keys elsewhere in the document do not affect this match.
    pending = [value]
    while pending:
        part = pending.pop()
        if isinstance(part, dict):
            if isinstance(part, _Dup) and part.dups:
                return _no("json_path selected a mapping with a duplicate key")
            pending.extend(part.keys())
            pending.extend(part.values())
        elif isinstance(part, (list, tuple)):
            pending.extend(part)
        elif isinstance(part, str):
            part.encode("utf-8")  # refuse unpaired surrogates, even in nested text
    string = isinstance(value, str)
    span = value if string else json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return Selection(OK, span, span, json_string=string)


# ------------------------------------------------------------------ regex


class RegexError(ValueError):
    pass


MAX_PROGRAM = 2000
MAX_REPEAT = 100


def _cls_escape(ch):
    if ch == "d":
        return lambda c: c.isdigit() and c.isascii()
    if ch == "D":
        return lambda c: not (c.isdigit() and c.isascii())
    if ch == "w":
        return lambda c: c.isalnum() or c == "_"
    if ch == "W":
        return lambda c: not (c.isalnum() or c == "_")
    if ch == "s":
        return lambda c: c.isspace()
    if ch == "S":
        return lambda c: not c.isspace()
    return None


_SIMPLE_ESC = {"t": "\t", "n": "\n", "r": "\r", "f": "\f", "v": "\v"}


def _nullable(node) -> bool:
    """Whether node can match the empty string."""
    kind = node[0]
    if kind == "char":
        return False
    if kind in ("empty", "bol", "eol"):
        return True
    if kind == "cat":
        return all(_nullable(n) for n in node[1])
    if kind == "alt":
        return any(_nullable(n) for n in node[1])
    if kind == "group":
        return _nullable(node[2])
    return node[2] == 0 or _nullable(node[1])  # rep


class _Parser:
    """Recursive-descent parser for the bounded regex subset. Produces an AST:
    ('char', pred, literal or None) ('cat', [..]) ('alt', [..]) ('group', n|None, node)
    ('rep', node, min, max|None, greedy) ('bol',) ('eol',) ('empty',)"""

    def __init__(self, pattern):
        self.p, self.i, self.groups = pattern, 0, 0

    def parse(self):
        node = self._alt()
        if self.i != len(self.p):
            raise RegexError("unbalanced ) at %d" % self.i)
        return node

    def _peek(self):
        return self.p[self.i] if self.i < len(self.p) else None

    def _alt(self):
        branches = [self._cat()]
        while self._peek() == "|":
            self.i += 1
            branches.append(self._cat())
        return branches[0] if len(branches) == 1 else ("alt", branches)

    def _cat(self):
        items = []
        while self._peek() not in (None, "|", ")"):
            items.append(self._repeat())
        if not items:
            return ("empty",)
        return items[0] if len(items) == 1 else ("cat", items)

    def _repeat(self):
        atom = self._atom()
        c = self._peek()
        if c in ("*", "+", "?", "{"):
            if atom[0] in ("bol", "eol"):
                raise RegexError("an anchor cannot repeat")
            if c == "{":
                m = re.match(r"\{(\d+)(,(\d*))?\}", self.p[self.i:])
                if not m:
                    raise RegexError("bad {m,n} at %d" % self.i)
                lo = int(m.group(1))
                hi = lo if m.group(2) is None else (int(m.group(3)) if m.group(3) else None)
                if lo > MAX_REPEAT or (hi is not None and (hi > MAX_REPEAT or hi < lo)):
                    raise RegexError("repeat counts are at most %d" % MAX_REPEAT)
                self.i += m.end()
            else:
                lo, hi = {"*": (0, None), "+": (1, None), "?": (0, 1)}[c]
                self.i += 1
            greedy = True
            if self._peek() == "?":
                greedy = False
                self.i += 1
            if self._peek() in ("*", "+", "?", "{"):
                raise RegexError("a repeat cannot repeat")
            if _nullable(atom) and hi != lo:
                # Python's re and a linear-time matcher can pick different
                # captures when a repeated part matches the empty string, so
                # the subset leaves such patterns out.
                raise RegexError("a repeated part that can match the empty string is not supported; "
                                 "make it match at least one character")
            return ("rep", atom, lo, hi, greedy)
        return atom

    def _atom(self):
        c = self._peek()
        if c == "(":
            self.i += 1
            if self.p.startswith("?:", self.i):
                self.i += 2
                idx = None
            elif self._peek() == "?":
                raise RegexError("only (?:...) groups are supported")
            else:
                self.groups += 1
                idx = self.groups
            node = self._alt()
            if self._peek() != ")":
                raise RegexError("missing )")
            self.i += 1
            return ("group", idx, node)
        if c == "[":
            return self._class()
        if c == ".":
            self.i += 1
            return ("char", lambda ch: ch != "\n", None)
        if c == "^":
            self.i += 1
            return ("bol",)
        if c == "$":
            self.i += 1
            return ("eol",)
        if c == "\\":
            e = self.p[self.i + 1:self.i + 2]
            pred = self._escape(in_class=False)
            return ("char", pred, None if _cls_escape(e) else _SIMPLE_ESC.get(e, e))
        if c in ("*", "+", "?", "{"):
            raise RegexError("nothing to repeat at %d" % self.i)
        self.i += 1
        return ("char", lambda ch, c=c: ch == c, c)

    def _escape(self, in_class):
        self.i += 1
        if self.i >= len(self.p):
            raise RegexError("trailing backslash")
        e = self.p[self.i]
        self.i += 1
        pred = _cls_escape(e)
        if pred:
            return pred
        if e in _SIMPLE_ESC:
            lit = _SIMPLE_ESC[e]
            return lambda ch, lit=lit: ch == lit
        if e.isalnum():
            raise RegexError("unsupported escape \\%s" % e)
        return lambda ch, e=e: ch == e

    def _class(self):
        self.i += 1
        negate = False
        if self._peek() == "^":
            negate = True
            self.i += 1
        preds, first = [], True
        while True:
            c = self._peek()
            if c is None:
                raise RegexError("missing ]")
            if c == "]" and not first:
                self.i += 1
                break
            first = False
            if c == "\\":
                start_i = self.i
                pred = self._escape(in_class=True)
                esc = self.p[start_i + 1]
                if _cls_escape(esc):
                    preds.append(pred)
                    continue
                lo = _SIMPLE_ESC.get(esc, esc)
            else:
                lo = c
                self.i += 1
            if self._peek() == "-" and self.i + 1 < len(self.p) and self.p[self.i + 1] != "]":
                self.i += 1
                hi = self._peek()
                if hi == "\\":
                    self.i += 1
                    hi = self.p[self.i] if self.i < len(self.p) else None
                    if hi is None or hi.isalnum():
                        raise RegexError("bad range end")
                    hi = _SIMPLE_ESC.get(hi, hi)
                self.i += 1
                if hi < lo:
                    raise RegexError("bad range %s-%s" % (lo, hi))
                preds.append(lambda ch, lo=lo, hi=hi: lo <= ch <= hi)
            else:
                preds.append(lambda ch, lo=lo: ch == lo)
        if negate:
            return ("char", lambda ch: ch != "\n" and not any(p(ch) for p in preds), None)
        return ("char", lambda ch: any(p(ch) for p in preds), None)


def _compile(node, prog):
    """Append instructions for node to prog. Instructions:
    ['char', pred, literal or None] ['split', x, y] ['jmp', x] ['save', n] ['bol'] ['eol'] ['match']"""
    if len(prog) > MAX_PROGRAM:
        raise RegexError("pattern is too large")
    kind = node[0]
    if kind == "char":
        prog.append(["char", node[1], node[2]])
    elif kind == "empty":
        pass
    elif kind in ("bol", "eol"):
        prog.append([kind])
    elif kind == "cat":
        for item in node[1]:
            _compile(item, prog)
    elif kind == "alt":
        jumps = []
        branches = node[1]
        for b in branches[:-1]:
            split = ["split", len(prog) + 1, None]
            prog.append(split)
            _compile(b, prog)
            j = ["jmp", None]
            prog.append(j)
            jumps.append(j)
            split[2] = len(prog)
        _compile(branches[-1], prog)
        for j in jumps:
            j[1] = len(prog)
    elif kind == "group":
        idx, inner = node[1], node[2]
        if idx is not None:
            prog.append(["save", 2 * idx])
        _compile(inner, prog)
        if idx is not None:
            prog.append(["save", 2 * idx + 1])
    elif kind == "rep":
        _, inner, lo, hi, greedy = node
        for _ in range(lo):
            _compile(inner, prog)
        if hi is None:
            loop = len(prog)
            split = ["split", None, None]
            prog.append(split)
            _compile(inner, prog)
            prog.append(["jmp", loop])
            body, out = loop + 1, len(prog)
            split[1], split[2] = (body, out) if greedy else (out, body)
        else:
            splits = []
            for _ in range(hi - lo):
                split = ["split", None, None]
                prog.append(split)
                body = len(prog)
                _compile(inner, prog)
                splits.append((split, body))
            out = len(prog)
            for split, body in splits:
                split[1], split[2] = (body, out) if greedy else (out, body)
    else:  # pragma: no cover - parser produces only the kinds above
        raise RegexError("internal: unknown node")
    if len(prog) > MAX_PROGRAM:
        raise RegexError("pattern is too large")


class Program:
    def __init__(self, pattern: str):
        if not isinstance(pattern, str) or not pattern:
            raise RegexError("empty pattern")
        parser = _Parser(pattern)
        ast = parser.parse()
        if parser.groups < 1:
            raise RegexError("the pattern needs a capture group; its first group is the value")
        self.ngroups = parser.groups
        prog = [["save", 0]]
        _compile(ast, prog)
        prog += [["save", 1], ["match"]]
        self.prog = prog
        self._find_starts()

    def _find_starts(self):
        """What every match must begin with, so search can skip the rest:
        a line start, then either literal text or one of a set of characters.
        With neither, any position can start a match."""
        pc, self.anchored, literal = 0, False, []
        while True:
            op = self.prog[pc]
            if op[0] == "bol" and not literal:
                self.anchored = True
            elif op[0] == "char" and op[2] is not None:
                literal.append(op[2])
            elif op[0] != "save":
                break
            pc += 1
        self.literal = "".join(literal)
        self.first, self.can_start = [], {}
        stack, seen = [0], set()
        while stack:
            pc = stack.pop()
            if pc in seen:
                continue
            seen.add(pc)
            op = self.prog[pc]
            if op[0] == "char":
                self.first.append(op[1])
            elif op[0] == "match":
                self.first = None  # It can match the empty string.
                return
            elif op[0] in ("jmp", "split"):
                stack.extend(op[1:])
            else:
                stack.append(pc + 1)

    def _starts_with(self, ch) -> bool:
        if ch not in self.can_start:
            self.can_start[ch] = any(pred(ch) for pred in self.first)
        return self.can_start[ch]

    def _next_start(self, text, pos):
        """The first position at or after pos where a match could start, or None."""
        if not self.anchored:
            if self.literal:
                pos = text.find(self.literal, pos)
                return None if pos < 0 else pos
            if self.first is None:
                return pos
            for i in range(pos, len(text)):
                if self._starts_with(text[i]):
                    return i
            return None
        while pos <= len(text):
            if pos and text[pos - 1] != "\n":
                pos = text.find("\n", pos) + 1
                if not pos:
                    return None
            if self.literal:
                if text.startswith(self.literal, pos):
                    return pos
            elif self.first is None or (pos < len(text) and self._starts_with(text[pos])):
                return pos
            pos += 1
        return None

    def _add(self, out, seen, pc, caps, pos, text):
        """Follow non-consuming instructions from pc, in priority order."""
        stack = [(pc, caps)]
        while stack:
            pc, caps = stack.pop()
            if pc in seen:
                continue
            seen.add(pc)
            op = self.prog[pc]
            k = op[0]
            if k == "jmp":
                stack.append((op[1], caps))
            elif k == "split":
                stack.append((op[2], caps))
                stack.append((op[1], caps))
            elif k == "save":
                caps = caps[:op[1]] + (pos,) + caps[op[1] + 1:]
                stack.append((pc + 1, caps))
            elif k == "bol":
                if pos == 0 or text[pos - 1] == "\n":
                    stack.append((pc + 1, caps))
            elif k == "eol":
                if pos == len(text) or text[pos] == "\n":
                    stack.append((pc + 1, caps))
            else:
                out.append((pc, caps))

    def search(self, text: str, start: int, no_empty_at=None):
        """Leftmost-first match at or after start: the capture tuple, or None.
        With no_empty_at, an empty match at that position does not count, as
        re.finditer skips an empty match where the previous one ended."""
        empty = (None,) * (2 * (self.ngroups + 1))
        n = len(text)
        clist, matched = [], None
        pos = upcoming = self._next_start(text, start)
        if pos is None:
            return None
        self._add(clist, set(), 0, empty, pos, text)
        while True:
            nlist, nseen = [], set()
            for pc, caps in clist:
                op = self.prog[pc]
                if op[0] == "match":
                    if pos == no_empty_at and caps[0] == pos:
                        continue  # an empty match here is not allowed; try the next thread
                    matched = caps
                    break  # lower-priority threads are cut
                if pos < n and op[1](text[pos]):
                    self._add(nlist, nseen, pc + 1, caps, pos + 1, text)
            if pos >= n:
                break
            pos += 1
            if matched is None:
                if upcoming is not None and upcoming < pos:
                    upcoming = self._next_start(text, pos)
                if not nlist:
                    if upcoming is None:
                        return None
                    pos, nseen = upcoming, set()
                if upcoming == pos:
                    self._add(nlist, nseen, 0, empty, pos, text)
            clist = nlist
            if not clist and matched is not None:
                break
        return matched

    def matches(self, text: str, limit: int = 2) -> list:
        """Non-overlapping matches, up to limit."""
        found, start, no_empty_at = [], 0, None
        while start <= len(text) and len(found) < limit:
            caps = self.search(text, start, no_empty_at)
            if caps is None:
                break
            found.append(caps)
            start = caps[1]
            # After an empty match, the next one may start at the same place
            # but must not be empty there (re.finditer, Python 3.7 and later).
            no_empty_at = caps[1] if caps[1] == caps[0] else None
        return found


# ------------------------------------------------------- pointer values


def _norm(text: str) -> str:
    return " ".join(str(text).casefold().split())


def _leaves(value) -> list:
    """Each scalar leaf as its string value and as its JSON text, so a
    string that reads like another type ("null", "4.10") and a value of
    that type (null, 4.1) are both caught."""
    if isinstance(value, dict):
        return [x for v in value.values() for x in _leaves(v)]
    if isinstance(value, list):
        return [x for v in value for x in _leaves(v)]
    text = json.dumps(value, ensure_ascii=False)
    if isinstance(value, str):
        return [value, text]
    return [text]


def value_tokens(text: str, selector, path_hint: str = "") -> list:
    """The value text a pointer's selector returns, as the tokens a claim
    must not contain (DESIGN section 4, Pointers, rule 1): a table row's
    cells other than the key (or the listed columns), a json_path value's
    scalar leaves, a regex's captured value, and otherwise the span."""
    selection = select(text, selector, path_hint)
    if not selection.ok:
        return []
    kind = selector.get("kind")
    if kind == "table_row":
        header, _, cells, idx = _table_hits(normalize_newlines(text), selector)[0]
        if selector.get("columns"):
            wanted = [header.index(c) for c in selector["columns"] if c in header]
        else:
            wanted = [i for i in range(len(cells)) if i != idx]
        return [cells[i] for i in wanted if i < len(cells)]
    if kind == "json_path":
        # The selected value's literal text, and its parsed leaves. The span
        # of a string value is the string itself, so "null" in the file and
        # null both give the token null.
        tokens = [selection.span]
        steps = parse_path(selector.get("path"))
        try:
            doc = (load_yaml(normalize_newlines(text))
                   if path_hint.lower().endswith((".yaml", ".yml")) else json.loads(normalize_newlines(text)))
            value = doc
            for step in steps:
                value = value[step]
        except (ValueError, yaml.YAMLError, RecursionError, KeyError, IndexError, TypeError):
            return tokens
        return tokens + _leaves(value)
    return [selection.span]


def restated_value(claim, tokens) -> bool:
    """Whether claim contains any value token, compared without regard to
    case or whitespace, as a whole word or run of words."""
    c = _norm(claim or "")
    for token in tokens:
        t = _norm(token)
        if not t or not any(ch.isalnum() for ch in t):
            continue
        if re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", c):
            return True
    return False


RESTATES = ("the pointer's claim restates the value its selector returns; a pointer says where "
            "the value is and never carries it")


def check_pattern(pattern) -> str | None:
    """Why a regex selector pattern is refused, or None."""
    try:
        Program(pattern)
    except RegexError as exc:
        return str(exc)
    return None


def _regex(text: str, sel) -> Selection:
    prog = Program(sel.get("pattern"))
    found = prog.matches(text, limit=2)
    if len(found) != 1:
        return _no("regex matched %s times" % ("2 or more" if len(found) > 1 else "0"))
    caps = found[0]
    if caps[2] is None or caps[3] is None:
        return _no("the first capture group did not take part in the match")
    span = text[caps[2]:caps[3]]
    return Selection(OK, span, span)


def validate(selector) -> str | None:
    """Why a selector cannot be run at all, or None. Shape is the schema's job;
    this checks what the schema cannot."""
    if not isinstance(selector, dict) or selector.get("kind") not in KINDS:
        return UNKNOWN_KIND
    kind = selector["kind"]
    if kind == "regex":
        return check_pattern(selector.get("pattern"))
    if kind == "json_path" and parse_path(selector.get("path")) is None:
        return "json_path must be $ followed by .name, [index] or [\"key\"] steps"
    if kind == "lines":
        a, b = selector.get("from"), selector.get("to")
        if not (isinstance(a, int) and isinstance(b, int)) or a < 1 or b < a:
            return "lines needs 1 <= from <= to"
    return None
