"""Record files: YAML frontmatter plus a markdown body (docs/SPEC.md).

File rules the schema cannot see (conformance/README.md):

0. The file starts with a line that is exactly ---, and the frontmatter ends
   at the next line that is exactly ---. Text before the opening line is an
   error. Only CRLF line endings are folded to LF before the check.
1. A sensitive stub has an empty markdown body.
2. On a source with a quote and no selector, sha256 is the span digest of the
   quote.
"""
from __future__ import annotations

import contextlib
import copy
import os
import re
import tempfile
from contextvars import ContextVar
from pathlib import Path

import yaml

from .spans import span_digest

DELIM = "---"

# Field order on write. Unknown keys are kept after these, in their own order,
# so that a record using a field this list misses still round-trips.
FIELD_ORDER = (
    "schema_version", "id", "type", "mode", "subject", "claim", "stance", "event_stage",
    "scope", "status", "valid_from", "valid_to", "recorded_at", "supersedes", "superseded_by",
    "retraction", "erasure", "sensitive", "sidecar", "pointer", "sources", "authority",
    "confirmation", "derived_from", "depends_on", "invalidated_if", "review", "retrieval",
    "access", "entities", "created_by",
)


class RecordFileError(ValueError):
    """The file is not a well-formed record file."""


_parsed_files = ContextVar("parsed_files", default=None)


@contextlib.contextmanager
def repeated_record_reads():
    """Share small parses across lint passes. Every pass still reads the file."""
    parsed = {}
    token = _parsed_files.set(parsed)
    try:
        yield
    finally:
        parsed.clear()
        _parsed_files.reset(token)


def split_record_file(text: str):
    """Return (frontmatter dict, body) or raise RecordFileError."""
    parsed = _parsed_files.get()
    if parsed is not None and len(text) <= 2048:
        if text in parsed:
            return copy.deepcopy(parsed[text])
        parts = _split_record_file(text)
        if len(parsed) < 10_000:
            try:
                parsed[text] = copy.deepcopy(parts)
            except RecursionError:
                pass  # A deeply nested document can parse but fail to copy.
        return parts
    return _split_record_file(text)


# Use LibYAML's safe loader only for the common single-line block form
# produced by render_record_file. Keep unusual YAML constructs, Unicode
# line breaks, deep nesting and all diagnostics on the reference path.
# No directives, anchors, tags, flow collections or multiline values. A plain
# value starts with a letter, digit, _ or (, and holds printable ASCII with no
# colon before a space or at the end, and no # after a space.
_C_SAFE = getattr(yaml, "CSafeLoader", None)
_SIMPLE_LINE = re.compile(
    r" {0,32}(?:- )?[a-zA-Z_][a-zA-Z0-9_]*:"
    r"(?: (?:[a-zA-Z0-9_(](?:[^\x00-\x1f\x7f:#]|:(?=[^ ])|(?<! )#)*|'(?:[^'\x00-\x1f\x7f]|'')*'))?"
)


def _load_frontmatter(front):
    if (_C_SAFE is not None and len(front) <= 8192 and front.isascii()
            and all(_SIMPLE_LINE.fullmatch(line) for line in front.split("\n"))):
        try:
            return yaml.load(front, Loader=_C_SAFE)
        except (yaml.YAMLError, ValueError, OverflowError):
            pass  # Use the same exception class and location on all installations.
    return yaml.safe_load(front)


def _split_record_file(text: str):
    lines = text.replace("\r\n", "\n").split("\n")
    if lines[0] != DELIM:
        raise RecordFileError("file does not start with a --- line")
    try:
        end = lines.index(DELIM, 1)
    except ValueError:
        raise RecordFileError("frontmatter is not closed by a --- line") from None
    try:
        record = _load_frontmatter("\n".join(lines[1:end]))
    except Exception as exc:  # noqa: BLE001
        # Any failure (a YAMLError, a ValueError from a bad !!int or !!float,
        # a RecursionError) can quote the source, which can be a private
        # claim: give the class of the error and where, never str(exc).
        mark = getattr(exc, "problem_mark", None)
        where = (" at line %d, column %d" % (mark.line + 2, mark.column + 1)
                 if mark is not None else " (line and column unknown)")
        raise RecordFileError("frontmatter is not valid YAML: %s%s"
                              % (type(exc).__name__, where)) from None
    if not isinstance(record, dict):
        raise RecordFileError("frontmatter is not a mapping")
    return record, "\n".join(lines[end + 1:])


def quote_sources(record: dict) -> list:
    """Sources and retraction evidence whose span is their quote (no selector)."""
    sources = record.get("sources")
    items = list(sources) if isinstance(sources, list) else []
    retraction = record.get("retraction")
    evidence = retraction.get("evidence") if isinstance(retraction, dict) else None
    items += list(evidence) if isinstance(evidence, list) else []
    return [s for s in items if isinstance(s, dict) and "sha256" in s and "quote" in s and "select" not in s]


def file_errors(text: str) -> list:
    """The file-level rules. Returns messages; empty when the file passes."""
    try:
        record, body = split_record_file(text)
    except RecordFileError as exc:
        return [str(exc)]
    return parsed_file_errors(record, body)


def parsed_file_errors(record: dict, body: str) -> list:
    """Apply file rules to both parts of the same split_record_file result."""
    errors = []
    if record.get("sensitive") and body.strip():
        errors.append("sensitive stub has a markdown body")
    for source in quote_sources(record):
        if not isinstance(source["quote"], str) or span_digest(source["quote"]) != source["sha256"]:
            errors.append("span digest does not match its quote")
    return errors


def _ordered(record: dict) -> dict:
    out = {k: record[k] for k in FIELD_ORDER if k in record}
    for k, v in record.items():
        if k not in out:
            out[k] = v
    return out


class _Dumper(yaml.SafeDumper):
    def increase_indent(self, flow=False, indentless=False):
        # Indent list items under their key, as the examples are written.
        return super().increase_indent(flow, False)


def _str_rep(dumper, value):
    # Multi-line strings as literal blocks keep line structure readable.
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _str_rep)


def render_record_file(record: dict, body: str = "") -> str:
    """Serialize a record. The result always parses back to the same record.

    Dates and timestamps are strings in the record, and PyYAML quotes any
    string that would otherwise load as another type, so they stay strings.
    """
    front = yaml.dump(
        _ordered(record), Dumper=_Dumper, sort_keys=False, allow_unicode=True,
        default_flow_style=False, width=1000,
    )
    if record.get("sensitive") and body:
        raise RecordFileError("a sensitive stub is written with an empty body")
    body = body.replace("\r\n", "\n")
    if body and not body.startswith("\n"):
        body = "\n" + body
    if body and not body.endswith("\n"):
        body += "\n"
    text = DELIM + "\n" + front + DELIM + "\n" + body
    parsed, parsed_body = split_record_file(text)
    if parsed != record:
        raise RecordFileError("record does not round-trip through its file form")
    if parsed_body.strip() != body.strip():
        raise RecordFileError("body does not round-trip through its file form")
    return text


def _write_fd(fd, data) -> None:
    """Write all of data to fd. Tests inject a fault here."""
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _staged(path: Path, data: bytes) -> Path:
    """data in a fresh temporary file beside path, fsynced and closed."""
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tendmem-", suffix=".tmp")
    try:
        try:
            _write_fd(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
    return Path(tmp)


def replace_file(path, data: bytes) -> None:
    """Replace path with data atomically: a temporary file in the same
    directory, fsync, then os.replace. path is never written in place, so a
    failure partway (a full disk, say) leaves it as it was."""
    path = Path(path)
    tmp = _staged(path, data)
    try:
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def create_file(path, data: bytes) -> None:
    """Create path with data, never overwriting it and never leaving it
    partly written: a temporary file in the same directory, fsync, then a
    hard link, which fails if path exists. Raises FileExistsError."""
    path = Path(path)
    tmp = _staged(path, data)
    try:
        os.link(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            os.remove(tmp)


def write_text_lf(path, text: str) -> None:
    """Write UTF-8 with LF line endings on every platform."""
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def read_text(path) -> str:
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()
