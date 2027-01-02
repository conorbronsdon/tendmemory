"""Selectors: every kind, the exactly-once rule, line endings, encodings, the
linear-time regex matcher, and the span conventions the eval fixtures pin."""
import glob
import json
import os
import re
import time
from pathlib import Path

import pytest
import yaml

from tendmemory import selectors as sel
from tendmemory.reader import SourceRoot, decode, is_local_ref
from tendmemory.recordfile import split_record_file
from tendmemory.spans import span_digest

from conftest import REGISTER

REPO = Path(__file__).resolve().parents[1]

DOC = """# Title

Intro.

## Status

Open since 2026-10-05.

### Detail

Waiting on the board.

## Other

```bash
# Status
echo not a heading
```

version = 2.4.1
"""


def test_table_row_span_is_the_raw_row_and_columns_narrow_the_value():
    s = sel.select(REGISTER, {"kind": "table_row", "key_column": "Vendor", "key": "Acme Hosting",
                              "columns": ["Status", "Date"]})
    assert s.ok
    assert s.span == "| Acme Hosting | Pending | 2026-10-05 |"
    assert s.value == "Status: Pending    Date: 2026-10-05"


def test_table_row_defaults_to_the_first_column_and_counts_matches():
    assert sel.select(REGISTER, {"kind": "table_row", "key": "Acme Hosting"}).ok
    twice = REGISTER.replace("| Nimbrel Analytics |", "| Acme Hosting |")
    assert sel.select(twice, {"kind": "table_row", "key": "Acme Hosting"}).status == sel.NO_MATCH
    assert sel.select(REGISTER, {"kind": "table_row", "key": "Quoddy"}).status == sel.NO_MATCH
    missing_col = {"kind": "table_row", "key": "Acme Hosting", "columns": ["Owner"]}
    assert sel.select(REGISTER, missing_col).status == sel.NO_MATCH


def test_table_row_trims_trailing_whitespace_and_keeps_escaped_pipes():
    text = "| K | V |\n|---|---|\n| a\\|b | x |   \n"
    s = sel.select(text, {"kind": "table_row", "key": "a|b"})
    assert s.ok and s.span == "| a\\|b | x |"


def test_heading_takes_the_section_to_the_next_same_or_higher_heading():
    s = sel.select(DOC, {"kind": "heading", "heading": "Status"})
    assert s.ok
    assert s.span == "Open since 2026-10-05.\n\n### Detail\n\nWaiting on the board."


def test_heading_trims_whitespace_only_lines_at_both_ends():
    text = "# A\n   \n\t\nbody line\n  \n\n# B\n"
    assert sel.select(text, {"kind": "heading", "heading": "A"}).span == "body line"


def test_json_path_escapes_non_ascii_in_encoded_values():
    s = sel.select('{"a": {"k": "café"}}', {"kind": "json_path", "path": "$.a"})
    assert s.span == '{"k":"caf\\u00e9"}'


def test_heading_ignores_fenced_code_and_counts_matches():
    # "# Status" inside the code fence is not a heading, so Status matches once.
    assert sel.select(DOC, {"kind": "heading", "heading": "Status"}).ok
    assert sel.select(DOC, {"kind": "heading", "heading": "Missing"}).status == sel.NO_MATCH
    dup = DOC + "\n## Status\n\nagain\n"
    assert sel.select(dup, {"kind": "heading", "heading": "Status"}).status == sel.NO_MATCH
    assert sel.select(dup, {"kind": "heading", "heading": "### Detail"}).ok


def test_regex_first_group_once():
    s = sel.select(DOC, {"kind": "regex", "pattern": r"^version = (\d+\.\d+\.\d+)$"})
    assert s.ok and s.span == "2.4.1"
    assert sel.select(DOC, {"kind": "regex", "pattern": r"(Status)"}).status == sel.NO_MATCH
    assert sel.select(DOC, {"kind": "regex", "pattern": r"(zzz)"}).status == sel.NO_MATCH


@pytest.mark.parametrize("pattern", [r"(a)\1", r"(?=a)(a)", r"(?i)(a)", r"(a)*+", "no group", r"(\p{L})"])
def test_regex_refuses_what_it_cannot_run_in_linear_time(pattern):
    assert sel.select("aaa", {"kind": "regex", "pattern": pattern}).status == sel.INVALID
    assert sel.validate({"kind": "regex", "pattern": pattern})


def test_regex_agrees_with_re_on_ordinary_patterns():
    cases = [(r"^(#+) C$", "x\n# C\n"), (r"(a|ab)(c|bcd)(d*)", "abcd"), (r"x(\d{2,3})y", "x1234y x12y"),
             (r"([^ ]+)$", "a b c"), (r"(?:ab|a)(b*)", "abbb"), (r"v=([0-9a-f]{3})", "v=1f3"),
             (r"(\w+)@(\w+)\.com", "mail bob@ex.com now")]
    for pattern, text in cases:
        ours = [(c[0], c[1], c[2], c[3]) for c in sel.Program(pattern).matches(text, 10)]
        theirs = [m.span() + m.span(1) for m in re.finditer(pattern, text, re.M)]
        assert ours == theirs, pattern


def test_regex_is_linear_on_a_catastrophic_pattern():
    # Backtracking engines take exponential time on (a+)+b against a run of a.
    start = time.perf_counter()
    s = sel.select("a" * 5000, {"kind": "regex", "pattern": r"((a+)+b)"})
    assert s.status == sel.NO_MATCH
    assert time.perf_counter() - start < 5


def test_json_path_on_json_and_yaml():
    doc = '{"state": "open", "labels": [{"name": "blocker"}], "n": 3, "meta": {"b": 1, "a": [true, null]}}'
    assert sel.select(doc, {"kind": "json_path", "path": "$.state"}).span == "open"
    assert sel.select(doc, {"kind": "json_path", "path": "$.labels[0].name"}).span == "blocker"
    assert sel.select(doc, {"kind": "json_path", "path": "$.n"}).span == "3"
    assert sel.select(doc, {"kind": "json_path", "path": "$.meta"}).span == '{"a":[true,null],"b":1}'
    assert sel.select(doc, {"kind": "json_path", "path": '$["state"]'}).span == "open"
    assert sel.select(doc, {"kind": "json_path", "path": "$.nope"}).status == sel.NO_MATCH
    y = "release:\n  state: closed\n  number: 412\n"
    assert sel.select(y, {"kind": "json_path", "path": "$.release.state"}, "x.yaml").span == "closed"
    assert sel.select("{not json", {"kind": "json_path", "path": "$.a"}).status == sel.NO_MATCH
    assert sel.select(doc, {"kind": "json_path", "path": "$..state"}).status == sel.INVALID


def test_json_path_through_a_duplicated_key_is_not_a_single_match():
    assert sel.select('{"a": 1, "a": 2}', {"kind": "json_path", "path": "$.a"}).status == sel.NO_MATCH
    assert sel.select('{"a": 1, "a": 2, "b": 3}', {"kind": "json_path", "path": "$.b"}).ok
    assert sel.select("a: 1\na: 2\n", {"kind": "json_path", "path": "$.a"}, "f.yml").status == sel.NO_MATCH


def test_lines_and_whole():
    text = "one\ntwo\nthree\n"
    assert sel.select(text, {"kind": "lines", "from": 2, "to": 3}).span == "two\nthree"
    assert sel.select(text, {"kind": "lines", "from": 3, "to": 4}).status == sel.NO_MATCH
    assert sel.select(text, {"kind": "lines", "from": 3, "to": 2}).status == sel.INVALID
    assert sel.select(text, {"kind": "whole"}).span == text


@pytest.mark.parametrize("selector", [
    {"kind": "table_row", "key_column": "Vendor", "key": "Acme Hosting"},
    {"kind": "heading", "heading": "Status"},
    {"kind": "regex", "pattern": r"^version = (\S+)$"},
    {"kind": "lines", "from": 5, "to": 7},
    {"kind": "whole"},
])
def test_windows_line_endings_select_the_same_span(selector):
    text = REGISTER + "\n" + DOC
    lf = sel.select(text, selector)
    crlf = sel.select(text.replace("\n", "\r\n"), selector)
    assert lf.ok and crlf.ok
    assert lf.span == crlf.span
    assert span_digest(lf.span) == span_digest(crlf.span)


def test_json_path_with_windows_line_endings():
    doc = '{\r\n  "state": "open"\r\n}\r\n'
    assert sel.select(doc, {"kind": "json_path", "path": "$.state"}).span == "open"


def test_non_utf8_files_are_failed_reads_with_a_clean_reason(tmp_path):
    root = tmp_path / "src"
    root.mkdir()
    (root / "latin1.md").write_bytes("Caf\xe9 | Open\n".encode("latin-1"))
    (root / "bom.md").write_bytes(b"\xef\xbb\xbf# T\n\nbody\n")
    (root / "utf16.md").write_bytes("# T\n".encode("utf-16"))
    sr = SourceRoot(root, [tmp_path / "store"])
    bad = sr.read("latin1.md")
    assert not bad.ok and "not UTF-8" in bad.reason
    assert not sr.read("utf16.md").ok
    good = sr.read("bom.md")
    assert good.ok and sel.select(good.text, {"kind": "heading", "heading": "T"}).span == "body"
    assert decode(b"ok").text == "ok"


def test_local_locators_only(tmp_path):
    for ref in ("ops/approvals.md", "a.json"):
        assert is_local_ref(ref)
    for ref in ("https://x/y", "github:o/r/issues/1", "session:s/turn-1", "/etc/passwd", "../x",
                "a/../b", "C:/x", "a\\b", "", " a"):
        assert not is_local_ref(ref), ref


def test_reads_refuse_symlinks_out_of_the_root_and_into_the_store(tmp_path):
    root, store, outside = tmp_path / "src", tmp_path / "src" / "mem", tmp_path / "secret.md"
    store.mkdir(parents=True)
    outside.write_text("secret", encoding="utf-8")
    (store / "r.md").write_text("memory", encoding="utf-8")
    sr = SourceRoot(root, [store])
    try:
        os.symlink(outside, root / "link.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    assert "outside the source root" in sr.read("link.md").reason
    assert "inside a memory store" in sr.read("mem/r.md").reason


def test_a_source_in_a_symlink_loop_is_a_failed_read(tmp_path):
    sr = SourceRoot(tmp_path)
    try:
        os.symlink("b.md", tmp_path / "a.md")
        os.symlink("a.md", tmp_path / "b.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")
    assert not sr.read("a.md").ok


def test_a_path_that_cannot_be_resolved_is_a_failed_read(tmp_path, monkeypatch):
    sr = SourceRoot(tmp_path)

    def loop(self, strict=False):  # what Python before 3.13 does for a symlink loop
        raise RuntimeError("Symlink loop from %r" % str(self))

    monkeypatch.setattr(type(tmp_path), "resolve", loop)
    assert sr.read("a.md").reason == "the locator cannot be resolved to a file"


# ---------------------------------------------------- eval fixture spans


def _fixture_sources():
    manifest_path = REPO / "eval" / "manifest.yaml"
    if not manifest_path.is_file():
        return []
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    out = []
    for entry in (manifest.get("fixtures") or []) + (manifest.get("attacks") or []):
        base = REPO / entry["dir"]
        locators = entry.get("locators") or {}
        after = {c["locator"]: c["after"] for c in (entry.get("mutation") or {}).get("changes", [])}
        for path in sorted(glob.glob(str(base / "**" / "*.md"), recursive=True)):
            text = Path(path).read_text(encoding="utf-8")
            if not text.startswith("---"):
                continue
            try:
                record, _ = split_record_file(text)
            except ValueError:
                continue
            for src in record.get("sources") or []:
                if isinstance(src, dict) and "select" in src and "sha256" in src and src.get("ref") in locators:
                    files = [base / locators[src["ref"]]]
                    if src["ref"] in after:
                        files.append(base / after[src["ref"]])
                    out.append((os.path.relpath(path, REPO), src, files))
    return out


FIXTURE_SOURCES = _fixture_sources()


@pytest.mark.skipif(not FIXTURE_SOURCES, reason="eval fixtures are not in this checkout yet")
@pytest.mark.parametrize("where,source,files", FIXTURE_SOURCES,
                         ids=[f"{w}:{s['ref']}" for w, s, _ in FIXTURE_SOURCES] or None)
def test_every_eval_fixture_span_digest_verifies(where, source, files):
    """Each fixture's stored span digest is reproduced by these selectors
    from the fixture's source file, before or after its mutation."""
    digests = []
    for f in files:
        s = sel.select(f.read_text(encoding="utf-8"), source["select"], source["ref"])
        assert s.status != sel.INVALID, (where, s.reason)
        if s.ok:
            digests.append(s.sha256)
            if source.get("quote") is not None and s.sha256 == source["sha256"]:
                assert source["quote"] == s.span
    assert source["sha256"] in digests, where


@pytest.mark.parametrize("reserved,ordinary", [
    ("[unfinished", " [unfinished"), ("{", " {"), ("NaN", "nan"), ("-Infinity", "+Infinity"),
    ("1e+3", "1e"), ("-0", "+0"), ("1.00", "01"), ("3", "٣"), ("false \t", "false\n"),
])
def test_json_string_digest_reserves_only_normalized_spec_spellings(reserved, ordinary):
    selector = {"kind": "json_path", "path": "$.value"}
    for text in (reserved, ordinary):
        found = sel.select(json.dumps({"value": text}), selector)
        assert found.ok and found.span == text
        assert (found.sha256 != span_digest(text)) == (text == reserved)


@pytest.mark.parametrize("selector", [{"kind": "make_target", "name": "secret-name"}, {}, None])
def test_an_unknown_kind_lists_the_kinds_and_echoes_nothing(selector):
    for message in (sel.validate(selector), sel.select("text", selector).reason):
        assert all(kind in message for kind in sel.KINDS)
        assert "make_target" not in message and "secret-name" not in message
