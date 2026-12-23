"""The regex selector agrees with Python's re on its whole supported subset.

Review round 1, finding 5: the Pike VM returned group 1 "a" for ^(a?)*b$ on
"ab", where re returns "". A repeated part that can match the empty string
is now refused, and a differential test compares every match (count, span
and every group) against re over a generated corpus."""
import random
import re
import sys

import pytest

from tendmemory import selectors as sel


@pytest.mark.parametrize("pattern", [r"^(a?)*b$", r"(a*)+", r"(?:a|)*(b)", r"((a?){2,3})", r"(x|^)*(y)", r"(()*)"])
def test_b1_05_repeating_what_can_match_empty_is_refused(pattern):
    problem = sel.check_pattern(pattern)
    assert problem and "empty" in problem
    assert sel.select("ab", {"kind": "regex", "pattern": pattern}).status == sel.INVALID


def test_b1_05_the_reported_case_is_refused_not_misread():
    s = sel.select("ab", {"kind": "regex", "pattern": r"^(a?)*b$"})
    assert s.status == sel.INVALID


def test_b1_05_match_counting_follows_re_after_an_empty_match():
    # re.finditer allows a non-empty match where an empty one just ended.
    prog = sel.Program(r"(a*|b)")
    ours = [c[:2] for c in prog.matches("b", 10)]
    assert ours == [m.span() for m in re.finditer(r"(a*|b)", "b", re.M)]


# ------------------------------------------------------ generated corpus

ATOMS = ["a", "b", "1", ".", r"\d", r"\w", r"\s", r"\D", r"\W", "[ab]", "[a-c1]", r"\.", " "]
ALPHABET = "ab1 .\n"


def _gen(rng, depth=0):
    roll = rng.random()
    if depth > 2 or roll < 0.35:
        node = rng.choice(ATOMS)
    elif roll < 0.55:
        node = "".join(_gen(rng, depth + 1) for _ in range(rng.randint(2, 3)))
    elif roll < 0.7:
        node = "|".join(_gen(rng, depth + 1) for _ in range(2))
        node = "(?:%s)" % node
    elif roll < 0.85:
        node = "(%s)" % _gen(rng, depth + 1)
    else:
        node = rng.choice(["^", "$"]) if depth else "^"
        return node
    if rng.random() < 0.4:
        node += rng.choice(["*", "+", "?", "{1,2}", "{2}", "*?", "+?", "??", "{0,2}?"])
    return node


def _corpus(n=1500, seed=20261207):
    rng = random.Random(seed)
    out = []
    while len(out) < n:
        pattern = "(" + _gen(rng) + ")" + (_gen(rng) if rng.random() < 0.5 else "")
        if sel.check_pattern(pattern) is not None:
            continue  # refused patterns are tested above; the rest must agree
        texts = ["".join(rng.choice(ALPHABET) for _ in range(rng.randint(0, 8))) for _ in range(4)]
        out.append((pattern, texts))
    return out


def _theirs(pattern, text, ngroups):
    rows = []
    for m in re.finditer(pattern, text, re.M):
        row = []
        for g in range(ngroups + 1):
            a, b = m.span(g)
            row += [None, None] if a < 0 else [a, b]
        rows.append(tuple(row))
    return rows


RE_FIXED = sys.version_info >= (3, 11)


def _backward(a, b) -> bool:
    """A group span that ends before it starts. Python 3.10's re returns
    these for some nested groups in lazy repeats, e.g. (((\\W+))*?\\W)^ on
    ". \\n.\\n" gives group 2 as (5, 4); 3.11 and later do not."""
    return a is not None and a > b


def _compare(ours, theirs, where):
    """Match count, the whole-match span and every group. Only on Python
    3.10, and only for a group re itself reports backward, is that one
    group left out; everything else in the match is still compared."""
    assert len(ours) == len(theirs), where
    skipped = 0
    for o, t in zip(ours, theirs):
        assert o[:2] == t[:2], where
        for g in range(2, len(t), 2):
            if not RE_FIXED and _backward(t[g], t[g + 1]):
                skipped += 1
                continue
            assert o[g:g + 2] == t[g:g + 2], (where, g // 2)
    return skipped


def test_b1_05_differential_against_python_re():
    checked = skipped = 0
    for pattern, texts in _corpus():
        prog = sel.Program(pattern)
        for text in texts:
            theirs = _theirs(pattern, text, prog.ngroups)
            ours = [tuple(c) for c in prog.matches(text, 50)]
            skipped += _compare(ours, theirs, (pattern, text))
            checked += 1
    assert checked == 6000
    if RE_FIXED:
        assert skipped == 0
    else:
        assert skipped <= 100


def test_b1_05_the_skip_is_per_group_and_only_on_python_3_10(monkeypatch):
    ours = [(0, 5, 0, 5, 9, 9)]
    theirs = [(0, 5, 0, 5, 5, 4)]   # group 2 backward, as 3.10's re reports
    monkeypatch.setattr(sys.modules[__name__], "RE_FIXED", False)
    assert _compare(ours, theirs, "x") == 1
    # Everything else is still compared: a different group 1 fails.
    with pytest.raises(AssertionError):
        _compare([(0, 5, 0, 4, 9, 9)], theirs, "x")
    with pytest.raises(AssertionError):
        _compare([(0, 5, 0, 5, 9, 9), (6, 6, 6, 6, 6, 6)], theirs, "x")
    monkeypatch.setattr(sys.modules[__name__], "RE_FIXED", True)
    with pytest.raises(AssertionError):
        _compare(ours, theirs, "x")


STARTS = ["", "^", "a", "ab", "^ab", "^a b", "(?:ab|b1)", r"\.", r"^\d", "[ab1]", "a?", "^(?:a|b)", "a{2}", "b+?", " a", "$"]


def test_skipping_to_a_possible_start_agrees_with_re():
    """Search jumps to where a match could begin. Longer, repetitive texts
    make it jump past false starts, over lines and to the end of the text."""
    rng = random.Random(20261223)
    pieces = ["ab", "a b", "aa", "b1", "\n", "\n\n", "\nab", ".", "1", " ", "xyz" * 5]
    checked = 0
    for start in STARTS:
        for rest in ("(b)", "(1*)", r"(\w+)$", "(.*)", "()", r"(\D)b", "(a|$)", "(b?)"):
            prog = sel.Program(start + rest)
            for _ in range(12):
                text = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 14)))
                ours = [tuple(c) for c in prog.matches(text, 100)]
                _compare(ours, _theirs(start + rest, text, prog.ngroups), (start + rest, text))
                checked += 1
    assert checked == len(STARTS) * 8 * 12


def test_text_that_cannot_start_a_match_is_skipped(monkeypatch):
    """The matcher only follows a thread from places a match could begin."""
    text = "lorem ipsum\n" * 2000 + "port = 8080\n"
    for pattern in (r"port = (\d+)", r"^port = (\d+)$", r"(\d+)", r"^(p\w+) ="):
        prog, calls = sel.Program(pattern), []
        add = prog._add
        monkeypatch.setattr(prog, "_add", lambda *a: calls.append(1) or add(*a))
        assert len(prog.matches(text)) == 1
        assert len(calls) < 7000, pattern
