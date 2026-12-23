"""The home page shows real answers: compare each one with the CLI's own."""
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "site"))
import playground  # noqa: E402


class Frames(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found, self.name, self.code = {}, None, False

    def handle_starttag(self, tag, attrs):
        ident = dict(attrs).get("id") or ""
        if ident.startswith("out-"):
            self.name = ident[4:]
        self.code = tag == "code" and self.name is not None

    def handle_endtag(self, tag):
        if tag == "code":
            self.code, self.name = False, None

    def handle_data(self, data):
        if self.code:
            self.found[self.name] = self.found.get(self.name, "") + data


def test_playground_shows_what_the_cli_answers():
    page = Frames()
    page.feed((ROOT / "site" / "landing.html").read_text(encoding="utf-8"))
    want = {name: "$ tendmem %s\n\n%s" % (" ".join(playground.ASKS[name.split("-")[1]][1]), text)
            for name, text in playground.frames().items()}
    assert len(want) == 12
    assert page.found == want
    css = (ROOT / "site" / "landing.css").read_text(encoding="utf-8")
    for name in want:
        state, ask = name.split("-")
        assert ".play:has(#edit-%s:checked):has(#ask-%s:checked) #out-%s" % (state, ask, name) in css
