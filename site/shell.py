"""What every page of the site shares: the head tags, header, footer and the
hand-written pages in site/pages/.

build_site.py writes the pages. The home page, site/landing.html, is served as
it is, so its header and footer are copies; site/test_site.py fails when they
differ from the ones here.

A file in site/pages/ starts with one comment that gives its `title` and
`description`, one per line. The rest is the inside of <main>.
Links are written from the top of the site, such as `docs/INSTALL.html`.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

ORIGIN = "https://tendmemory.com/"
GITHUB = "https://github.com/conorbronsdon/tendmemory"
PYPI = "https://pypi.org/project/tendmemory/"
SOCIAL = "A gardener checks the tag on one wilted plant in a bed of healthy ones"

# The pages in the header, in order: the built file and its link text.
SITE_NAV = {
    "how-it-works.html": "How it works",
    "quickstart.html": "Quickstart",
    "faq.html": "Questions",
    "guides.html": "Docs",
}
FOOTER = {
    "Start": {
        "quickstart.html": "Quickstart",
        "how-it-works.html": "How it works",
        "explorer/index.html": "Recorded explorer",
        "faq.html": "Questions",
    },
    "Read": {
        "guides.html": "All guides",
        "docs/COMMANDS.html": "Commands",
        "docs/SPEC.html": "Record format",
        "docs/DESIGN.html": "Design",
    },
    "Project": {
        GITHUB: "GitHub",
        PYPI: "PyPI",
        "docs/ROADMAP.html": "Roadmap",
        "SECURITY.html": "Security",
        GITHUB + "/blob/main/CONTRIBUTING.md": "Contribute",
    },
}
LEAF = "M17 33C16 22 3 28 2 13c11 0 16 6 15 20M19 33C20 22 33 28 34 13c-11 0-16 6-15 20M18 18Q9 9 18 1Q27 9 18 18"


def address(output: str) -> str:
    """The public address of a built file. Cloudflare serves `a.html` at `a`
    and `a/index.html` at `a/`, and redirects the longer forms."""
    if output == "index.html" or output.endswith("/index.html"):
        return ORIGIN + output[: -len("index.html")]
    return ORIGIN + output.removesuffix(".html")


def head(title: str, description: str, output: str) -> str:
    """Head tags for search results and shared links."""
    title, description, url = (html.escape(t) for t in (title, description, address(output)))
    return f"""<title>{title}</title>
<meta name="description" content="{description}">
<link rel="canonical" href="{url}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="tendmemory">
<meta property="og:url" content="{url}">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{description}">
<meta property="og:image" content="{ORIGIN}art/social.jpg">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="{SOCIAL}">
<meta name="twitter:card" content="summary_large_image">"""


def _link(target: str, label: str, up: str, current: str = "") -> str:
    href = target if target.startswith("https:") else up + target
    return f'<a href="{html.escape(href)}"{current}>{html.escape(label)}</a>'


def header(up: str = "", here: str = "", skip: str = "#main", whole: bool = True, guide: bool = False) -> str:
    """The skip link and site header. `up` leads from the page to the top of
    the site and `here` is the page's own file, which `guide` puts under
    Docs. A build that is not `whole` has no hand-written pages to link to."""
    links = []
    for target, label in SITE_NAV.items() if whole else ():
        current = ' aria-current="page"' if target == here else ""
        if guide and target == "guides.html":
            current = ' aria-current="true"'
        links.append(_link(target, label, up, current))
    links.append(_link(GITHUB, "GitHub", up))
    nav = "\n      ".join(links)
    return f"""<a class="skip" href="{skip}">Skip to content</a>
<header>
  <div class="bar">
    <a class="brand" href="{up}index.html">
      <svg aria-hidden="true" width="29" height="29" viewBox="0 0 36 36" fill="currentColor">
        <path d="{LEAF}"/>
      </svg>
      tendmemory
    </a>
    <button class="menu" type="button" popovertarget="site-nav">Menu</button>
    <nav id="site-nav" aria-label="Site" popover>
      {nav}
    </nav>
  </div>
</header>"""


def footer(up: str = "", whole: bool = True) -> str:
    groups = "\n    ".join(
        f'<div><h2>{name}</h2><ul>{"".join(f"<li>{_link(t, label, up)}</li>" for t, label in links.items())}</ul></div>'
        for name, links in (FOOTER.items() if whole else ()))
    return f"""<footer class="site-foot">
  <div class="beds">
    <div>
      <p class="sign">tendmemory</p>
      <p>Agent memory that reads the source before it answers. Open source under Apache-2.0, by <a href="https://x.com/ConorBronsdon">Conor Bronsdon</a>, host of <a href="https://chainofthought.show/?utm_source=tendmemory&amp;utm_medium=referral&amp;utm_campaign=landing">Chain of Thought</a>.</p>
    </div>
    {groups}
  </div>
</footer>"""


def document(title: str, description: str, output: str, body: str, *, up: str = "", styles: tuple[str, ...] = (),
             body_class: str = "", skip: str = "#main", whole: bool = True, robots: str = "") -> str:
    """A page from its body. Not `whole` means a build without site/landing.html."""
    links = "".join(f'<link rel="stylesheet" href="{up}{name}">\n' for name in ("style.css", *styles))
    if whole:
        links = (f'<link rel="icon" href="{up}favicon.ico" sizes="32x32">\n'
                 f'<link rel="icon" href="{up}favicon.svg" type="image/svg+xml">\n'
                 f'<link rel="apple-touch-icon" href="{up}apple-touch-icon.png">\n') + links
    tags = head(title, description, output) if not robots else (
        f'<title>{html.escape(title)}</title>\n<meta name="robots" content="{robots}">')
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{tags}
{links}</head>
<body{f' class="{body_class}"' if body_class else ''}>
{header(up, output, skip, whole, body_class == "docs")}
{body}
{footer(up, whole)}
</body>
</html>
"""


FRONT = re.compile(r"\A<!--\n(.*?)\n-->\n", re.S)


def hand_written(path: Path) -> str:
    """A page from site/pages/, or a ValueError that says what it lacks."""
    text = path.read_text(encoding="utf-8")
    found = FRONT.match(text)
    facts = dict(line.split(": ", 1) for line in found[1].splitlines()) if found else {}
    if set(facts) != {"title", "description"}:
        raise ValueError(f"site/pages/{path.name} needs a first comment with a title and a description")
    # An unknown address can be any depth, so the 404 page counts from the top.
    lost = path.name == "404.html"
    return document(
        facts["title"], facts["description"], path.name,
        f'<main id="main" tabindex="-1">\n{text[found.end():].strip()}\n</main>',
        up="/" if lost else "", styles=("landing.css", "pages.css"), body_class="landing sub",
        robots="noindex" if lost else "")


def sitemap(outputs: list[str]) -> str:
    urls = "".join(f"  <url><loc>{html.escape(address(o))}</loc></url>\n" for o in outputs)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{urls}</urlset>\n')
