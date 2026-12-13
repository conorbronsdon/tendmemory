# Record format specification

Spec version: 1 (draft). Status: design phase. The format may change before
the first release, and every change after that bumps the version.

This is the part of the design another tool can implement without taking the
rest. A store written to this spec can be read by any conforming tool, and a
record keeps its source class, its confirmation, and its expiry conditions
when it moves.

## 1. What is normative

| Artifact | Role |
|---|---|
| [record-schema.json](record-schema.json) | The record's frontmatter. JSON Schema 2020-12. The root is the core, and `#/$defs/profile_standard` and `#/$defs/profile_strict` are the stricter profiles. |
| [sidecar-schema.json](sidecar-schema.json) | The text of a sensitive record, before encryption |
| The store layout in [DESIGN.md section 3](DESIGN.md#3-architecture) | Where records, history, proposals, and receipts live |
| This file | The rules a schema cannot express |

A record is a UTF-8 markdown file. Its YAML frontmatter is the record. Its
body is prose for people and is never parsed. The filename stem equals `id`.
Dates are quoted ISO 8601 strings.

## 2. Rules beyond the schema

A conforming writer must:

1. Recompute `authority` as the weakest class among a record's sources and
   its `derived_from` parents on every write, and reject a stored value that
   is higher.
2. Compute a source's `sha256` over the span its selector picks out, after
   normalizing line endings to LF and trimming trailing whitespace on each
   line. Use the typed digest below for a structured selection.
3. Treat a selector that matches zero times, or more than once, as
   unreadable.
4. Keep exactly one active record per `subject` per scope.
5. Write `review.next_review` on every record, and move it forward only on
   its own re-read of the source that finds the selected span unchanged, or
   on a person's decision. This holds for pointers too: a selector that
   still matches is not enough.
6. Write a sensitive record as a stub with an empty markdown body, with
   every text-bearing field in the sidecar entry, and mark every record
   derived from one as sensitive. Outside the sidecar, refer to a sensitive
   record only by its id and by digests keyed with its own key.
7. When importing from anywhere other than this format's own export, drop
   `confirmation` and cap every source at `agent_report`. An imported rule
   becomes a record only with the confirming principal's own statement as
   its source, added before that principal approves. Never activate an
   imported record whose subject an active record in the same scope
   already holds.
8. Mark a restored record `basis: export` only if it was checked against
   evidence the export carried. A sensitive stub restored without evidence
   or key is `basis: unchecked` and carries no verification time.

A conforming reader must:

1. Apply the eligibility check in
   [DESIGN.md section 5](DESIGN.md#5-lifecycle-capture-recall-curate) on
   every default read, and never return the content of a record that fails
   it.
2. Render a record's class from its fields, never from its text. Report a
   read state that describes the current read, with the date of the last
   successful check as a separate value. Reject a sensitive stub whose body
   is not empty.
3. Never fall back to a remembered value when a pointer cannot be read.
4. Never accept a record, or anything derived from records, as evidence for
   changing another record.

### Structured selections and type changes

For `json_path`, select one JSON or YAML value. The display span stays
the decoded string, or compact sorted JSON for any other value. A quote is
always display text. A selected container with a duplicate mapping key
has no unique span. YAML merge keys must be scalar. The
[selection conventions](../eval/manifest.yaml) define parsing.

Hash the normalized display span as UTF-8. For the following selections,
prepend these bytes **before** hashing. Here FF and 00 each denote one
byte in hexadecimal. The middle column is literal ASCII.

| Selected value | Bytes after FF and before 00 | Example |
| --- | --- | --- |
| Any non-string | `tend-json-1:v` | Boolean true |
| A string in the reserved set | `tend-json-1:s` | The string "true" |

The reserved set includes any normalized string beginning with `[` or
`{`, any exact spelling of `true`, `false`, `null`, `NaN`, `Infinity` or
`-Infinity`, and every JSON number matching the full ASCII grammar
`-?(0|[1-9][0-9]*)([.][0-9]+)?([eE][+-]?[0-9]+)?`. No other span gets
a prefix. FF cannot start a UTF-8 span. This preserves ordinary text
digests while distinguishing every non-string from its text rendering.

The earlier draft hashed ambiguous values as plain text. That digest cannot
establish the previous type. A matching old text digest is **unverifiable**
and cannot authorize renewal or establish a change by itself. Do not rewrite
it from the live file. Review the source and replace the record with fresh
evidence. [Upgrade guidance](STRUCTURED_SOURCES.md) covers existing stores.

## 3. Conformance

Two levels, so a tool can claim the first without a kernel.

**Record conformance.** A tool reads and writes files that validate against
the schema for a stated profile and follows the writer and reader rules
above. The tests are the example records in [`examples/`](../examples/) plus
a table of accept and reject cases: a six-field record validates in the
minimal profile and is rejected in the others, a rule without a confirmation
is rejected in every profile, a record with an untrusted source cannot be
asserted or hot, a sensitive stub carries no free text, a derived record cannot
claim more authority than its sources. They are in
[`conformance/record-cases.json`](../conformance/record-cases.json): each
case says whether it must be accepted or rejected. Most cases are a record
and a profile and need only a JSON Schema validator. A few are whole record
files (`"schema": "file"`) and test rules the schema cannot see: where the
frontmatter starts and ends, the empty stub body, and the span digest of a
quote. Those also need a YAML
frontmatter parser and SHA-256.
[`conformance/check.py`](../conformance/check.py) is a reference runner for
all of them and for the examples
([how to run it](../conformance/README.md)). Another implementation can run
the same cases without it.

**Store conformance.** A backend passes the suite in
[DESIGN.md section 9](DESIGN.md#9-storage-contract). Tests tagged with a
module are required only when that module is claimed.

A tool states its claim as a spec version, a level, a profile, and a module
list, for example: "spec 1, record conformance, standard profile".

## 4. Versioning

- The spec version is `major.minor`. `schema_version` in a record is the
  major number. It is present from the standard profile up and assumed to be
  1 when absent.
- A minor version adds optional fields and nothing else. The schema rejects
  unknown fields, so a reader on an older minor rejects a record that uses a
  newer field. It reports "written to a newer minor version" and never drops
  the field silently. A store records the minor version it is written to in
  `config.yaml`.
- Module fields such as `depends_on`, `access`, and `sidecar` are part of
  version 1.0. A reader that does not implement a module still accepts and
  preserves its fields.
- Changing the meaning of a field, a rule in section 2, or a required field
  bumps the major version. A tool reads older versions and writes the current one,
  and upgrading a store is a reviewed, receipted operation.

## 5. What the spec leaves out: signing

Records are not signed, and export bundles are not signed.

A signature proves who wrote a record and that it has not changed since. It
does not prove the record is true, or still true. The design keeps those two
questions apart everywhere else, and a signed record would invite reading
one as the other. Signing also needs an identity model. On the file backend
the only identity is a commit author, which is forgeable, and attributable
identity arrives with the database backend, where the server resolves the
writer. Signed exports are worth revisiting then, as proof of origin and
integrity and nothing more.

What portability relies on instead: an importer caps what it reads at `agent_report`, and
a restore checks an export against the evidence the export itself carries
([MODULES.md section 11](MODULES.md#11-import-restore)).
