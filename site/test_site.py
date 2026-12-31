"""Tests for the documentation site build.

Run with: python site/test_site.py

These live here, not under tests/, because they need the `markdown` package
from site/requirements.txt, which the package's own test matrix does not
install.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import textwrap
import unittest
from html.parser import HTMLParser
from unittest import mock
from pathlib import Path
from urllib.parse import urljoin

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_site  # noqa: E402
import shell  # noqa: E402

REPO_ROOT = build_site.REPO_ROOT


def pictures(page: str) -> set[str]:
    """Every picture the home page names, each srcset choice included, as a
    path from the top of the site."""
    found = re.findall(r'\bsrc="([^"]+)"', page)
    found += [choice.split()[0] for choices in re.findall(r'\bsrcset="([^"]+)"', page) for choice in choices.split(",")]
    found += re.findall(r'\bcontent="(%s[^"]+\.(?:jpg|png|webp))"' % re.escape(build_site.SITE_ORIGIN), page)
    return {urljoin(build_site.SITE_ORIGIN, address).removeprefix(build_site.SITE_ORIGIN) for address in found}


def linked_screens(page: str) -> list[str]:
    return re.findall(r'href="([a-z-]+\.html)', page)


def on_a_phone(page: str) -> str:
    """The part of a recorded screen that shows at 800 pixels or less."""
    hidden = [("<article", "</article>")]
    if '<body class="reading">' in page:
        hidden = [('<nav id="filters"', "</nav>"), ('<section class="list"', "</section>"), ("<h1", "</h1>")]
    for start, end in hidden:
        page = re.sub(re.escape(start) + ".*?" + re.escape(end), "", page, count=1, flags=re.S)
    return page


def repo_ids() -> dict[str, list[Path]]:
    """Every tendmemory.com `$id` in the repository, found independently of
    the build's own discovery code."""
    ids: dict[str, list[Path]] = {}
    for path in REPO_ROOT.rglob("*.json"):
        rel = path.relative_to(REPO_ROOT)
        if any(part in build_site.SKIP_DIRS for part in rel.parts):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(data, dict) and isinstance(data.get("$id"), str):
            ids.setdefault(data["$id"], []).append(path)
    return ids


def active_markup(page: str) -> list[str]:
    """Markup in a page that would run code, set styles inline or load from
    another host."""
    found: list[str] = []

    class Finder(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag in {"script", "style", "iframe", "object", "embed", "base"}:
                found.append(tag)
            if tag == "link" and dict(attrs).get("rel", "").lower() != "canonical" and "//" in (dict(attrs).get("href") or ""):
                found.append("link href")
            for name, value in attrs:
                if name.startswith("on") or name == "style" or name in {"src", "srcset"} and "//" in (value or ""):
                    found.append(f"{tag} {name}")

    Finder().feed(page)
    return found


def write_tree(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text), encoding="utf-8")


class RealRepoBuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls._tmp.name) / "out"
        cls.site = build_site.build(cls.out)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_repo_has_schema_ids(self):
        ids = repo_ids()
        self.assertIn("https://tendmemory.com/schema/record-schema.json", ids)
        self.assertIn("https://tendmemory.com/schema/sidecar-schema.json", ids)

    def test_every_id_maps_to_a_file_in_the_output(self):
        for schema_id, sources in repo_ids().items():
            with self.subTest(schema_id=schema_id):
                self.assertTrue(
                    schema_id.startswith("https://tendmemory.com/"),
                    f"{schema_id} is not under https://tendmemory.com/",
                )
                served = self.out / schema_id[len("https://tendmemory.com/"):]
                self.assertTrue(served.is_file(), f"{schema_id} has no file at {served}")
                published = json.loads(served.read_text(encoding="utf-8"))
                self.assertEqual(published["$id"], schema_id)
                for src in sources:
                    self.assertEqual(
                        json.loads(src.read_text(encoding="utf-8")),
                        published,
                        f"{src} differs from the published {schema_id}",
                    )

    def test_every_doc_has_a_page(self):
        expected = {
            "index.html", "overview.html", "SECURITY.html", "adapters/index.html", "adapters/claude-code/index.html",
            "adapters/codex/index.html", "sdk/typescript/index.html", "examples/index.html",
            "npm/index.html", "npm/RELEASING.html", "conformance/index.html", "eval/index.html",
            "eval/RULES.html",
            "how-it-works.html", "quickstart.html", "faq.html", "guides.html", "404.html",
        } | {
            f"docs/{p.stem}.html" for p in (REPO_ROOT / "docs").glob("*.md")
        }
        built = {p.relative_to(self.out).as_posix() for p in self.out.rglob("*.html")}
        expected |= {"explorer/" + p.name for p in (REPO_ROOT / "site/explorer").glob("*.html")}
        self.assertEqual(built, expected)

    def test_offline_pages_and_navigation(self):
        for page in self.site.pages.values():
            with self.subTest(page=page.source):
                text = (self.out / page.output).read_text(encoding="utf-8")
                self.assertNotIn("<script", text)
                self.assertNotRegex(text, r'src="(?:https?:)?//')
                self.assertIn('class="skip" href="#doc-main"', text)
                self.assertIn('class="browse" href="#doc-guides"', text)
                self.assertIn('class="close" href="#doc-main"', text)
                self.assertEqual(text.count('aria-current="page"'), 1)
                nav = text.split('<nav id="doc-guides"', 1)[1].split("</nav>", 1)[0]
                for destination in self.site.pages.values():
                    href = build_site.rel_url(page.output, destination.output)
                    self.assertIn(f'href="{href}"', nav)

    def test_recorded_explorer_runs_nothing_and_every_screen_is_reachable(self):
        pages = {p.name: p.read_text(encoding="utf-8") for p in (self.out / "explorer").glob("*.html")}
        self.assertIn("corvane.html", pages)
        for name, page in pages.items():
            with self.subTest(page=name):
                self.assertEqual(active_markup(page), [])
                self.assertIn("<strong>Recorded copy.</strong>", page)
                # A hidden link would count below as a way to a screen.
                self.assertNotRegex(page, r"<[^>]*\shidden[\s=>]")
        # The home page's picture of the explorer opens the first screen.
        self.assertIn('<a href="explorer/index.html"><img src="explorer.png"',
                      (self.out / "index.html").read_text(encoding="utf-8"))
        # Every screen is one tap from another, also on a phone, where an open
        # memory hides the filters and the list.
        css = (self.out / "explorer/explorer.css").read_text(encoding="utf-8")
        # on_a_phone drops what these rules hide. A new one must be added there.
        self.assertEqual([" ".join(rule.split()) for rule in re.findall(r"([^{}]*)\{[^{}]*display:\s*none", css)],
                         ["[hidden]", "#results .result-pages", "#back", ".local", "article",
                          "body.reading .list,body.reading #filters,body.reading h1", ".excerpt",
                          ".actions #settings [data-icon]", ".result-pages :is(button,a) span"])
        self.assertIn("  body.reading article {display:block}", css)
        for narrow in (False, True):
            found, todo = set(), ["index.html"]
            while todo:
                name = todo.pop()
                if name not in found:
                    found.add(name)
                    todo += linked_screens(on_a_phone(pages[name]) if narrow else pages[name])
            with self.subTest(narrow=narrow):
                self.assertEqual(found, set(pages))

    def test_landing_page_is_the_home_page_and_runs_nothing(self):
        home = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertEqual(home, (REPO_ROOT / "site/landing.html").read_text(encoding="utf-8"))
        self.assertEqual(active_markup(home), [])
        self.assertEqual(active_markup('<SCRIPT>x</SCRIPT><img src="//x.test/a" OnError=x><p style="a">'
                                       '<link rel="stylesheet" href="https://x.test/a.css">'),
                         ["script", "img src", "img onerror", "p style", "link href"])
        # The prompt for an agent is the same on the page, in the README and in the guide.
        prompt = home.split('aria-label="Prompt for your agent"><code>', 1)[1].split("</code>", 1)[0]
        self.assertIn("Ask me before you", prompt)
        for text in (home, (REPO_ROOT / "README.md").read_text(encoding="utf-8"),
                     (REPO_ROOT / "docs" / "AGENT_SETUP.md").read_text(encoding="utf-8")):
            self.assertEqual(text.count(prompt), 1)
        # The install line on the page is the one the README gives.
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        command = home.split('aria-label="Demo command"><code>', 1)[1].split("</code>", 1)[0]
        self.assertIn(f"\n{command}\n", readme)
        for name in ("landing.css", "favicon.svg", "explorer.png", "_headers"):
            self.assertTrue((self.out / name).is_file())
        # Every picture the page names is served, and every picture served is used.
        art = REPO_ROOT / "site/art"
        served = {"art/" + p.relative_to(art).as_posix() for p in art.rglob("*") if p.is_file()}
        self.assertEqual(pictures(home), served | {"explorer.png"})
        self.assertTrue(all((self.out / name).is_file() for name in pictures(home)))
        self.assertEqual(pictures('<img src="/missing/art/a.jpg" srcset="missing.webp 1x, ./art/c.jpg 2x">'
                                  '<meta content="https://tendmemory.com/art/d.jpg">'),
                         {"missing/art/a.jpg", "missing.webp", "art/c.jpg", "art/d.jpg"})

    def test_pictures_are_added_to_a_folder_a_schema_already_made(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, dest = Path(tmp) / "art", Path(tmp) / "out/art"
            for name in ("new.jpg", "deep/new.jpg", "taken.jpg", "file/new.jpg"):
                (source / name).parent.mkdir(parents=True, exist_ok=True)
                (source / name).write_text("picture", encoding="utf-8")
            dest.mkdir(parents=True)
            for name in ("schema.json", "taken.jpg", "file"):
                (dest / name).write_text("schema", encoding="utf-8")
            site = build_site.Site(root=Path(tmp))
            with mock.patch.object(build_site, "SITE_DIR", Path(tmp)):
                build_site.copy_new(site, source, dest)
            self.assertEqual(site.errors, ["site/art/file/new.jpg needs a folder where the output already has a file",
                                           "site/art/taken.jpg would replace a file already in the output"])
            self.assertEqual({p.relative_to(dest).as_posix(): p.read_text(encoding="utf-8")
                              for p in dest.rglob("*") if p.is_file()},
                             {"schema.json": "schema", "taken.jpg": "schema", "file": "schema",
                              "new.jpg": "picture", "deep/new.jpg": "picture"})

    def test_home_guides_and_runtime_walkthroughs(self):
        home = (self.out / "overview.html").read_text(encoding="utf-8")
        starts = home.split('aria-label="Quick starts"', 1)[1].split("</nav>", 1)[0]
        for name in ("INSTALL", "EXPLORER", "IMPORT", "MCP"):
            self.assertIn(f'href="docs/{name}.html"', starts)
        adapters = (self.out / "adapters/index.html").read_text(encoding="utf-8")
        article = adapters.split("<article>", 1)[1].split("</article>", 1)[0]
        for runtime in ("claude-code", "codex"):
            self.assertIn(f'href="{runtime}/index.html"', article)

    def test_link_check_passes_on_output(self):
        self.assertEqual(build_site.check_links(self.out), [])

    def test_no_md_links_left(self):
        for page in self.out.rglob("*.html"):
            text = page.read_text(encoding="utf-8")
            for href in __import__("re").findall(r'href="([^"]+)"', text):
                if not href.startswith("http"):
                    self.assertNotRegex(href, r"\.md(#|$)", f"{page}: {href}")


class FixtureBuilds(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "repo"
        self.out = Path(self._tmp.name) / "out"
        write_tree(
            self.root,
            {
                "README.md": """\
                    # Project

                    See [the spec](docs/SPEC.md#2-rules), [the schema](docs/s.json),
                    [code](src/) and [license](LICENSE).
                    """,
                "LICENSE": "license text\n",
                "src/x.py": "",
                "docs/SPEC.md": """\
                    # Spec

                    ## 2. Rules

                    ## 2. Rules

                    Back to [top](#spec), the [second](#2-rules-1), [home](../README.md).

                    1. Item
                       - nested
                    """,
                "docs/s.json": '{"$id": "https://tendmemory.com/schema/s.json"}\n',
            },
        )

    def tearDown(self):
        self._tmp.cleanup()

    def build(self):
        return build_site.build(self.out, root=self.root)

    def test_good_fixture_builds_and_rewrites(self):
        self.build()
        index = (self.out / "index.html").read_text(encoding="utf-8")
        self.assertIn('href="docs/SPEC.html#2-rules"', index)
        self.assertIn('href="schema/s.json"', index)
        self.assertIn('href="https://github.com/conorbronsdon/tendmemory/tree/main/src"', index)
        self.assertIn('href="https://github.com/conorbronsdon/tendmemory/blob/main/LICENSE"', index)
        spec = (self.out / "docs/SPEC.html").read_text(encoding="utf-8")
        self.assertIn('id="2-rules-1"', spec)
        self.assertIn('href="../index.html"', spec)
        self.assertRegex(spec, r"<li>Item<ul>\s*<li>nested</li>")
        self.assertTrue((self.out / "schema/s.json").is_file())

    def test_local_guides_and_absolute_site_links_keep_anchors(self):
        write_tree(self.root, {
            "adapters/codex/README.md": "# Codex\n\n## Setup\n",
            "adapters/codex/private.md": "# Private\n",
            "docs/EXTRA_GUIDE.md": """\
                # Extras

                [Setup](../adapters/codex/#setup)
                [The spec](https://tendmemory.com/docs/SPEC.html?view=plain#2-rules)
                [Schema](//www.tendmemory.com/schema/s.json)
                [Home](https://tendmemory.com/)
                """,
        })
        self.build()
        page = (self.out / "docs/EXTRA_GUIDE.html").read_text(encoding="utf-8")
        self.assertIn('aria-current="page">Extra Guide', page)
        article = page.split("<article>", 1)[1].split("</article>", 1)[0]
        self.assertIn('href="../adapters/codex/index.html#setup"', article)
        self.assertIn('href="SPEC.html?view=plain#2-rules"', article)
        self.assertIn('href="../schema/s.json"', article)
        self.assertIn('href="../index.html"', article)
        self.assertFalse((self.out / "adapters/codex/private.html").exists())

    def test_workflow_guide_labels(self):
        expected = {"STATUS": "Store status", "BIND_JSON": "Review legacy JSON types",
                    "COSTS": "Cost estimates", "CONTEXT_STORE": "Context store"}
        write_tree(self.root, {f"docs/{name}.md": "# A guide" for name in expected})
        self.build()
        home = (self.out / "index.html").read_text(encoding="utf-8")
        for name, label in expected.items():
            self.assertIn(f'href="docs/{name}.html">{label}</a>', home)

    def test_outline_escapes_labels_and_distinguishes_repeated_headings(self):
        write_tree(self.root, {"docs/EXTRA.md": "# Guide\n\n## A & B\n\n## A & B\n\n## `<tag>`\n"})
        self.build()
        text = (self.out / "docs/EXTRA.html").read_text(encoding="utf-8")
        outline = text.split('aria-label="On this page"', 1)[1].split("</nav>", 1)[0]
        self.assertIn('href="#a--b">A &amp; B', outline)
        self.assertIn('href="#a--b-1">A &amp; B', outline)
        self.assertIn("&lt;tag&gt;", outline)
        self.assertNotIn("<tag>", outline)

    def test_badges_keep_text_and_intro_lists_render(self):
        write_tree(self.root, {"docs/EXTRA.md": """\
            # Guide

            [![Support](https://example.org/badge.svg)](https://example.org)

            Steps
            - First
            - Second

            ```
            Commands
            - untouched
            ```
            """})
        self.build()
        text = (self.out / "docs/EXTRA.html").read_text(encoding="utf-8")
        self.assertIn('href="https://example.org"><span class="badge">Support</span>', text)
        self.assertNotIn("badge.svg", text)
        self.assertRegex(text, r"<ul>\s*<li>First</li>\s*<li>Second</li>")
        self.assertIn("Commands\n- untouched", text)

    def assert_fails(self, needle: str):
        with self.assertRaises(build_site.BuildError) as ctx:
            self.build()
        joined = "\n".join(ctx.exception.errors)
        self.assertIn(needle, joined)

    def test_broken_file_link_fails(self):
        write_tree(self.root, {"docs/EXTRA.md": "# Extra\n\n[gone](MISSING.md)\n"})
        self.assert_fails("broken link 'MISSING.md'")

    def test_broken_anchor_to_other_page_fails(self):
        write_tree(self.root, {"docs/EXTRA.md": "# Extra\n\n[x](SPEC.md#no-such-heading)\n"})
        self.assert_fails("no anchor #no-such-heading in docs/SPEC.html")

    def test_broken_same_page_anchor_fails(self):
        write_tree(self.root, {"docs/EXTRA.md": "# Extra\n\n[x](#nowhere)\n"})
        self.assert_fails("no anchor #nowhere in docs/EXTRA.html")

    def test_link_outside_repo_fails(self):
        write_tree(self.root, {"docs/EXTRA.md": "# Extra\n\n[x](../../elsewhere.md)\n"})
        self.assert_fails("points outside the repository")

    def test_conflicting_ids_fail(self):
        write_tree(
            self.root,
            {"other/s.json": '{"$id": "https://tendmemory.com/schema/s.json", "x": 1}\n'},
        )
        self.assert_fails("is declared by files that differ")

    def test_identical_duplicate_ids_are_fine(self):
        write_tree(self.root, {"other/s.json": '{"$id": "https://tendmemory.com/schema/s.json"}\n'})
        self.build()

    # ---- $id paths that would write outside the output directory

    def assert_id_rejected(self, rel: str, escape: Path | None = None):
        write_tree(
            self.root,
            {"other/bad.json": json.dumps({"$id": "https://tendmemory.com/" + rel}) + "\n"},
        )
        with self.assertRaises(build_site.BuildError) as ctx:
            self.build()
        self.assertTrue(
            any("unusable $id" in e for e in ctx.exception.errors), ctx.exception.errors
        )
        if escape is not None:
            self.assertFalse(escape.exists(), f"the build wrote {escape}")

    # Every escape target is inside the test's own temporary directory, so a
    # build that wrongly honours the path writes there and nowhere else.

    def test_id_with_absolute_path_is_rejected(self):
        # On POSIX "/<tmp>/escape.json"; on Windows "C:/<tmp>/escape.json".
        escape = Path(self._tmp.name) / "escape.json"
        self.assert_id_rejected(escape.as_posix(), escape)

    def test_id_with_leading_slash_is_rejected(self):
        # "//<tmp>/escape1.json" on POSIX, "/<tmp without drive>/escape1.json" on Windows.
        escape = Path(self._tmp.name) / "escape1.json"
        no_drive = escape.as_posix()[len(escape.drive):]
        self.assert_id_rejected("/" + no_drive.lstrip("/") if escape.drive else "/" + no_drive, escape)

    def test_id_with_backslashes_is_rejected(self):
        escape = Path(self._tmp.name) / "escape2.json"
        self.assert_id_rejected(r"schema\..\..\escape2.json", escape)

    def test_id_with_dot_segments_is_rejected(self):
        escape = Path(self._tmp.name) / "escape3.json"
        self.assert_id_rejected("schema/../../escape3.json", escape)

    def test_id_with_drive_letter_is_rejected(self):
        escape = Path(self._tmp.name) / "escape4.json"
        if escape.drive:
            self.assert_id_rejected(escape.as_posix(), escape)
        else:
            self.assert_id_rejected("C:/escape4.json")

    # ---- raw HTML and link schemes

    def test_raw_html_is_escaped(self):
        write_tree(
            self.root,
            {
                "docs/EXTRA.md": (
                    "# Extra\n\n<script>alert(1)</script>\n\n"
                    "Inline <img src=x onerror=alert(1)> and <b onclick=alert(2)>bold</b>.\n"
                )
            },
        )
        self.build()
        out = (self.out / "docs/EXTRA.html").read_text(encoding="utf-8")
        self.assertNotIn("<script", out)
        self.assertNotIn("<img src=x", out)
        self.assertNotIn("<b onclick", out)
        self.assertIn("&lt;script&gt;", out)

    def test_disallowed_link_schemes_fail(self):
        for url in (
            "javascript:alert(1)",
            "JavaScript:alert(1)",
            " javascript:alert(1)",
            "java\tscript:alert(1)",
            "data:text/html;base64,PHNjcmlwdD4=",
            "vbscript:msgbox(1)",
            "file:///etc/passwd",
        ):
            with self.subTest(url=url):
                write_tree(self.root, {"docs/EXTRA.md": f"# Extra\n\n[x](<{url}>) ![i](<{url}>)\n"})
                self.assert_fails("scheme")

    def test_allowed_link_schemes_pass(self):
        write_tree(
            self.root,
            {
                "docs/EXTRA.md": (
                    "# Extra\n\n[a](https://example.org/x) [b](http://example.org) "
                    "[c](mailto:someone@example.org) [d](SPEC.md)\n"
                )
            },
        )
        self.build()

    # ---- absolute links to the site itself

    def test_same_origin_link_to_missing_file_fails(self):
        write_tree(
            self.root,
            {"docs/EXTRA.md": "# Extra\n\n[x](https://tendmemory.com/schema/missing.json)\n"},
        )
        self.assert_fails("schema/missing.json")

    def test_same_origin_link_to_missing_anchor_fails(self):
        write_tree(
            self.root,
            {"docs/EXTRA.md": "# Extra\n\n[x](https://tendmemory.com/docs/SPEC.html#nope)\n"},
        )
        self.assert_fails("no anchor #nope")

    def test_same_origin_link_with_explicit_port_is_checked(self):
        for url in (
            "https://tendmemory.com:443/schema/missing.json",
            "http://tendmemory.com:80/schema/missing.json",
            "https://TendMemory.COM./schema/missing.json",
            "https://user@tendmemory.com/schema/missing.json",
        ):
            with self.subTest(url=url):
                write_tree(self.root, {"docs/EXTRA.md": f"# Extra\n\n[x]({url})\n"})
                self.assert_fails("schema/missing.json")

    def test_other_port_is_another_site(self):
        write_tree(
            self.root,
            {"docs/EXTRA.md": "# Extra\n\n[x](https://tendmemory.com:8443/anything)\n"},
        )
        self.build()

    def test_id_must_name_a_json_file(self):
        for rel in ("schema/s.html", "schema/s", "index.html", "schema/s.json.html"):
            with self.subTest(rel=rel):
                self.assert_id_rejected(rel)

    def test_same_origin_links_that_resolve_pass(self):
        write_tree(
            self.root,
            {
                "docs/EXTRA.md": (
                    "# Extra\n\n[x](https://tendmemory.com/schema/s.json) "
                    "[y](https://tendmemory.com/docs/SPEC.html#2-rules) [z](https://tendmemory.com/)\n"
                )
            },
        )
        self.build()


class Slugs(unittest.TestCase):
    def test_github_slugs(self):
        cases = {
            "14. hybrid-index, extra-curators, cost-ledger": "14-hybrid-index-extra-curators-cost-ledger",
            "5. What the spec leaves out: signing": "5-what-the-spec-leaves-out-signing",
            "The `tendmem` command": "the-tendmem-command",
            "snake_case stays": "snake_case-stays",
        }
        for text, slug in cases.items():
            self.assertEqual(build_site.github_slug(text), slug)


class Page(HTMLParser):
    """The parts of a built page that the tests below read."""

    def __init__(self, path: Path):
        super().__init__()
        self.meta: dict[str, str] = {}
        self.canonical = self.title = ""
        self.headings: list[int] = []
        self.links: list[str] = []
        self.images: list[dict] = []
        self.ids: list[str] = []
        self._title = False
        self.text = path.read_text(encoding="utf-8")
        self.feed(self.text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and "content" in a:
            self.meta[a.get("name") or a.get("property")] = a["content"]
        if tag == "link" and a.get("rel") == "canonical":
            self.canonical = a["href"]
        if re.fullmatch("h[1-6]", tag):
            self.headings.append(int(tag[1]))
        if tag == "img":
            self.images.append(a)
        if "id" in a:
            self.ids.append(a["id"])
        self.links += [a[name] for name in ("href", "src") if a.get(name)]
        self._title = tag == "title"

    def handle_endtag(self, tag):
        self._title = False

    def handle_data(self, data):
        if self._title:
            self.title += data


class WholeSite(unittest.TestCase):
    """What every page has, and what the hand-written pages may say."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name) / "site"
        cls.site = build_site.build(cls.out)
        cls.pages = {p.relative_to(cls.out).as_posix(): Page(p) for p in cls.out.rglob("*.html")}
        cls.written = {p.name for p in (REPO_ROOT / "site/pages").glob("*.html")}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_every_page_says_what_it_is(self):
        titles = {}
        for name, page in self.pages.items():
            with self.subTest(page=name):
                self.assertTrue(page.title.strip())
                if name == "404.html":
                    self.assertEqual(page.meta["robots"], "noindex")
                    self.assertEqual(page.canonical, "")
                    continue
                # The recorded explorer is one tool shown on many screens.
                address = shell.address("explorer/index.html" if name.startswith("explorer/") else name)
                self.assertEqual(page.canonical, address)
                self.assertEqual(page.meta["og:url"], address)
                for key in ("description", "og:title", "og:description", "og:image:alt"):
                    self.assertTrue(page.meta[key].strip(), key)
                self.assertLessEqual(len(page.meta["description"]), 200)
                self.assertEqual(page.meta["og:image"], shell.ORIGIN + "art/social.jpg")
                self.assertEqual(page.meta["twitter:card"], "summary_large_image")
                if not name.startswith("explorer/"):
                    self.assertNotIn(page.title, titles, f"same title as {titles.get(page.title)}")
                    titles[page.title] = name

    def test_wide_blocks_can_be_scrolled_by_keyboard(self):
        found = {"pre": 0, "table": 0}
        for name, page in self.pages.items():
            # Tables on hand-written pages fit; those pages carry their own markup.
            tags = "pre" if name in self.written | {"index.html"} else "pre|table"
            for tag, kind in re.findall(rf"(<({tags})\b[^>]*>)", page.text):
                found[kind] += 1
                self.assertIn('tabindex="0"', tag, name)
        self.assertGreater(found["pre"], 100)
        self.assertGreater(found["table"], 20)
        # Focus is only useful while the shared styles let these blocks scroll.
        css = (REPO_ROOT / "site/style.css").read_text(encoding="utf-8")
        for kind in found:
            rules = re.findall(rf"^{kind} \{{([^}}]*)\}}", css, re.M)
            self.assertEqual(len(rules), 1, kind)
            self.assertIn("overflow-x: auto;", rules[0], kind)

    def test_headings_images_and_ids(self):
        for name, page in self.pages.items():
            if name.startswith("explorer/"):
                continue
            with self.subTest(page=name):
                self.assertEqual(active_markup(page.text), [])
                self.assertEqual(len(page.ids), len(set(page.ids)))
                for image in page.images:
                    self.assertIn("alt", image)
                if name in self.written | {"index.html"}:
                    self.assertEqual((page.headings[0], page.headings.count(1)), (1, 1))
                    for before, after in zip(page.headings, page.headings[1:]):
                        self.assertLessEqual(after, before + 1, "a heading level is skipped")

    def test_home_page_has_the_shared_header_and_footer(self):
        home = (REPO_ROOT / "site/landing.html").read_text(encoding="utf-8")
        self.assertIn(shell.header(here="index.html"), home)
        self.assertIn(shell.footer(), home)

    def test_hand_written_pages_are_linked_from_home_and_every_header(self):
        wanted = self.written - {"404.html"}
        self.assertEqual(wanted, set(shell.SITE_NAV))
        for name, page in self.pages.items():
            if name.startswith("explorer/"):
                continue
            with self.subTest(page=name):
                up = "/" if name == "404.html" else "../" * name.count("/")
                self.assertLessEqual({up + w for w in wanted}, set(page.links))
                self.assertEqual(page.text.count("popovertarget="), 1)

    def test_lost_page_works_at_any_depth(self):
        for link in self.pages["404.html"].links:
            self.assertRegex(link, r"\A(?:/(?!/)|https://|#)")
        text = (REPO_ROOT / "site/wrangler.jsonc").read_text(encoding="utf-8")
        config = json.loads(re.sub(r"(?m)^\s*//.*$", "", text))
        self.assertEqual(config["assets"]["not_found_handling"], "404-page")

    def test_pictures_come_from_the_art_folder(self):
        art = {"art/" + p.name for p in (REPO_ROOT / "site/art").iterdir()}
        used = {src["src"].lstrip("/") for name in self.written for src in self.pages[name].images}
        self.assertTrue(used)
        self.assertLessEqual(used, art)

    def test_hand_written_pages_say_nothing_they_should_not(self):
        for name in self.written | {"index.html"}:
            with self.subTest(page=name):
                self.assertNotRegex(self.pages[name].text, r"(?i)pip3? install tendmem|npx tendmem|uvx tendmem\b|[a-z]:\\|/users/|/home/")
        quick = self.pages["quickstart.html"].text
        guide = (REPO_ROOT / "docs/INSTALL.md").read_text(encoding="utf-8")
        for tool in ("uv", "pipx"):
            command = quick.split(f'aria-label="Install with {tool}"><code>', 1)[1].split("</code>", 1)[0]
            self.assertIn(command, guide)
        self.assertIn(quick.split('aria-label="Demo command"><code>', 1)[1].split("</code>", 1)[0],
                      (REPO_ROOT / "README.md").read_text(encoding="utf-8"))

    def test_how_it_works_repeats_the_playground_answers(self):
        """tests/test_playground.py checks the home page's copies against the CLI."""
        home, how = self.pages["index.html"].text, self.pages["how-it-works.html"].text
        shown = re.findall(r'<code data-frame="([a-z-]+)">(.*?)</code>', how, re.S)
        self.assertEqual([name for name, _ in shown], ["approved-recall", "approved-fresh", "approved-pointer"])
        for name, text in shown:
            self.assertEqual(text, home.split(f'id="out-{name}"', 1)[1].split("<code>", 1)[1].split("</code>", 1)[0])

    def test_files_for_crawlers(self):
        listed = re.findall("<loc>(.*?)</loc>", (self.out / "sitemap.xml").read_text(encoding="utf-8"))
        self.assertEqual(len(listed), len(set(listed)))
        self.assertEqual(set(listed), {p.canonical for p in self.pages.values() if p.canonical})
        self.assertIn(f"Sitemap: {shell.ORIGIN}sitemap.xml\n", (self.out / "robots.txt").read_text(encoding="utf-8"))
        for name in ("favicon.ico", "favicon.svg", "apple-touch-icon.png"):
            self.assertTrue((self.out / name).is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
