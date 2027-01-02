"""Find where a source's cited text went, from its stored digest (issue 171).

The digest is all there is to go on, so only the exact text is found: under
another heading or at other lines of the same file, or at any of those in a
file Git shows holds the same bytes as the missing one. A match only ever
becomes a proposal for a person to review.
"""
from __future__ import annotations

from . import selectors as sel
from .checks import BUDGET_SPENT
from .credentials import find_credentials
from .reader import _git_bytes, read_at

MAX_HOPS = 5            # renames followed from one missing file
MAX_LINE_WORK = 200_000  # lines hashed while sliding one range over one file
MAX_PLACES = 5          # places named when there are several
MAX_COMMITS = 20        # commits searched for the text at its old place
NEARBY = 2              # lines shown on each side of the cited text
MAX_SHOWN = 160         # characters shown of one such line
_NO_BLOB = "0" * 40


def in_text(text: str, source: dict) -> list:
    """Selectors of the source's own kind whose text has its stored digest.
    Two headings that read alike cannot be told apart, so each still counts."""
    select, want = source["select"], source["sha256"]
    here = sel.select(text, select, source["ref"])
    if here.ok and here.sha256 == want:
        return [select]
    lines = sel.normalize_newlines(text).split("\n")
    if select.get("kind") == "heading":
        return [{"kind": "heading", "heading": "%s %s" % ("#" * level, name)}
                for at, level, name in sel._headings(lines)
                if (body := sel.section(lines, at, level)) and sel.span_digest(body) == want]
    if select.get("kind") == "lines":
        size = select["to"] - select["from"] + 1
        if lines and lines[-1] == "":
            lines.pop()
        starts = range(len(lines) - size + 1)
        if size * len(starts) > MAX_LINE_WORK:
            return []
        return [{"kind": "lines", "from": n + 1, "to": n + size} for n in starts
                if (span := "\n".join(lines[n:n + size])).strip() and sel.span_digest(span) == want]
    return []


def _raw(repo, *args) -> list:
    """(old blob, new blob, status, path) for each file a Git diff lists."""
    proc = _git_bytes(repo, *args, "--raw", "--no-renames", "--no-abbrev", "-z")
    if proc.returncode:
        return []
    parts = proc.stdout.decode("utf-8", "surrogateescape").split("\0")
    out = []
    for head, path in zip(parts[::2], parts[1::2]):
        fields = head.split()
        if len(fields) == 5:
            out.append((fields[2], fields[3], fields[4], path))
    return out


def same_bytes(root, ref: str) -> list:
    """Locators of the files that hold what the missing file held, when it
    was renamed: added with the same blob in the change that removed it. An
    uncommitted rename counts once Git has it staged."""
    todo, seen, found = [ref], {ref}, []
    for _ in range(MAX_HOPS):
        following = []
        for gone in todo:
            for new in _renamed_to(root, gone):
                if new not in seen:
                    seen.add(new)
                    path, _ = root.path_for(new)
                    (found if path is not None and path.is_file() else following).append(new)
        todo = following
    return sorted(found)


def _folder(root, ref):
    """The nearest folder of a file that still exists, or None. Git runs from
    there, so a source root holding several repositories works as one that is
    a repository."""
    folder = next((p for p in (root.root / ref).parents if p.is_dir()), None)
    return folder if folder is not None and folder.is_relative_to(root.root) else None


def _renamed_to(root, ref) -> list:
    path, folder = root.root / ref, _folder(root, ref)
    if folder is None:
        return []
    top = _git_bytes(folder, "rev-parse", "--show-toplevel")
    if top.returncode:
        return []
    top = type(root.root)(top.stdout.decode("utf-8", "surrogateescape").strip()).resolve()
    try:
        name = path.relative_to(top).as_posix()
    except ValueError:
        return []
    rows = _raw(top, "diff", "--cached", "HEAD")
    if not any(status == "D" and p == name for _, _, status, p in rows):
        log = _git_bytes(top, "log", "-1", "--no-show-signature", "--format=%H", "--diff-filter=D", "--no-renames",
                         "--", name)
        commit = log.stdout.decode("ascii", "replace").strip()
        rows = _raw(top, "diff", commit + "^", commit) if commit else []
    blob = next((old for old, _, status, p in rows if status == "D" and p == name), _NO_BLOB)
    out = []
    for _, new, status, p in rows:
        if status == "A" and new == blob != _NO_BLOB:
            try:
                out.append((top / p).relative_to(root.root).as_posix())
            except ValueError:
                pass    # outside the source root
    return out


def places(root, source: dict):
    """[(locator, selector)] where the source's text is now, or None when the
    pass has no source reads left to look."""
    path, _ = root.path_for(source["ref"])
    if path is None:
        return []
    refs = [source["ref"]] if path.is_file() else same_bytes(root, source["ref"])
    out = []
    for ref in refs:
        read = root.read(ref)
        if read.reason == BUDGET_SPENT:
            return None
        if read.ok:
            out += [(ref, select) for select in in_text(read.text, dict(source, ref=ref))]
    return out


def describe(ref: str, select: dict) -> str:
    return "%s in %s" % (sel.describe(select), ref)


def text_before(root, source: dict):
    """The newest committed text of a source's file in which its selector
    still found the cited text, or None. The path passes the checks a read of
    the current file does, so history is never read through a link."""
    if root.path_for(source["ref"])[0] is None or root.link_problem(source["ref"]):
        return None
    folder = _folder(root, source["ref"])
    if folder is None:
        return None
    name = (root.root / source["ref"]).relative_to(folder).as_posix()
    log = _git_bytes(folder, "log", "--no-show-signature", "--format=%H", "-n", str(MAX_COMMITS), "--", name)
    for commit in log.stdout.decode("ascii", "replace").split():
        read = read_at(folder, commit, name)
        if read.ok:
            found = sel.select(read.text, source["select"], source["ref"])
            if found.ok and found.sha256 == source["sha256"]:
                return read.text
    return None


def _extent(text: str, select: dict, ref: str):
    """(first line, line after the last) of what a selector finds, or None
    when it has no one place in the text."""
    found = sel.select(text, select, ref)
    if not found.ok or not found.span:
        return None
    if select["kind"] == "lines":
        return select["from"] - 1, select["to"]
    if select["kind"] == "heading":
        lines = text.split("\n")
        want = " ".join(select["heading"].split(None, 1)) if select["heading"].lstrip().startswith("#") else (
            select["heading"].strip())
        at = next((i for i, level, name in sel._headings(lines)
                   if want in (name, "%s %s" % ("#" * level, name))), len(lines))
        start = next((i for i in range(at + 1, len(lines)) if lines[i].strip()), None)
        return None if start is None else (start, start + found.span.count("\n") + 1)
    at = text.find(found.span)
    if at < 0 or text.find(found.span, at + 1) >= 0:
        return None
    start = text.count("\n", 0, at)
    return start, start + found.span.count("\n") + 1


def surroundings(text: str, select: dict, ref: str) -> list:
    """The headings a source's text sits under and the nearest lines on each
    side, with the text itself left out. The digest covers none of this, so a
    person compares it to see whether the text still means the same."""
    if select["kind"] == "whole":
        return ["(the whole file is cited)"]
    if find_credentials(text):
        return ["(not shown: the file holds something shaped like a credential)"]
    text = sel.normalize_newlines(text)
    extent = _extent(text, select, ref)
    if extent is None:
        return ["(not shown: the text has no single place in the file)"]
    lines, (start, end) = text.split("\n"), extent
    under = []
    if select["kind"] == "heading" or ref.lower().endswith((".md", ".markdown", ".mdx")):
        for i, level, name in sel._headings(lines):
            if i < start:
                under = [h for h in under if h[0] < level] + [(level, name)]
    before = [ln for ln in lines[:start] if ln.strip()][-NEARBY:]
    after = [ln for ln in lines[end:] if ln.strip()][:NEARBY]
    return (["Under: " + _short(" > ".join(name for _, name in under))] if under else []) + [
        _short(ln) for ln in before] + ["[the cited text]"] + [_short(ln) for ln in after]


def _short(line: str) -> str:
    return line if len(line) <= MAX_SHOWN else line[:MAX_SHOWN] + "..."
