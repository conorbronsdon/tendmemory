"""The regex selector agrees with Python's re on its whole supported subset.

Review round 1, finding 5: the Pike VM returned group 1 "a" for ^(a?)*b$ on
"ab", where re returns "". A repeated part that can match the empty string
is now refused, and a differential test compares every match (count, span
and every group) against re over a generated corpus."""
import random
import re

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


def _impossible(rows) -> bool:
    """A group span that ends before it starts. Python 3.10's re returns
    these for some nested groups in lazy repeats, e.g. (((\\W+))*?\\W)^ on
    ". \\n.\\n" gives group 2 as (5, 4); 3.11 and later do not. Such a
    result is re's own error, so it is not a reference to compare with."""
    return any(a is not None and a > b for row in rows for a, b in zip(row[::2], row[1::2]))


def test_b1_05_differential_against_python_re():
    checked = skipped = 0
    for pattern, texts in _corpus():
        prog = sel.Program(pattern)
        for text in texts:
            theirs = _theirs(pattern, text, prog.ngroups)
            if _impossible(theirs):
                skipped += 1
                continue
            ours = [tuple(c) for c in prog.matches(text, 50)]
            assert ours == theirs, (pattern, text)
            checked += 1
    assert checked >= 5900 and skipped <= 100
