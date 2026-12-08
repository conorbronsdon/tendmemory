"""Build the tendmemory documentation site from the repository.

Usage: python site/build_site.py [--out DIR]

Pages come from README.md (the home page), SECURITY.md and docs/*.md. JSON
schemas anywhere in the repository whose `$id` starts with
https://tendmemory.com/ are copied to the path their `$id` names, so the
`$id` resolves once the output is served at the root of tendmemory.com.

Links between pages are rewritten to the built pages. A link to a schema
points at its published copy. A link to any other file in the repository
points at that file on GitHub. The build fails on a link to a file that does
not exist, on an anchor that no heading or element defines, and on two files
that claim the same `$id` with different content.

Needs Python 3.11+ and the `markdown` package pinned in site/requirements.txt.
"""

from __future__ import annotations

import argparse
import html
import json
import posixpath
import re
import shutil
import sys
import unicodedata
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

import markdown
from markdown.extensions import Extension
from markdown.treeprocessors import Treeprocessor

REPO_ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = Path(__file__).resolve().parent
SITE_ORIGIN = "https://tendmemory.com/"
GITHUB_BASE = "https://github.com/conorbronsdon/tendmemory"
GITHUB_REF = "main"

# Directories never searched for schemas or treated as link targets.
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "_build", ".pytest_cache"}


class BuildError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


@dataclass
class Page:
    source: str  # repo-relative posix path of the markdown file
    output: str  # output-relative posix path of the html file
    title: str = ""
    nav_label: str = ""


@dataclass
class Site:
    root: Path
    pages: dict[str, Page] = field(default_factory=dict)  # by source path
    schemas: dict[str, str] = field(default_factory=dict)  # source path -> output path
    errors: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- discovery


def discover_pages(root: Path) -> dict[str, Page]:
    pages: dict[str, Page] = {}
    if (root / "README.md").is_file():
        pages["README.md"] = Page("README.md", "index.html", nav_label="Home")
    if (root / "SECURITY.md").is_file():
        pages["SECURITY.md"] = Page("SECURITY.md", "SECURITY.html", nav_label="Security")
    for md in sorted((root / "docs").glob("*.md")):
        src = f"docs/{md.name}"
        pages[src] = Page(src, f"docs/{md.stem}.html", nav_label=md.stem.title())
    return pages


def walk_files(root: Path, suffix: str):
    for path in sorted(root.rglob(f"*{suffix}")):
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts[:-1]):
            continue
        if path.is_file():
            yield path


def discover_schemas(root: Path) -> tuple[dict[str, list[Path]], list[str]]:
    """Map each tendmemory.com `$id` path to the files that declare it."""
    by_id: dict[str, list[Path]] = {}
    errors: list[str] = []
    for path in walk_files(root, ".json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        schema_id = data.get("$id") if isinstance(data, dict) else None
        if not isinstance(schema_id, str) or not schema_id.startswith(SITE_ORIGIN):
            continue
        rel = safe_id_path(schema_id[len(SITE_ORIGIN):])
        if rel is None:
            errors.append(f"{path.relative_to(root).as_posix()}: unusable $id {schema_id!r}")
            continue
        by_id.setdefault(rel, []).append(path)
    return by_id, errors


# One path segment: letters, digits, dot, underscore, hyphen; not "." or "..".
ID_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")


def safe_id_path(rel: str) -> str | None:
    """The output path for the part of a `$id` after the origin, or None if
    it could name anything outside the output directory.

    Refused: an empty path, a leading or doubled slash, backslashes, drive
    letters or any colon, "." and ".." segments, query strings, fragments,
    any character outside [A-Za-z0-9._-] in a segment, and a final segment
    that does not end in .json.
    """
    if not rel or rel.startswith("/") or rel.endswith("/"):
        return None
    segments = rel.split("/")
    if any(not ID_SEGMENT.match(s) or s in {".", ".."} for s in segments):
        return None
    if posixpath.normpath(rel) != rel:
        return None
    # A schema is served as JSON; any other extension would publish JSON
    # under, say, an .html name.
    if not rel.endswith(".json"):
        return None
    return rel


def inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------- markdown


def github_slug(text: str) -> str:
    """The anchor GitHub gives a heading: lowercase, punctuation dropped,
    spaces turned into hyphens."""
    text = unicodedata.normalize("NFC", text).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


class HeadingIds(Treeprocessor):
    def run(self, root):
        seen: dict[str, int] = {}
        for el in root.iter():
            if el.tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and "id" not in el.attrib:
                base = github_slug("".join(el.itertext()))
                n = seen.get(base, 0)
                seen[base] = n + 1
                el.set("id", base if n == 0 else f"{base}-{n}")


class LinkRewriter(Treeprocessor):
    def __init__(self, md, site: Site, page: Page):
        super().__init__(md)
        self.site = site
        self.page = page

    def run(self, root):
        for el in root.iter():
            for attr in ("href", "src"):
                if attr in el.attrib:
                    el.set(attr, rewrite_link(self.site, self.page, el.get(attr)))


class SiteExtension(Extension):
    def __init__(self, site: Site, page: Page):
        super().__init__()
        self.site = site
        self.page = page

    def extendMarkdown(self, md):
        # Priorities below 20 run after inline parsing, so heading text and
        # link elements exist.
        md.treeprocessors.register(HeadingIds(md), "tendmem_heading_ids", 6)
        md.treeprocessors.register(LinkRewriter(md, self.site, self.page), "tendmem_links", 5)
        # No raw HTML: without these two processors, an HTML block or inline
        # tag in a doc is rendered as escaped text instead of being passed
        # through, so a doc cannot inject a script or an event handler.
        md.preprocessors.deregister("html_block")
        md.inlinePatterns.deregister("html")


def rel_url(from_output: str, to_output: str) -> str:
    start = posixpath.dirname(from_output) or "."
    return posixpath.relpath(to_output, start)


ALLOWED_SCHEMES = {"http", "https", "mailto"}
SITE_HOSTS = {"tendmemory.com", "www.tendmemory.com"}
# What a browser treats as the scheme: it ignores control characters and
# spaces, so "java\tscript:" and " javascript:" both count as javascript.
SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")


DEFAULT_PORTS = {"http": 80, "https": 443, "": None}


def is_this_site(parts) -> bool:
    """Whether a parsed absolute URL points at this site: http or https (or
    scheme-relative), host tendmemory.com or www.tendmemory.com in any case
    and with or without a trailing dot or user info, on the default port."""
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        return False
    host = (parts.hostname or "").rstrip(".")
    if host not in SITE_HOSTS:
        return False
    try:
        port = parts.port
    except ValueError:
        return False
    return port is None or port == DEFAULT_PORTS[scheme] or (scheme == "" and port in (80, 443))


def link_scheme(url: str) -> str | None:
    m = SCHEME.match(re.sub(r"[\x00-\x20\x7f]", "", url))
    return m.group(1).lower() if m else None


def scheme_error(where: str, url: str) -> str | None:
    scheme = link_scheme(url)
    if scheme is not None and scheme not in ALLOWED_SCHEMES:
        return f"{where}: link {url!r} uses the scheme {scheme!r}; only http, https, mailto and relative links are allowed"
    return None


def rewrite_link(site: Site, page: Page, url: str) -> str:
    error = scheme_error(page.source, url)
    if error:
        site.errors.append(error)
        return "#"
    parts = urlsplit(url)
    if parts.scheme or parts.netloc or url.startswith("//"):
        return url  # external, or this site by absolute URL: checked after the build
    if not parts.path:
        return url  # same-page anchor, checked after the build
    frag = f"#{parts.fragment}" if parts.fragment else ""
    target = posixpath.normpath(
        posixpath.join(posixpath.dirname(page.source), unquote(parts.path))
    )
    if target == ".." or target.startswith("../"):
        site.errors.append(f"{page.source}: link {url!r} points outside the repository")
        return url
    if target in site.pages:
        return rel_url(page.output, site.pages[target].output) + frag
    if target in site.schemas:
        return rel_url(page.output, site.schemas[target]) + frag
    fs_path = site.root / target
    if fs_path.is_file():
        return f"{GITHUB_BASE}/blob/{GITHUB_REF}/{target}{frag}"
    if fs_path.is_dir() and target != ".":
        return f"{GITHUB_BASE}/tree/{GITHUB_REF}/{target}{frag}"
    site.errors.append(f"{page.source}: broken link {url!r} (no file {target})")
    return url


# Lines like <div align="center"> stop Python-Markdown from parsing what is
# inside them. GitHub renders the content anyway; drop the wrapper lines.
WRAPPER_LINE = re.compile(r"^\s*</?div(\s[^>]*)?>\s*$")


LIST_MARKER = re.compile(r"^([-*+]|\d{1,9}[.)])( {1,4}|$)")
FENCE = re.compile(r"^(```+|~~~+)")


def reindent_lists(lines: list[str]) -> list[str]:
    """Re-indent nested list content to the four-space steps Python-Markdown
    expects.

    GitHub nests list content under the column where the item's text starts
    (two or three spaces in these docs); Python-Markdown needs four spaces per
    level. Each line keeps its offset from the enclosing item's content
    column, so paragraphs, nested lists and code inside items stay attached.
    Blank lines between items do not close a list. A line that is less
    indented than an item's content closes that item.
    """
    out: list[str] = []
    stack: list[tuple[int, int]] = []  # (original content column, new content column)
    fence: tuple[str, int] | None = None  # (marker, shift) while inside a fence
    for line in lines:
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)
        if fence is not None:
            marker, shift = fence
            if stripped.startswith(marker) and not stripped[len(marker):].strip():
                fence = None
            out.append(" " * max(0, indent + shift) + stripped if stripped else line)
            continue
        if not stripped:
            out.append(line)
            continue
        while stack and indent < stack[-1][0]:
            stack.pop()
        orig_col, new_col = stack[-1] if stack else (0, 0)
        new_indent = new_col + (indent - orig_col)
        m = LIST_MARKER.match(stripped)
        if m and indent - orig_col < 4:
            width = len(m.group(0)) if m.group(2) else len(m.group(1)) + 1
            stack.append((indent + width, new_indent + 4))
        f = FENCE.match(stripped)
        if f:
            fence = (f.group(1), new_indent - indent)
        out.append(" " * new_indent + stripped)
    return out


def render_page(site: Site, page: Page) -> str:
    text = (site.root / page.source).read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if not WRAPPER_LINE.match(line)]
    text = "\n".join(reindent_lists(lines))
    md = markdown.Markdown(
        extensions=["tables", "fenced_code", "sane_lists", SiteExtension(site, page)],
        output_format="html",
    )
    body = md.convert(text)
    m = re.search(r"<h1[^>]*>(.*?)</h1>", body, re.S)
    page.title = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else page.nav_label
    return body


TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="{css}">
</head>
<body>
<header>
<a class="brand" href="{home}">tendmemory</a>
<nav>{nav}</nav>
</header>
<main>
{body}
</main>
<footer>
<p>Built from <a href="{source_url}">{source}</a>. Licensed under Apache-2.0.</p>
</footer>
</body>
</html>
"""


def page_html(site: Site, page: Page, body: str) -> str:
    nav = " ".join(
        f'<a href="{html.escape(rel_url(page.output, p.output))}"'
        + (' aria-current="page"' if p is page else "")
        + f">{html.escape(p.nav_label)}</a>"
        for p in site.pages.values()
    )
    title = page.title if page.source == "README.md" else f"{page.title} | tendmemory"
    return TEMPLATE.format(
        title=html.escape(title),
        css=html.escape(rel_url(page.output, "style.css")),
        home=html.escape(rel_url(page.output, "index.html")),
        nav=nav,
        body=body,
        source=html.escape(page.source),
        source_url=html.escape(f"{GITHUB_BASE}/blob/{GITHUB_REF}/{page.source}"),
    )


# ---------------------------------------------------------------- link check


class _Collector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.links: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        for key in ("id", "name") if tag == "a" else ("id",):
            if a.get(key):
                self.ids.add(a[key])
        for key in ("href", "src"):
            if a.get(key) is not None:
                self.links.append(a[key])


def check_links(out: Path) -> list[str]:
    """Check every link in the built HTML.

    Relative links, and absolute links to tendmemory.com itself, must name a
    file in the output, and an anchor must name an id in that page. Any link
    with a scheme other than http, https or mailto is an error.
    """
    parsed: dict[str, _Collector] = {}
    for f in sorted(out.rglob("*.html")):
        c = _Collector()
        c.feed(f.read_text(encoding="utf-8"))
        parsed[f.relative_to(out).as_posix()] = c
    errors = []
    for src, c in parsed.items():
        for url in c.links:
            error = scheme_error(src, url)
            if error:
                errors.append(error)
                continue
            parts = urlsplit(url)
            if parts.scheme or parts.netloc or url.startswith("//"):
                if not is_this_site(parts):
                    continue  # another site: not checked
                # This site by absolute URL: check it like a relative link.
                path = posixpath.normpath("/" + unquote(parts.path)).lstrip("/")
                target = path or "index.html"
            elif parts.path:
                target = posixpath.normpath(
                    posixpath.join(posixpath.dirname(src), unquote(parts.path))
                )
                if target == ".." or target.startswith("../"):
                    errors.append(f"{src}: link {url!r} leaves the site")
                    continue
            else:
                target = src
            if (out / target).is_dir():
                target = posixpath.join(target, "index.html")
            if not (out / target).is_file():
                errors.append(f"{src}: link {url!r} has no target {target}")
                continue
            frag = unquote(parts.fragment)
            if frag:
                if target not in parsed:
                    errors.append(f"{src}: link {url!r} has an anchor on a non-HTML file")
                elif frag not in parsed[target].ids:
                    errors.append(f"{src}: link {url!r}: no anchor #{frag} in {target}")
    return errors


# ---------------------------------------------------------------- build


def build(out: Path, root: Path = REPO_ROOT) -> Site:
    site = Site(root=root)
    site.pages = discover_pages(root)
    by_id, site.errors = discover_schemas(root)

    # The output directory is deleted first, so refuse one that holds the
    # repository or is a git checkout of its own.
    if inside(root, out) or (out / ".git").exists():
        raise BuildError([f"refusing to use {out} as the output directory"])
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    for rel, paths in sorted(by_id.items()):
        contents = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
        if any(c != contents[0] for c in contents[1:]):
            names = ", ".join(p.relative_to(root).as_posix() for p in paths)
            site.errors.append(f"$id {SITE_ORIGIN}{rel} is declared by files that differ: {names}")
            continue
        dest = out / rel
        if not inside(dest, out):
            site.errors.append(f"$id {SITE_ORIGIN}{rel} resolves outside the output directory")
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(paths[0], dest)
        for p in paths:
            site.schemas[p.relative_to(root).as_posix()] = rel

    bodies = {src: render_page(site, page) for src, page in site.pages.items()}
    for src, page in site.pages.items():
        dest = out / page.output
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(page_html(site, page, bodies[src]), encoding="utf-8", newline="\n")
    shutil.copyfile(SITE_DIR / "style.css", out / "style.css")

    site.errors.extend(check_links(out))
    if site.errors:
        raise BuildError(site.errors)
    return site


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=SITE_DIR / "_build")
    args = parser.parse_args(argv)
    try:
        site = build(args.out)
    except BuildError as exc:
        for e in exc.errors:
            print(f"error: {e}", file=sys.stderr)
        print(f"site build failed with {len(exc.errors)} error(s)", file=sys.stderr)
        return 1
    print(
        f"built {len(site.pages)} pages and {len(set(site.schemas.values()))} schemas "
        f"into {args.out}; all internal links and anchors resolve"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
