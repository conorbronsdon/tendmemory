"""The source registry (docs/MODULES.md section 5).

`sources.yaml` in the store maps subject prefixes to the place that holds the
truth for them. It decides what counts as ground truth, so a person maintains
it: the kernel uses it only while its digest equals `source_registry_sha256`
in the receipted configuration, and setting that key is a change a person
confirms (docs/IMPLEMENTATION.md, stage 2 choices).

This module is pure: it parses the file and matches a source against it. The
store reads the source; authority.py stamps the class.

Matching (choices 54 and 55):
- `subject_prefix` is split on `/`. A `*` matches any run of characters
  inside one segment, and the pattern matches the subject's leading
  segments, so a prefix covers the subjects under it.
- `ref` must equal the source's locator exactly. A ref with a `{...}`
  template is for remote readers: a GitHub ref may template whole segments
  after the repository, and a GitLab ref its number (`{N}` is the subject's
  Nth segment, `{name}` any value); a local ref with one is inert.
- `select`, when the entry gives one, must equal the source's selector in
  every field but `columns` (which narrows what a pointer returns, never
  which span is read). A field written `"{N}"` binds to the subject's Nth
  segment, counted from 1: the source's value must slug to that segment
  (lower case, each run of other characters a single `-`). `key: "{2}"` on
  `vendor/corvane-hosting/approval-status` accepts `Corvane Hosting` and
  nothing else.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

import yaml

from . import remote, selectors
from .reader import is_local_ref
from .spans import lf_bytes

REGISTRY_FILE = "sources.yaml"

_FIELDS = {"subject_prefix", "ref", "select", "structured", "reader"}
_SEGMENT_TEMPLATE = re.compile(r"^\{([1-9][0-9]?)\}\Z")
# Selector kinds whose span has named fields. For these, `structured` names
# the fields whose values carry the source's class. The other kinds select
# free text, and only a span the entry pins with its own selector does.
FIELD_KINDS = ("table_row", "json_path")


@dataclass(frozen=True)
class Entry:
    subject_prefix: str
    ref: str
    select: dict | None
    structured: tuple
    reader: str | None
    inert: str | None = None   # why a local read cannot use this entry, or None
    # Fields the entry named structured that its reader does not declare
    # (remote-readers): they stay untrusted, and `structured` leaves them out.
    dropped: tuple = ()


REMOTE_READERS = (remote.GITHUB, remote.GITLAB)


def is_remote_entry(entry) -> bool:
    return entry.reader in REMOTE_READERS or remote.is_remote_form(entry.ref)


def ref_matches(entry, ref, subject) -> bool:
    """Whether the entry names this locator for this subject: the same
    local locator, or a GitHub or GitLab locator its ref (templates
    included) names (remote.template_matches)."""
    if is_remote_entry(entry):
        return remote.template_matches(entry.ref, ref, subject)
    return entry.ref == ref


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def prefix_matches(prefix, subject) -> bool:
    if not isinstance(prefix, str) or not isinstance(subject, str) or not prefix:
        return False
    pat, subj = prefix.split("/"), subject.split("/")
    if len(subj) < len(pat):
        return False
    for p, s in zip(pat, subj):
        if not re.fullmatch(re.escape(p).replace(r"\*", "[^/]*"), s):
            return False
    return True


def _inert(entry: dict) -> str | None:
    reader = entry.get("reader")
    if reader in REMOTE_READERS or (reader is None and remote.is_remote_form(entry["ref"])):
        # A reader named must be the one the locator's prefix names: a
        # `reader: github` entry with a gitlab: ref (or the reverse) is inert.
        if reader is not None and remote.provider(entry["ref"]) != reader:
            return "the %s reader takes %s: locators" % (reader, reader)
        # A gitlab: ref had no reader before the GitLab reader existed, so an
        # entry approved then was inert. It stays inert until a person names
        # the reader: a new reader never makes an approved entry live.
        if reader is None and remote.provider(entry["ref"]) == remote.GITLAB:
            return "a gitlab: ref needs `reader: gitlab` before it is read"
        problem = remote.template_problem(entry["ref"])
        if problem:
            return problem
        if entry.get("select") is not None:
            return "a remote entry names fields with structured, not with a selector"
        return None
    if reader not in (None, "local"):
        return "the %s reader is not provided by this version" % reader
    ref = entry["ref"]
    if "{" in ref or "}" in ref:
        return "the locator holds a template, which only remote readers expand"
    if not is_local_ref(ref):
        return "the locator is not a local file"
    for key, value in (entry.get("select") or {}).items():
        if isinstance(value, str) and ("{" in value or "}" in value) and not _SEGMENT_TEMPLATE.match(value):
            return "the selector holds a template other than a subject segment"
    return None


def parse(text):
    """(entries, problems). Any problem refuses the whole file: a registry
    the kernel cannot read in full confers nothing (fail closed)."""
    try:
        data = yaml.safe_load(text)
    except Exception as exc:  # noqa: BLE001
        # Any failure (a YAMLError, a ValueError, KeyError or AttributeError
        # from a malformed scalar tag, or a RecursionError) can quote the
        # source: give the class of the error and where, never str(exc).
        mark = getattr(exc, "problem_mark", None)
        where = (" at line %d, column %d" % (mark.line + 1, mark.column + 1)
                 if mark is not None else " (line and column unknown)")
        return [], ["sources.yaml is not valid YAML: %s%s" % (type(exc).__name__, where)]
    if data is None:
        data = []
    if not isinstance(data, list):
        return [], ["sources.yaml must be a list of entries"]
    entries, problems = [], []
    for n, item in enumerate(data, 1):
        where = "entry %d" % n
        if not isinstance(item, dict):
            problems.append("%s is not a mapping" % where)
            continue
        extra = sorted(set(map(str, item)) - _FIELDS)
        if extra:
            problems.append("%s has unknown fields: %s" % (where, ", ".join(extra)))
        prefix, ref = item.get("subject_prefix"), item.get("ref")
        if not isinstance(prefix, str) or not prefix.strip():
            problems.append("%s needs a subject_prefix" % where)
        if not isinstance(ref, str) or not ref.strip():
            problems.append("%s needs a ref" % where)
        structured = item.get("structured", [])
        if not isinstance(structured, list) or not all(isinstance(s, str) and s for s in structured):
            problems.append("%s: structured must be a list of field names" % where)
        select = item.get("select")
        if select is not None:
            if not isinstance(select, dict):
                problems.append("%s: the selector must be a mapping" % where)
            else:
                problem = selectors.validate(select)
                if problem:
                    problems.append("%s: the selector cannot run: %s" % (where, problem))
        reader = item.get("reader")
        if reader is not None and not isinstance(reader, str):
            problems.append("%s: reader must be a name" % where)
        if problems:
            continue
        fields, dropped = tuple(structured), ()
        declared = remote.declared_fields(ref) if remote.is_remote_form(ref) else None
        if declared is not None:
            # Which fields count is the registry's call, within what the
            # reader declares (MODULES section 5).
            fields = tuple(f for f in structured if f in declared)
            dropped = tuple(f for f in structured if f not in declared)
        entries.append(Entry(prefix, ref, select, fields, reader, _inert(item), dropped))
    if problems:
        return [], problems
    return entries, []


def _select_matches(pinned, given, subject: str) -> bool:
    if pinned is None:
        return True
    if not isinstance(given, dict):
        return False
    a = {k: v for k, v in pinned.items() if k != "columns"}
    b = {k: v for k, v in given.items() if k != "columns"}
    if set(a) != set(b):
        return False
    segments = subject.split("/")
    for key, want in a.items():
        got = b[key]
        m = _SEGMENT_TEMPLATE.match(want) if isinstance(want, str) else None
        if m:
            n = int(m.group(1))
            if n > len(segments) or not isinstance(got, str) or slug(got) != segments[n - 1] or not slug(got):
                return False
        elif got != want:
            return False
    return True


def entry_for(entries, subject, ref, select):
    """The first usable entry that covers this subject, names this locator,
    and pins this selector (or pins none). None when nothing matches."""
    if not isinstance(subject, str) or not isinstance(ref, str) or not isinstance(select, dict):
        return None
    for e in entries:
        if e.inert or not ref_matches(e, ref, subject) or not prefix_matches(e.subject_prefix, subject):
            continue
        if _select_matches(e.select, select, subject):
            return e
    return None


def unstructured_field(entries, subject, ref, select) -> bool:
    """Whether an approved entry, inert ones included, covers this subject
    and locator and declares structured fields, while this json_path
    selector reads a field outside them (choice 70). Such a source rests on
    the free text of a registered source: it is stamped untrusted. The rule
    only ever lowers a class."""
    if not isinstance(subject, str) or not isinstance(ref, str) or not isinstance(select, dict):
        return False
    if select.get("kind") != "json_path":
        return False
    steps = selectors.parse_path(select.get("path"))
    for e in entries:
        if not ref_matches(e, ref, subject) or not (e.structured or e.dropped) \
                or not prefix_matches(e.subject_prefix, subject):
            continue
        if not _select_matches(e.select, select, subject):
            continue
        if not steps or not isinstance(steps[0], str) or steps[0] not in e.structured:
            return True
    return False


def claim_scope(entry: Entry, select: dict, text: str):
    """(usable, texts) for a source this entry matched, read from `text`.

    usable is False when nothing the selector returns is a structured field,
    so the source cannot carry the entry's class. texts is the tuple of
    structured values a verbatim claim may lie in, or None when the whole
    selected span may hold it."""
    kind = select.get("kind")
    if kind == "table_row":
        found = selectors.table_row_cells(text, select)
        if found is None:
            return False, None
        header, cells = found
        values = tuple(cells[header.index(f)] for f in entry.structured
                       if f in header and header.index(f) < len(cells))
        return (bool(values), values or None)
    if kind == "json_path":
        steps = selectors.parse_path(select.get("path"))
        if steps and len(steps) == 1 and isinstance(steps[0], str) and steps[0] in entry.structured:
            return True, None
        return False, None
    # A free-text span carries the class only where the entry pins it.
    if entry.select is not None:
        return True, None
    return False, None


WRITABLE_WARNING = ("a registered file is only as trustworthy as who can write it; "
                    "don't register files an agent edits")


# Remote readers added after the first (GitHub). A registry that names one
# of them is approved together with that reader's name, so an approval made
# before the reader existed (when its entries were inert) never covers it:
# the new reader never makes an approved entry live under the same digest.
LATER_READERS = (remote.GITLAB,)


def readers_named(data: bytes) -> tuple:
    """The later readers (LATER_READERS) the registry's entries name, by a
    `reader` field or a ref's prefix, sorted. A file that does not parse
    names none: it is refused whole anyway."""
    try:
        entries, problems = parse(lf_bytes(data).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return ()
    if problems:
        return ()
    named = {e.reader for e in entries if e.reader in LATER_READERS}
    named |= {remote.provider(e.ref) for e in entries if remote.provider(e.ref) in LATER_READERS}
    return tuple(sorted(named))


def approval_digest(data: bytes, source_root: str) -> str:
    """What a person approves: sources.yaml together with the source root it
    is read against, as a path relative to the store root (choice 67). The
    same file over another tree is not the approved registry; the store and
    its tree copied elsewhere together still are. A registry that names a
    later remote reader also binds that reader's name, so an approval from
    before the reader existed no longer matches and must be given again; a
    registry naming none hashes as before."""
    text = lf_bytes(data) + b"\0source_root\0" + source_root.encode("utf-8")
    readers = readers_named(data)
    if readers:
        text += b"\0readers\0" + ",".join(readers).encode("utf-8")
    return hashlib.sha256(text).hexdigest()


def approved_before_readers(data: bytes, source_root: str, approved) -> bool:
    """Whether the approved digest is this very registry as a version
    without its later readers hashed it: unedited, but approved before the
    reader it names existed, so the approval must be given again."""
    if not readers_named(data) or not isinstance(approved, str):
        return False
    old = hashlib.sha256(lf_bytes(data) + b"\0source_root\0" + source_root.encode("utf-8")).hexdigest()
    return old == approved


def witness_fields(entry: Entry, select: dict, text: str):
    """The structured fields a selected span carried its class through, as
    a witness records them (choice 57), or None when it carried none. A
    free-text span pinned by the entry records no field: an empty list."""
    kind = select.get("kind")
    if kind == "table_row":
        found = selectors.table_row_cells(text, select)
        if found is None:
            return None
        header, cells = found
        fields = [f for f in entry.structured if f in header and header.index(f) < len(cells)]
        return sorted(fields) or None
    if kind == "json_path":
        steps = selectors.parse_path(select.get("path"))
        if steps and len(steps) == 1 and isinstance(steps[0], str) and steps[0] in entry.structured:
            return [steps[0]]
        return None
    return [] if entry.select is not None else None


def still_covers(entry: Entry, fields) -> bool:
    """Whether an entry of a later approval still lists every witnessed
    field as structured (or still pins a free-text span)."""
    if not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
        return False
    if not fields:
        return entry.select is not None
    return set(fields) <= set(entry.structured)


def rendered_fields_structured(entry: Entry, select: dict) -> bool:
    """Whether everything a pointer with this selector returns is a field
    the entry declares structured (DESIGN section 7, resolved text)."""
    kind = select.get("kind")
    if kind == "table_row":
        columns = select.get("columns")
        return bool(columns) and all(c in entry.structured for c in columns)
    if kind == "json_path":
        steps = selectors.parse_path(select.get("path"))
        return bool(steps) and len(steps) == 1 and isinstance(steps[0], str) and steps[0] in entry.structured
    return entry.select is not None


@dataclass(frozen=True)
class State:
    """The registry as one read finds it."""

    present: bool
    digest: str | None          # sha256 of sources.yaml as it is now
    approved_digest: str | None  # source_registry_sha256 in the receipted config
    entries: tuple
    problems: tuple
    predates_readers: bool = False  # approved unedited, before a reader it names existed

    @property
    def approved(self) -> bool:
        return self.present and self.digest is not None and self.digest == self.approved_digest \
            and not self.problems

    def usable_entries(self) -> tuple:
        return self.entries if self.approved else ()

    def describe(self) -> str:
        if not self.present:
            if self.approved_digest:
                return "source registry: sources.yaml is missing, though a digest was approved; nothing is a system of record"
            return "source registry: no sources.yaml; nothing is a system of record"
        if self.problems:
            return "source registry: sources.yaml cannot be used (%s); nothing is a system of record" % (
                "; ".join(self.problems))
        if not self.approved_digest:
            return ("source registry: sources.yaml is not approved by a person; nothing is a system of "
                    "record until `tendmem registry approve` and `config confirm`")
        if not self.approved and self.predates_readers:
            return ("source registry: sources.yaml was approved before this version's %s reader, "
                    "which it names; approve it again (`tendmem registry approve` and `config confirm`) "
                    "before it is used; nothing is a system of record until then" % ", ".join(LATER_READERS))
        if not self.approved:
            return ("source registry: sources.yaml does not match the approved digest (edited since a "
                    "person approved it); nothing is a system of record")
        inert = [e for e in self.entries if e.inert]
        text = "source registry: approved, %d %s" % (len(self.entries), "entry" if len(self.entries) == 1 else "entries")
        if inert:
            text += "; %d inert in this version (%s)" % (len(inert), "; ".join(sorted({e.inert for e in inert})))
        dropped = sorted({f for e in self.entries for f in e.dropped})
        if dropped:
            text += "; not structured, the reader does not declare them: %s" % ", ".join(dropped)
        return text
