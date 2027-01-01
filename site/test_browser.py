"""Checks on the built site that need a real browser.

Run with: python site/test_browser.py

It serves the built site on this computer only and opens every page in
Chrome or Chromium, in frames as wide as a phone. Without a browser the tests
are skipped, except in CI, where a missing browser is a failure. Set
TEND_SITE_BROWSER to name one.
"""

from __future__ import annotations

import functools
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_site  # noqa: E402

WIDTH = 360
WINDOWS = (r"Google\Chrome\Application\chrome.exe", r"Chromium\Application\chrome.exe")
MAC = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

# For every code block and table wider than its box: can the keyboard reach
# it, and do the styles the browser settled on let it scroll? Setting
# scrollLeft proves nothing, since a script can scroll a hidden overflow. No
# arrow key is pressed: that needs a browser driver, which the site has none of.
PROBE = """<!doctype html><meta charset="utf-8"><title>probe</title>
<pre id="result">unfinished</pre><script>
const pages = %s, found = [];
async function look(page) {
  const frame = document.createElement("iframe");
  frame.style = "width:%dpx;height:800px;border:0";
  const loaded = new Promise(done => { frame.onload = done; });
  frame.src = "/" + encodeURI(page);
  document.body.append(frame);
  await loaded;
  const doc = frame.contentDocument, view = frame.contentWindow;
  for (const box of doc.querySelectorAll("pre, table")) {
    if (!box.clientWidth || box.scrollWidth <= box.clientWidth + 1) continue;
    box.focus();
    found.push({page, kind: box.localName, text: box.textContent.trim().slice(0, 40),
      overflow: view.getComputedStyle(box).overflowX, tab: box.tabIndex, focused: doc.activeElement === box});
  }
  frame.remove();
  return doc.styleSheets.length;
}
(async () => {
  const sheets = [];
  for (const page of pages) sheets.push(await look(page));
  document.getElementById("result").textContent = JSON.stringify({sheets, found});
})().catch(error => { document.getElementById("result").textContent = "failed: " + error; });
</script>"""


def browser() -> str | None:
    named = os.environ.get("TEND_SITE_BROWSER")
    if named:
        return named
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        if shutil.which(name):
            return shutil.which(name)
    roots = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    for path in [Path(root) / tail for root in roots if root for tail in WINDOWS] + [Path(MAC)]:
        if path.is_file():
            return str(path)
    return None


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def probe(program: str, site: Path) -> dict:
    """What the browser reports for every page of the site."""
    pages = sorted(p.relative_to(site).as_posix() for p in site.rglob("*.html"))
    (site / "probe.html").write_text(PROBE % (json.dumps(pages), WIDTH), encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            run = subprocess.run(
                [program, "--headless", "--disable-gpu", "--no-first-run", "--user-data-dir=" + profile,
                 "--virtual-time-budget=120000", "--dump-dom",
                 "http://127.0.0.1:%d/probe.html" % server.server_port],
                capture_output=True, timeout=180)
    finally:
        server.shutdown()
        server.server_close()
        (site / "probe.html").unlink()
    text = run.stdout.decode("utf-8", "replace")
    result = re.search(r'<pre id="result">(.*?)</pre>', text, re.S)
    if not result or not result[1].startswith("{"):
        raise AssertionError("the browser gave no result: %s\n%s" % (
            result and result[1], run.stderr.decode("utf-8", "replace")[-2000:]))
    return dict(json.loads(html.unescape(result[1])), pages=pages)


def stuck(report: dict) -> list:
    """The wide blocks a keyboard cannot scroll."""
    return [box for box in report["found"]
            if box["overflow"] not in ("auto", "scroll") or box["tab"] != 0 or not box["focused"]]


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.program = browser()
        if not cls.program:
            if os.environ.get("CI"):
                raise AssertionError("CI needs Chrome or Chromium for these tests")
            raise unittest.SkipTest("no Chrome or Chromium found")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.out = Path(cls.tmp.name) / "site"
        build_site.build(cls.out)

    def test_wide_blocks_take_focus_and_are_set_to_scroll(self):
        report = probe(self.program, self.out)
        self.assertEqual(len(report["sheets"]), len(report["pages"]))
        self.assertTrue(all(report["sheets"]), "a page loaded no stylesheet")
        kinds = [box["kind"] for box in report["found"]]
        self.assertGreater(kinds.count("pre"), 20)
        self.assertGreater(kinds.count("table"), 5)
        self.assertEqual(stuck(report), [])

    def test_a_later_rule_that_stops_scrolling_is_noticed(self):
        """The stylesheet test in test_site.py reads only the plain `pre` and `table` rules."""
        broken = Path(self.tmp.name) / "broken"
        shutil.copytree(self.out, broken)
        sheets = list(broken.rglob("style*.css"))
        self.assertTrue(sheets)
        for sheet in sheets:
            with sheet.open("a", encoding="utf-8") as out:
                out.write("\nbody pre, body table { overflow-x: hidden; }\n")
        self.assertEqual({box["kind"] for box in stuck(probe(self.program, broken))}, {"pre", "table"})


if __name__ == "__main__":
    unittest.main()
