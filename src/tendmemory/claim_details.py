"""Details a claim states that the text it cites does not contain.

A span digest shows that the cited text has not changed. It does not show
that the text ever said what the claim says. This compares the parts that can
be compared without judgment: numbers, dates, versions and names from code.
Ordinary words are left alone, since a claim is usually a paraphrase.

The result is a note for a person. Nothing is refused, scored or stored."""
from __future__ import annotations

import re
import unicodedata
from datetime import date

from .textsafe import _INVISIBLE

LEAD = "the claim states details the cited text does not contain: "
SHOWN = 5          # details named in one note
SHOWN_CHARS = 60   # of each

_MONTHS = {name: n for n, names in enumerate((
    "january jan", "february feb", "march mar", "april apr", "may", "june jun", "july jul", "august aug",
    "september sept sep", "october oct", "november nov", "december dec"), 1) for name in names.split()}
_MONTH = "(?P<month>" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_DAY = r"(?P<day>\d{1,2})(?:st|nd|rd|th)?"
_YEAR = r"(?:,?\s+(?P<year>\d{4}))?"
_DATES = [re.compile(p, re.I) for p in (
    r"(?<![\w.-])(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})(?!\d)",
    r"\b" + _MONTH + r"\s+" + _DAY + r"\b" + _YEAR + r"\b",
    r"\b" + _DAY + r"\s+(?:of\s+)?" + _MONTH + _YEAR + r"\b")]
_CODE = re.compile(r"`([^`]+)`")
# Written so that no run of characters can be split two ways: long input must
# not make the search slow.
_NAMES = re.compile(
    r"https?://[^\s`<>\"']+"
    r"|(?<![\w-])--[A-Za-z][\w-]*"                                 # --flag
    r"|(?<![\w./-])[\w./-]{0,200}\w{2}\.[a-z]{2,5}(?![\w/])"       # file.py, docs/file.md, example.com
    r"|\b_*[A-Za-z0-9]+(?:_+[A-Za-z0-9]+)+_*\b"                    # snake_case, UPPER_CASE
    r"|\b[a-z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b")                 # camelCase
_NUMBER = re.compile(r"(?<![\w.])[vV]?(\d+(?:,\d{3})+(?!\d)|\d+)((?:\.\d+)*)")
# In cited text. The 3 in s3 is part of a name; the 3.11 in python3.11 is not.
_CITED_NUMBER = re.compile(r"(?<![\d.])(?:(?<![^\W\d])|(?<=\bv)|(?=\d+\.\d))"
                           r"(\d+(?:,\d{3})+(?!\d)|\d+)((?:\.\d+)*)")
_VERSION = re.compile(r"(?:\b(?:version|release)\s+v?|\bv)\Z", re.I)
_BARE_NO = re.compile(r"no:", re.I)
_WORDS = {word: str(n) for n, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())} | {"twice": "2"}


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKC", _INVISIBLE.sub("", text))
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def _number(match) -> str:
    """Digits without thousands separators or leading zeros, and the rest of
    a decimal or version as written: 2.10 is not 2.1. But 60.0 is 60."""
    rest = match.group(2)
    return (match.group(1).replace(",", "").lstrip("0") or "0") + ("" if re.fullmatch(r"\.0+", rest) else rest)


def _dates(text: str):
    """(text without its dates, [(as written, year or None, month, day)])"""
    found = []

    def take(match):
        month = match.group("month")
        month = int(month) if month.isdigit() else _MONTHS.get(month.lower())
        if month is None:   # matched without regard to case only: a dotless i in "april"
            return match.group()
        year, day = match.group("year"), int(match.group("day"))
        try:
            date(int(year or 2000), month, day)
        except ValueError:
            return match.group()
        found.append((match.group(), int(year) if year else None, month, day))
        return " "

    for pattern in _DATES:
        text = pattern.sub(take, text)
    return text, found


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def missing(claim: str, cited: list, valid_from: str | None = None) -> list:
    """The details in claim that no cited text contains, as written.

    cited is [(text, ref, select)]. A file's name and its selector count as
    cited text: the claim may name the file or the setting it came from. So
    does valid_from, the date the record already states for itself."""
    texts = []
    for text, ref, select in cited:
        texts += [_plain(text), _plain(ref), *(_plain(s) for s in _strings(select))]
    if isinstance(valid_from, str):
        texts.append(valid_from)
    whole = "\n".join(texts).casefold()
    undated, dates = _dates(whole)
    dates = [d[1:] for d in dates]
    # A date's month and day are not evidence for another number. Its year is.
    numbers = {_number(m) for m in _CITED_NUMBER.finditer(undated)} | {str(y) for y, _, _ in dates if y}
    numbers |= {_WORDS[w] for w in re.findall(r"\bone of\b|[a-z]+", whole) if w in _WORDS}

    out = []
    rest = _plain(claim)

    def name(match):
        said = match.group(1) if match.re is _CODE else match.group().rstrip(".,;:)")
        said = said.strip()
        # Whole names only: `read` is not in read_config, nor a.yaml in a.yaml.bak.
        if said and not re.search(r"(?<![\w-])" + re.escape(said.casefold()) + r"(?![\w-]|\.\w)", whole):
            out.append(said)
        return " "

    rest = _CODE.sub(name, rest)
    rest = _NAMES.sub(name, rest)
    rest, said_dates = _dates(rest)
    for said, year, month, day in said_dates:
        if not any((m, d) == (month, day) and (year is None or y == year or (y is None and str(year) in numbers))
                   for y, m, d in dates):
            out.append(said)
    for match in _NUMBER.finditer(rest):
        number = _number(match)
        before = rest[max(0, match.start(1) - 20):match.start(1)]
        name = re.search(r"([a-z]+)-\Z", before, re.I)
        if name and re.search(r"(?<!\w)" + name.group(1).casefold() + re.escape(number) + r"(?!\w)", whole):
            continue   # UTF-8 for utf8
        # Version 3 is also 3.11, but three retries are not.
        version = _VERSION.search(before)
        if not any(n == number or version and n.startswith(number + ".") for n in numbers):
            out.append(match.group())
    return list(dict.fromkeys(out))


def note(claim, cited: list, valid_from: str | None = None) -> str | None:
    """The note for a person, or None. None too when a source has no text
    here to compare with: silence then says nothing about the claim."""
    if not isinstance(claim, str) or not cited or any(not isinstance(text, str) for text, _, _ in cited):
        return None
    found = missing(claim, cited, valid_from)
    if not found:
        return None
    shown = [d if len(d) <= SHOWN_CHARS else d[:SHOWN_CHARS] + "..." for d in found[:SHOWN]]
    more = "" if len(found) <= SHOWN else " and %d more" % (len(found) - SHOWN)
    return LEAD + ", ".join(shown) + more + ". Check them against the source"


def rule_note(claim, type_) -> str | None:
    """A rule that opens with a bare "No:" (#175). One project's test saw
    that opening broken more often than the same rule without it; Tend has
    not reproduced it, so this only suggests a rewording."""
    if type_ != "procedural" or not isinstance(claim, str) or not _BARE_NO.match(_plain(claim)):
        return None
    return 'the rule opens with a bare "No:". Agents may follow it better as a full sentence, such as "Do not ..."'


def withheld(warning: str) -> str:
    """The note for a sensitive record: no part of the claim."""
    return LEAD + "(withheld: sensitive record)" if warning.startswith(LEAD) else warning
