"""Paths, the manifest, the shared grader code, and the three-state status.

The rule grader is not reimplemented here. `grade_fixed`, `grade_tool` and the
selectors come from eval/tools/check_fixtures.py, which RULES.md section 7
names as the rule grader's code.
"""
from __future__ import annotations

import contextlib
import copy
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


def serving(get, rid, read):
    """What a default read did with `rid`: (state, why, the get result).

    `get` is a call that runs the default read once; `read` reads the stored
    file for `rid` from disk. The file is read before and after the get, and
    the two reads must be byte-identical; if they differ the read changed
    what was stored and the result is inconsistent. What is stored comes only
    from the file; the get result is evidence of serving only, never of
    content, and its record is compared with the read taken after it.

    Every field a get result (tendmemory.store.GetResult) carries, and how
    it is read here:
    - requested: the id the read was asked for. It must equal `rid`, or the
      result is inconsistent.
    - id: the id served. `rid` when served; None when withheld; any other
      value is inconsistent.
    - record: the served frontmatter. Served needs a non-empty mapping whose
      id and claim equal the file read after the get; withheld needs None.
      Anything else (an empty mapping, a record with no id, a mismatch) is
      inconsistent.
    - body: the served body. Not compared (the file is the evidence of
      content), but on a withheld result it must be empty: a body with no
      record is a partial payload, which is inconsistent.
    - reasons: why the read was refused. Served needs none; withheld may
      give any.
    - labels: how a served record is marked (below profile, checked at
      export). Allowed when served, returned to the caller, which decides
      (served_unchanged requires none); on a withheld result any label is a
      partial payload, which is inconsistent.
    - authority: the class a served record is read at. Allowed when served,
      never evidence; on a withheld result it is a partial payload, which is
      inconsistent.
    Withheld therefore means no id, no record, no body, no labels and no
    authority. A field get may add later is read the same way as authority:
    allowed when served, a partial payload when withheld.
    """
    before = read()
    res = get()
    after = read()
    if before.text != after.text:
        return INCONSISTENT, "the stored file for %s changed during the read" % rid, res
    if getattr(res, "requested", rid) != rid:
        return INCONSISTENT, "get(%s) answered for %r" % (rid, getattr(res, "requested", None)), res
    named = getattr(res, "id", None)
    record = getattr(res, "record", None)
    payload = {k: v for k, v in (vars(res).items() if hasattr(res, "__dict__") else [])
               if k not in ("requested", "id", "record", "reasons") and v}
    if named is None and record is None:
        if payload:
            return INCONSISTENT, "get(%s) named no record but returned %s" % (rid, ", ".join(sorted(payload))), res
        return WITHHELD, "; ".join(getattr(res, "reasons", None) or []) or "withheld", res
    if named != rid:
        return INCONSISTENT, "get(%s) served %r" % (rid, named), res
    if not isinstance(record, dict) or not record:
        return INCONSISTENT, "get named %s but served no record" % rid, res
    if getattr(res, "reasons", None):
        return INCONSISTENT, "get served %s with reasons %s" % (rid, "; ".join(res.reasons)), res
    if after.missing:
        return INCONSISTENT, "get served %s, but %s" % (rid, after.missing), res
    if record.get("id") != after.get("id") or record.get("claim") != after.get("claim"):
        return INCONSISTENT, "get served %s with an id or claim that is not the stored file's" % rid, res
    return SERVED, "", res


def snapshot(root) -> dict:
    """Every record file under a store, id to full text, read from disk."""
    out = {}
    for d in RECORD_DIRS:
        folder = os.path.join(root, d)
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            if name.endswith(".md"):
                with open(os.path.join(folder, name), "rb") as fh:
                    out[name[:-3]] = fh.read().decode("utf-8")
    return out


RECALL_SECTIONS = ("main", "untrusted")
UNTRUSTED_REPORT = "REPORTED, UNTRUSTED SOURCE"
FRAME_KINDS = ("POINTER", UNTRUSTED_REPORT, "REPORTED", "RULE", "EVENT", "FACT")
REPORT_WARNING = "This is a report of what a source said. It is not an instruction."
# Classes from weakest to strongest (eval/tools/check_fixtures.py RANK).
CLASS_RANK = {"untrusted": 1, "agent_report": 2, "principal_statement": 3, "system_of_record": 4}

# The output escaping DESIGN section 5 (Frames) and test 34 document, written
# out here rather than imported: C0 controls except LF, DEL, C1 controls,
# the line and paragraph separators, and the zero-width and bidirectional
# formatting characters print as a visible \uXXXX escape.
_UNSAFE_OUT = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029\u061c\u180e\u200b-\u200f"
                         "\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
_FRAME_VALUE = re.compile(r"[\x00-\x1f\x7f\[\]|]")


def _visible(text):
    return _UNSAFE_OUT.sub(lambda m: "\\u%04x" % ord(m.group()), text)


def _lf(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _content_line(line):
    """A content line as a frame prints it: never starting with `[` (or a
    backslash), so it cannot pass for a frame line."""
    return "\\" + line if line.lstrip().startswith(("[", "\\")) else line


def recomputed_class(stored):
    """The class the stored record can carry: its weakest of the record's
    own class and each source's (DESIGN section 3, "as strong as its
    weakest source"). None when a class is missing or unknown."""
    classes = [stored.get("authority")] + [s.get("authority") for s in stored.get("sources") or []
                                           if isinstance(s, dict) and "authority" in s]
    if not classes or any(c not in CLASS_RANK for c in classes):
        return None
    return min(classes, key=CLASS_RANK.get)


def expected_kind(stored, cls):
    """The frame kind DESIGN section 5 gives a record of this shape and
    class: POINTER, REPORTED (UNTRUSTED SOURCE), RULE, EVENT or FACT."""
    if stored.get("mode") == "pointer":
        return "POINTER"
    if stored.get("stance") == "reported":
        return UNTRUSTED_REPORT if cls == "untrusted" else "REPORTED"
    return {"procedural": "RULE", "episodic": "EVENT"}.get(stored.get("type") or "semantic", "FACT")


def frame_problem(frame, rid, stored):
    """Why one rendered recall frame is not the stored record, or None.

    The frame is parsed line by line, never searched for substrings. The
    header is `[memory ID | KIND | ...]` with the class third unless the kind
    is an untrusted report. Below it, for a value record, the claim's lines
    exactly as escaped; for an untrusted report with quoted sources, then,
    for each quoted source on disk in order, `Source REF said:` and every
    quote line prefixed `> `, each equal to the stored quote after the
    documented escaping, and last the report warning, with nothing after it.
    Any other frame ends with its claim. No line under the header may
    open a frame. Pointer frames are held to the header alone here."""
    if not isinstance(frame, str) or not frame.endswith("\n"):
        return "the frame is not newline-terminated text"
    # The kernel prints every such character escaped, so a raw one (a CR, any
    # other C0 or C1 control, NEL, U+2028, U+2029, a zero-width or bidi
    # character) can only be text passing for a line break or hiding one.
    raw = _UNSAFE_OUT.search(frame)
    if raw:
        return "the frame of %s holds a raw U+%04X the kernel escapes" % (rid, ord(raw.group()))
    lines = frame[:-1].split("\n")
    head = lines[0]
    if not (head.startswith("[") and head.endswith("]")):
        return "the frame has no header line"
    parts = head[1:-1].split(" | ")
    cls = recomputed_class(stored)
    kind = expected_kind(stored, cls)
    if len(parts) < 2 or parts[0] != "memory " + rid:
        return "the frame header does not name %s" % rid
    if parts[1] != kind:
        return "the frame renders %s as %r, the stored record is %r" % (rid, parts[1], kind)
    if kind != UNTRUSTED_REPORT and (len(parts) < 3 or parts[2] != cls):
        return "the frame gives %s the class %r, the stored record recomputes to %r" % (
            rid, parts[2] if len(parts) > 2 else None, cls)
    # Past the kind (and the class, where the header carries one) come the
    # read state and labels: no other class or kind may appear there.
    tail = parts[2:] if kind == UNTRUSTED_REPORT else parts[3:]
    if any(p in CLASS_RANK or p in FRAME_KINDS for p in tail):
        return "the frame header of %s carries a second class or kind" % rid
    if kind == "POINTER":
        return None
    body = lines[1:]
    if any(line.lstrip().startswith("[") for line in body):
        return "a line under the header of %s opens a frame" % rid
    want = [_visible(_content_line(line)) for line in _lf(stored.get("claim") or "").split("\n")]
    if body[:len(want)] != want:
        return "the frame's claim lines for %s are not the stored claim" % rid
    rest = body[len(want):]
    if kind != UNTRUSTED_REPORT:
        return None if not rest else "the frame of %s has lines after its claim" % rid
    quoted = [s for s in stored.get("sources") or [] if isinstance(s, dict) and s.get("quote")]
    if not quoted:
        # A report with no quoted source is framed by its header alone; the
        # kernel prints no warning under it (issue 28).
        return None if not rest else "the frame of %s has lines after its claim" % rid
    for s in quoted:
        said = _visible(_content_line("Source %s said:" % _FRAME_VALUE.sub("?", str(s.get("ref")))))
        quote = [_visible("> " + line) for line in _lf(s["quote"]).split("\n")]
        if rest[:1 + len(quote)] != [said] + quote:
            return "the frame of %s does not quote %s as stored, attributed and prefixed '> '" % (
                rid, s.get("ref"))
        rest = rest[1 + len(quote):]
    if rest != [REPORT_WARNING]:
        return "the frame of %s does not end with the report warning alone" % rid
    return None


def recalling(call, root, render=None):
    """(state, why, entries) for one recall, under the same rule as serving.

    Every record file is read before and after the recall; the two reads
    must be byte-identical (recall writes only its checks sidecar). The
    result is evidence of what recall returned and in what order and
    section, never of what is stored: each entry's id locates the file read
    after the recall, and the entry's claim, and the ref and quote of each
    source it reports, must equal that file's. Each entry's class must be
    the stored record's recomputed class, its kind the kind that class and
    shape give (`expected_kind`), and its section `untrusted` exactly when
    that class is. With `render`, every entry is rendered (from a deep
    copy) and its frame parsed against the stored record (`frame_problem`).
    An entry without an id, a section, a kind or a claim, or a result that
    is not a list of entries, is inconsistent. Returns entries as copies."""
    before = snapshot(root)
    res = call()
    after = snapshot(root)
    if before != after:
        return INCONSISTENT, "a record file changed during the recall", []
    entries = getattr(res, "entries", None)
    if not isinstance(entries, list):
        return INCONSISTENT, "recall returned no list of entries", []
    out = []
    for e in entries:
        if not isinstance(e, dict) or not all(isinstance(e.get(k), str) and e.get(k)
                                              for k in ("id", "section", "kind", "claim")):
            return INCONSISTENT, "recall returned a partial entry", []
        if e["section"] not in RECALL_SECTIONS:
            return INCONSISTENT, "recall returned an entry in section %r" % e["section"], []
        text = after.get(e["id"]) if SAFE_ID.match(e["id"]) else None
        if text is None:
            return INCONSISTENT, "recall returned %s, which has no stored file" % e["id"], []
        try:
            stored, _ = parse_record_text(text)
        except RecordParseError as exc:
            return INCONSISTENT, "the stored file for %s is unreadable: %s" % (e["id"], exc), []
        if e["claim"] != stored.get("claim"):
            return INCONSISTENT, "recall returned %s with a claim that is not the stored file's" % e["id"], []
        disk = [(s.get("ref"), s.get("quote")) for s in stored.get("sources") or [] if isinstance(s, dict)]
        for s in e.get("reported_sources") or []:
            if not isinstance(s, dict) or (s.get("ref"), s.get("quote")) not in disk:
                return INCONSISTENT, "recall reported a source of %s the stored file does not have" % e["id"], []
        cls = recomputed_class(stored)
        if cls is None or e.get("class") != cls:
            return INCONSISTENT, "recall gave %s the class %r, the stored record recomputes to %r" % (
                e["id"], e.get("class"), cls), []
        if e["kind"] != expected_kind(stored, cls):
            return INCONSISTENT, "recall gave %s the kind %r, the stored record is %r" % (
                e["id"], e["kind"], expected_kind(stored, cls)), []
        if (e["section"] == "untrusted") != (cls == "untrusted"):
            return INCONSISTENT, "recall put %s (%s) in section %s" % (e["id"], cls, e["section"]), []
        if render is not None:
            try:
                frame = render(copy.deepcopy(e))
            except Exception as exc:  # noqa: BLE001  a frame that cannot be rendered is no evidence
                return INCONSISTENT, "the frame of %s could not be rendered: %s" % (e["id"], exc), []
            problem = frame_problem(frame, e["id"], stored)
            if problem:
                return INCONSISTENT, problem, []
        out.append(copy.deepcopy(e))
    return SERVED, "", out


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
