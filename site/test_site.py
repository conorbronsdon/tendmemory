"""Tests for the documentation site build.

Run with: python site/test_site.py

These live here, not under tests/, because they need the `markdown` package
from site/requirements.txt, which the package's own test matrix does not
install.
"""

from __future__ import annotations

import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_site  # noqa: E402

REPO_ROOT = build_site.REPO_ROOT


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
        expected = {"index.html", "SECURITY.html"} | {
            f"docs/{p.stem}.html" for p in (REPO_ROOT / "docs").glob("*.md")
        }
        built = {p.relative_to(self.out).as_posix() for p in self.out.rglob("*.html")}
        self.assertEqual(built, expected)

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
