"""Record the memory explorer's demo screens as linked pages with no script.

Usage: python site/record_explorer.py    (needs playwright and Chrome)

Starts `tendmem ui --demo`, visits every memory, tab and filter, and writes
each screen to site/explorer/. Buttons that led to a recorded screen become
links. The rest stay as disabled buttons. Run it again after the explorer or
its demo data changes, and look at the pages before committing them.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

SITE = Path(__file__).resolve().parent
OUT = SITE / "explorer"
STYLE = SITE.parent / "src" / "tendmemory" / "web" / "style.css"
TABS = ["Evidence", "History", "Related", "Details"]
FILTERS = {
    "Verified": "verified", "Source changed": "changed", "Unverified": "unverified",
    "Pending review": "pending", "Hot set": "hot", "Due soon": "due",
}
NOTE = (
    '<p class="recorded"><span><strong>Recorded copy.</strong> Real explorer screens with made-up data.'
    ' Memories, tabs and filters work; dimmed controls do not.</span>'
    ' <a href="../index.html#try">Run it yourself</a></p>'
)
EXTRA_CSS = """
/* Added for the recorded copy. */
svg[viewBox="0 0 24 24"] {fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
a {color:inherit;text-decoration:none}
#filters a,.row,.connection,.copy {font-weight:550}
:where(button,a):disabled {cursor:default}
.recorded {display:flex;flex-wrap:wrap;justify-content:center;align-items:center;gap:4px 14px;padding:8px 4%;background:#fff0d9;color:#5f3208;font-size:14px}
.recorded a {all:revert;color:#5f3208;font-weight:600}
"""

# Runs in the page on a copy of the document, so the explorer is untouched.
CAPTURE = """([links, reading]) => {
  const page = document.documentElement.cloneNode(true);
  const find = s => page.querySelectorAll(s);
  for (const n of find("script,dialog,[hidden]:not(details)")) n.remove();
  page.querySelector("link[rel=icon]").setAttribute("href", "../favicon.svg");
  page.querySelector("link[rel=stylesheet]").setAttribute("href", "explorer.css");
  page.querySelector("title").textContent = "Memory explorer, recorded copy | tendmemory";
  page.querySelector("#checked").textContent = "Recorded copy";
  page.querySelector("#checked").removeAttribute("role");
  page.querySelector("#results").setAttribute("aria-label", "Results");  // arrow keys need the script
  page.querySelector("body").classList.toggle("reading", reading);
  for (const old of find("button")) {
    const name = old.querySelector(".title,.connection strong")?.textContent
      ?? [...old.childNodes].filter(n => n.nodeType === 3).map(n => n.data).join("").trim();
    const key = ["back", "prev", "next", "source-filter"].includes(old.id) ? "#" + old.id
      : old.classList.contains("related") ? "#source"
      : old.classList.contains("connection") ? "related " + old.querySelector("strong").textContent
      : name;
    const current = ["aria-pressed", "aria-selected"].some(a => old.getAttribute(a) === "true");
    const href = !old.disabled && (current && old.closest("#filters,#views") ? "index.html" : links[key]);
    const now = document.createElement(href ? "a" : "button");
    for (const {name, value} of old.attributes)
      if (!/^(type|role|tabindex|disabled|title|data-view|aria-(pressed|selected|controls|haspopup|keyshortcuts))$/.test(name))
        now.setAttribute(name, value);
    if (current) now.setAttribute("aria-current", "true");
    if (href) now.setAttribute("href", href);
    else { now.type = "button"; now.setAttribute("disabled", ""); }
    now.append(...old.childNodes);
    old.replaceWith(now);
  }
  for (const n of find("input,select")) n.setAttribute("disabled", "");
  for (const n of find("[role=tablist],[role=tabpanel],[tabindex]"))
    for (const a of ["role", "tabindex", "aria-labelledby"]) n.removeAttribute(a);
  // The icons share these; the stylesheet sets them once for every page.
  for (const n of find('svg[viewBox="0 0 24 24"]'))
    for (const a of ["fill", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin"]) n.removeAttribute(a);
  return page.outerHTML;
}"""


def style() -> str:
    css = STYLE.read_text(encoding="utf-8")
    css = re.sub(r"(?<![\w.#-])button(?![\w-])", ":is(button,a)", css)
    return css.replace("[aria-pressed=true]", "[aria-current=true]").replace("[aria-selected=true]", "[aria-current=true]") + EXTRA_CSS


def record(page) -> dict[str, str]:
    """Every screen by file name. A filter keeps its own pages, so it stays on
    while a visitor moves between memories and tabs."""
    names = page.locator(".row .title").all_inner_texts()
    slugs = {name: name.split()[0].lower() for name in names}
    if len(set(slugs.values())) != len(names):
        raise SystemExit("two memories would share a file name")
    screens = {}

    def save(name: str, view: str, selected: str, rows: list[str], reading: bool) -> None:
        def at(memory: str) -> str:
            return (view + "-" if view else "") + slugs[memory]

        # Like the explorer, a related memory opens in the full list.
        links = {n: at(n) + ".html" for n in rows} | {"related " + n: slugs[n] + ".html" for n in names}
        links |= {label: file + ".html" for label, file in FILTERS.items()}
        links |= {"All memories": "index.html", "Clear filters": "index.html", "#source": "source.html", "#source-filter": "index.html",
                  "#back": (view or "index") + ".html"}
        if selected:
            links |= {t: f"{at(selected)}{'' if t == 'Evidence' else '-' + t.lower()}.html#detail" for t in TABS}
            here = rows.index(selected)
            if here > 0:
                links["#prev"] = at(rows[here - 1]) + ".html"
            if here < len(rows) - 1:
                links["#next"] = at(rows[here + 1]) + ".html"
        html = "<!doctype html>\n" + page.evaluate(CAPTURE, [links, reading]) + "\n"
        html = re.sub(r"\n\s+", "\n", html)
        html, n = re.subn(r"(<body[^>]*>)", lambda m: m[1] + "\n" + NOTE, html, count=1)
        if n != 1 or re.search(r"unavailable|Loading|Checking|[A-Z]:\\|/Users/|/home/|/tmp/", html):
            raise SystemExit(f"{name}: unexpected text in the recorded page")
        screens[name] = html

    def walk(view: str) -> None:
        page.wait_for_timeout(150)
        rows = page.locator(".row .title").all_inner_texts()
        if rows:
            page.locator(".row").first.click()
        save((view or "index") + ".html", view, rows[0] if rows else "", rows, False)
        for i, name in enumerate(rows):
            page.locator(".row").nth(i).click()
            for tab in TABS:
                page.locator(f"#tab-{tab}").click()
                expect(page.locator("#tab-panel")).not_to_contain_text("Loading")
                page.wait_for_timeout(100)
                file = (view + "-" if view else "") + slugs[name] + ("" if tab == "Evidence" else "-" + tab.lower())
                save(file + ".html", view, name, rows, True)
            page.locator("#tab-Evidence").click()

    walk("")
    page.locator(".related").first.click()
    walk("source")
    page.locator("#source-filter").click()
    for label, file in FILTERS.items():
        button = page.locator("#filters button, #views button", has_text=label).first
        button.click()
        walk(file)
        button.click()
    return screens


def main() -> int:
    server = subprocess.Popen(
        [sys.executable, "-m", "tendmemory.cli", "ui", "--demo"], stdout=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        found = re.search(r"http://127\.0\.0\.1:\d+/", server.stdout.readline())
        if not found:
            raise SystemExit("the explorer did not start")
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", chromium_sandbox=True)
            page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
            page.goto(found[0])
            page.locator(".row").first.wait_for()
            screens = record(page)
            browser.close()
    finally:
        server.terminate()
        server.wait()
    OUT.mkdir(exist_ok=True)
    for old in OUT.glob("*.html"):
        old.unlink()
    for name, html in screens.items():
        (OUT / name).write_text(html, encoding="utf-8", newline="\n")
    (OUT / "explorer.css").write_text(style(), encoding="utf-8", newline="\n")
    print(f"recorded {len(screens)} screens into {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
