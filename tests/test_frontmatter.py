"""frontmatter.read gives the YAML loader's answer or none at all."""
import random

import pytest
import yaml

from tendmemory import frontmatter, recordfile

PIECES = ["a", "Z", "0", "7", "_", " ", "  ", ":", ": ", "#", " #", ",", ";", "'", "''", '"', "(", ")", "[", "]",
          "{", "}", "&", "*", "!", "|", ">", "%", "@", "`", "\\", "~", "?", "-", "- ", ".", "=", "$", "<<", "\t",
          "true", "No", "null", "1.5", "010", "1_0", "2026-12-23", "0x1f", "1:30", "http://x.y/z", "café", "\u2014",
          "\u00a0", "\u0085", "\u2028", "\ufeff", "\U0001f600", "\x07"]
VALUES = ["", "word", "two words", "'quoted: # it''s'", "'2026-12-23'", "7", "0", "-3", "true", "false", "null", "on",
          "2026-12-23", "1.5", "[]", "{}", "[a, b]", '"x"', "(aside) then: no", "a:b#c", "naïve", "|", "|-", "|+", ">",
          "word ", "&a b", "*a", "!!str 1", "12345678901234567890"]


def scalar(rng):
    kind = rng.random()
    if kind < 0.8:
        return rng.choice(VALUES[:9] if kind < 0.65 else VALUES)
    text = "".join(rng.choice(PIECES) for _ in range(rng.randint(1, 6)))
    return "'" + text + "'" if rng.random() < 0.4 else text


def document(rng, column=0, depth=0):
    """Lines shaped like a record, then damaged now and then."""
    lines = []
    for _ in range(rng.randint(1, 4)):
        pad = " " * column
        key = rng.choice(["a", "b", "claim", "key_2", "null", "on", "x-y", "7"] if rng.random() < 0.05
                         else ["a", "b", "claim", "sources"])
        shape = rng.random()
        if depth < 3 and shape < 0.2:
            lines += [pad + key + ":"] + document(rng, column + rng.choice([1, 2, 4]), depth + 1)
        elif depth < 3 and shape < 0.4:
            dash = column + rng.choice([0, 2])
            lines.append(pad + key + ":")
            for _ in range(rng.randint(1, 3)):
                if rng.random() < 0.5:
                    lines.append(" " * dash + "- " + scalar(rng))
                else:
                    item = document(rng, dash + 2, depth + 1)
                    lines += [" " * dash + "- " + item[0][dash + 2:]] + item[1:]
        elif shape < 0.55:
            inner = " " * (column + rng.choice([1, 2, 3]))
            lines.append(pad + key + ": " + rng.choice(["|", "|-"]))
            lines += [rng.choice(["", inner, inner + "  more", inner + "text: # x", inner + "- é\tz", inner + "tail  "])
                      for _ in range(rng.randint(1, 4))]
        else:
            lines.append((pad + key + ": " + scalar(rng)).rstrip(" ") if rng.random() < 0.9 else pad + key + ":x")
    if rng.random() < 0.06:
        at = rng.randrange(len(lines))
        lines[at] = rng.choice([" " + lines[at], lines[at][1:], "", "# note", "---", "- a", lines[at] + " ", "\t"])
    return lines


def loaded(text):
    try:
        return repr(yaml.safe_load(text))
    except Exception as exc:  # noqa: BLE001 - any refusal is an answer to compare with
        return type(exc)


@pytest.mark.parametrize("seed", range(3))
def test_generated_text_reads_the_same_or_is_left_to_yaml(seed):
    rng, read = random.Random(20261224 + seed), 0
    for _ in range(4000):
        text = "\n".join(document(rng))
        fast = frontmatter.read(text)
        if fast is not None:
            read += 1
            assert repr(fast) == loaded(text), text
    assert read > 400


@pytest.mark.parametrize("text", [
    "", "a", "- a", " a: 1", "a: b\n  c: d", "a: b\n  - c", "a:\n  - b\n  c: d", "a:\n    b: 1\n  c: 2", "a: 'b\n  c'",
    "a: |\n  b", "a: |\n\n  b\nc: 1", "a: |\nb: 1", "a: |2\n   b\nc: 1", "a: &x b", "a: b # c", "a: b\n---\nc: d",
    "yes: 1", "a: yes", "a: 2026-12-23", "a: 0.5", "a: 010", "a: b\n", "a: 'x\u2028y'", "a: x\u0085y", "a: \ufeffb",
    "a: b\n\nc: d", "a: 1" + "0" * 30, "k" * 200 + ": 1", "? a\n: b", "a: \"b\"",
])
def test_anything_unusual_is_left_to_yaml(text):
    assert frontmatter.read(text) is None


def test_the_layout_records_are_written_in_never_reaches_the_yaml_loader(monkeypatch):
    record = {"schema_version": 1, "claim": "Ask Dana (finance) first: it's $5, or see http://x.y/z#top.",
              "entities": ["Dana", "café"], "sensitive": False, "scope": {"level": "private", "name": None},
              "sources": [{"ref": "a.md", "quote": "| a | b |\n\n  indented\nlast", "select": {"kind": "lines", "from": 3}},
                          {"ref": "b.md", "observed_at": "2026-12-23T00:00:00Z", "rows": ["one", "2", 3]}],
              "access": {"readers": []}, "review": {"next_review": "2027-01-01"}}
    text = recordfile.render_record_file(record, "Body.")
    monkeypatch.setattr(recordfile.yaml, "safe_load", lambda _: pytest.fail("took the slow path"))
    assert recordfile.split_record_file(text) == (record, "\nBody.\n")


def test_each_read_builds_its_own_values():
    text = "a: []\nb: {}\nc:\n  - d: 1"
    first = frontmatter.read(text)
    first["a"].append(1)
    first["b"]["x"] = 1
    first["c"][0]["d"] = 2
    assert frontmatter.read(text) == {"a": [], "b": {}, "c": [{"d": 1}]}
