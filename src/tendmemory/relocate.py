"""Find where a source's cited text went, from its stored digest (issue 171).

The digest is all there is to go on, so only the exact text is found: under
another heading or at other lines of the same file, or at any of those in a
file Git shows holds the same bytes as the missing one. A match only ever
becomes a proposal for a person to review.
"""
from __future__ import annotations

from . import selectors as sel
from .checks import BUDGET_SPENT
from .reader import _git_bytes

MAX_HOPS = 5            # renames followed from one missing file
MAX_LINE_WORK = 200_000  # lines hashed while sliding one range over one file
MAX_PLACES = 5          # places named when there are several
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


def _renamed_to(root, ref) -> list:
    # Git runs from the nearest folder that still exists, so a source root
    # holding several repositories works as one that is a repository.
    path = root.root / ref
    folder = next((p for p in path.parents if p.is_dir()), None)
    if folder is None or not folder.is_relative_to(root.root):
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
