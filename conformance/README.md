# Conformance

Tests for the record format in [`docs/SPEC.md`](../docs/SPEC.md). They cover
record conformance only. Store conformance needs a kernel, and that suite is
in [DESIGN.md section 9](../docs/DESIGN.md#9-storage-contract).

| File | What it is |
|---|---|
| [`record-cases.json`](record-cases.json) | Accept and reject cases. Each one says what it must be checked against and what the result must be. |
| [`check.py`](check.py) | A reference runner for the cases and for the records in [`examples/`](../examples/) |

## Run it

It needs Python 3.9 or later, `jsonschema` 4.18 or later, and `pyyaml`.

```
pip install jsonschema pyyaml
python conformance/check.py
```

It prints one line per failure and a summary line, and exits non-zero if
anything failed. A clean run looks like this, with the counts for the current
files:

```
cases: 318 run, 0 failed | examples: 11 checked, 0 failed | quote digests recomputed: 3
```

## What a case is

| `schema` | The case holds | Checked against | Needs |
|---|---|---|---|
| `record` | A record's frontmatter as JSON, and a `profile` | [`docs/record-schema.json`](../docs/record-schema.json): the root for `minimal`, `#/$defs/profile_standard`, or `#/$defs/profile_strict` | A JSON Schema 2020-12 validator |
| `sidecar` | A sidecar entry | [`docs/sidecar-schema.json`](../docs/sidecar-schema.json) | The same |
| `file` | A whole record file as text | The file rules below, which the schema cannot see | A YAML frontmatter parser and SHA-256 |

The file rules, from SPEC sections 1 and 2:

0. The file starts with a `---` line, and the frontmatter ends at the next
   line that is exactly `---`. Text before the opening line is an error.
1. A sensitive stub has an empty markdown body.
2. On a source with a quote and no selector, `sha256` is the SHA-256 of the
   quote after normalizing line endings to LF and trimming trailing
   whitespace on each line.

This suite is format coverage. An implementation that accepts every case
marked `accept` and rejects every case marked `reject` parses and validates
the format correctly, and it does not have to use `check.py` to show that.
Reader behaviour, such as which records a default read may return, is not
exercised here either. Passing does
not make a writer conform. The writer rules in SPEC section 2, such as
supplying a review deadline on every record, need behavioural tests that do
not exist yet. A six-field record with no deadline is a valid file here, and
a conforming writer still must not leave it that way.

## What this does not test

- Writer behaviour, as said above.
- Rules that need a store: eligibility at read time, authority recomputed
  from parents, one active record per subject. Those are in the storage
  suite.
- Span digests on sources that have a selector. The selected text lives in a
  file outside this repository, so those digests in the examples are
  illustrative.
- The keyed digest on a sensitive stub, which cannot be recomputed without
  the record's key.
