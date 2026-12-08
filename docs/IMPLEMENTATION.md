# Implementation notes

Status: slice A, the kernel's foundation. It covers the record model, the
store contract's first operations on the file backend, authority stamping,
span digests, configuration, capture, `get`, `lint` and `doctor`. The design
documents are the spec. This file lists where the code lives, how to test it,
and the choices the code had to make that the docs do not settle.

## Layout

| Path | What it does |
|---|---|
| `src/tendmemory/spans.py` | The span digest (SPEC section 2, rule 2). The only implementation: `conformance/check.py` imports it. Standard library only. |
| `src/tendmemory/schema.py` | Validators per profile, with the authority module's blocks dropped or added when it is toggled away from its preset |
| `src/tendmemory/schemas/` | Copies of `docs/record-schema.json` and `docs/sidecar-schema.json`. `tests/test_schema_sync.py` fails if they differ from `docs/`. |
| `src/tendmemory/recordfile.py` | Parse and write record files, and the file rules: whole-line `---` delimiters, the empty stub body, quote digests |
| `src/tendmemory/authority.py` | Source stamping and the record's weakest-source authority |
| `src/tendmemory/credentials.py` | Credential shapes rejected at capture |
| `src/tendmemory/config.py` | Profiles, the module catalogue with dependencies, and loosening classification |
| `src/tendmemory/person.py` | The person check for confirming a change that lowers protection |
| `src/tendmemory/eligibility.py` | The one eligibility check for default reads |
| `src/tendmemory/store.py` | The file backend: `init`, `capture`, `get`, `lint`, `doctor`, config changes, receipts and commits |
| `src/tendmemory/cli.py` | The `tendmem` command |

## Running the tests

```
python -m venv .venv
.venv/bin/pip install -e .[test]      # .venv\Scripts\pip on Windows
.venv/bin/python conformance/check.py
.venv/bin/pytest -q
```

The tests run every case in `conformance/record-cases.json` and every example
through the package's own validator and file checks, then the unit tests.
They create stores in temporary directories and isolate git from your own
configuration.

## Commands

```
tendmem init [PATH] [--profile minimal|standard|strict] [--import-mode propose|active_labeled]
             [--scope private|project] [--scope-name NAME] [--principal NAME] [--writers one|several]
tendmem capture --claim TEXT --subject SUBJECT --source REF [--quote TEXT] [--external-source REF] ...
tendmem get ID [--json]
tendmem lint
tendmem doctor
tendmem config get [KEY] | set KEY VALUE | profile NAME | confirm [REQUEST] --confirm-as-person
```

`tendmem capture --help` lists the optional fields that stricter profiles ask
a capture to supply.

## Choices the docs do not settle

1. **The kernel writes the full default shape in every profile.** Capture
   writes `schema_version`, `type`, `stance`, `scope`, `valid_from`,
   `recorded_at`, `authority`, each source's `authority` and `observed_at`,
   and `review` with `volatility`, `consequence` and `next_review`, plus
   `created_by`. The minimal example writes fewer. Writing the defaults is one
   code path, and it keeps the untrusted invariant visible in the file.
2. **Review cadence.** `next_review` is the capture date plus a number of
   days from `review_days` in `config.yaml`, by volatility and consequence:
   static 365/180/90, slow 90/60/30, fast 30/14/7 (low/medium/high). These are
   starting values. Shortening them adds protection and applies at once.
   Lengthening one is a loosening change and needs a person.
3. **Store scope.** `init --scope private|project` and `--scope-name` set the
   store's scope, written on every record. The default name is `owner` for a
   private store and the directory name for a project store. `shared` is not
   offered, because the `shared-scope` module is not in this slice.
4. **`created_by`.** The runtime comes from `--runtime`, then
   `TENDMEM_RUNTIME`, then `cli`. The principal comes from `config.yaml`
   (`init --principal`, default `owner`), never from capture input.
5. **Source channel.** `--source` is the agent's own work (`agent_report`).
   `--external-source`, or any locator with a URL scheme, is `untrusted`.
   Input can only lower a class. Nothing in this slice verifies a source
   registry entry or a principal's transcript turn, so capture stamps no
   source above `agent_report`. The `Verification` type in `authority.py` is
   the seam for that.
6. **Untrusted captures.** When any source is untrusted and the caller gives
   no stance, the kernel writes `stance: reported`. An explicit
   `--stance asserted` is rejected by the schema, not silently changed.
7. **Rules.** A `procedural` record needs `confirmation`, which only a
   reviewed apply writes. Capture therefore cannot create one in this slice.
8. **Every write recomputes authority.** `Store.stamp_authority` re-stamps
   every source and takes the weakest source and weakest `derived_from`
   parent. A parent's class is itself recomputed from its own sources and
   parents, never read from its stored field, and the same helper serves
   `lint` and `get`. A missing parent or a cycle fails closed. A stored record authority above the
   recomputed one is rejected, in every profile, including minimal, where the
   schema has no upper-bound block.
9. **Quote digests are the kernel's.** Capture computes `sha256` for every
   quote. It accepts no caller digest and no selector, since selectors are a
   later slice. For the same reason capture writes `value` records only: a
   pointer needs a selector the kernel can run. Until then a fast-changing,
   high-consequence fact cannot be captured at all, because it must be a
   pointer.
10. **Several writers.** `init --writers several` (config key `writers`)
    sends captures to `inbox/<UTC timestamp>-<random>-<runtime>.json`, as
    MODULES section 9 names them, with no colons so the names work on
    Windows. Going from `several` back to `one` is a loosening change.
11. **Subject uniqueness.** Capture scans `records/` and `review/`, which both
    hold active records, with an absent scope meaning the store's scope. On a
    hit it writes nothing and returns the existing record's id (CLI exit 1).
12. **Ids.** A capture may give an id. Otherwise the kernel derives one from
    the subject and adds a random suffix on collision. Ids already used in
    `records/`, `review/`, `history/` or `inbox/` are refused, and files are
    created with exclusive create.
13. **Credential shapes.** A fixed list of well-known shapes, checked on
    every string field and the body. There is no entropy rule, because
    records carry 64-hex digests. The error names the field and the kind of
    shape, never the match.
14. **Loosening is classified on the result, fail closed.** A change is
    compared as before and after configurations. It applies at once only if
    nothing in the difference lowers protection, by the module kinds in
    MODULES section 3. Any difference the classifier cannot rank counts as
    loosening. Pending requests are stored in `config.yaml` under `pending`
    and are never read as configuration.
15. **Who is a person.** `config confirm` needs `--confirm-as-person`, an
    interactive terminal on stdin and stdout, and the request id typed back.
    This is a tripwire, not authentication, as SECURITY.md frames it: anyone
    with the user's terminal or files can satisfy it or edit the store.
16. **Hand edits.** Every config change writes a receipt with the digest of
    the resulting `config.yaml` and the configuration itself. If the file no
    longer matches the last receipt, every command warns, `doctor` and `lint`
    fail, writes are refused, and reads run on the receipted configuration
    until a person runs `config confirm --accept-hand-edit --confirm-as-person`.
17. **Modules on but not provided.** Only the authority module's behaviour
    exists in this slice. `lint` and `doctor` list every other module that is
    on as "on but not provided by this version", so that "on" is never read
    as "enforced". `--sensitive` is not offered, as MODULES says it is
    refused when the sidecar is not available.
18. **`get` is a default read.** It runs the eligibility check: active,
    inside the validity window, no `date_reached` or `next_review` arrived,
    neither date meaning ineligible, core schema valid with authority
    recomputed, parents eligible, and no sensitive content. An id in
    `history/` follows `superseded_by` to the first eligible record. Reader
    checks wait for caller identity, and on files access is the store
    boundary (decision 19).
19. **Malformed files fail closed.** `lint` reports a record that fails the
    core schema and skips the kernel checks that assume its shape. `get`
    withholds it. A date that matches the schema's pattern but names no real
    day, such as 2026-02-31, is rejected at capture and by `lint`, and makes
    a record ineligible.
20. **Shared digest.** `conformance/check.py` imports `span_digest` from
    `src/tendmemory/spans.py` by path, so the reference runner still needs
    only `jsonschema` and `pyyaml` and no install, and there is one
    implementation.
21. **Commits and receipts.** Messages carry the command, record ids,
    counts and file digests. A generated id is a slug of the subject, as the
    examples' ids are, so a commit message can carry subject words through
    the id. The claim, quotes and body never appear. The store sets `core.autocrlf false` so the
    config digest is stable on Windows.

## Not in this slice

Pointers and selectors beyond quote digests, recall and read states,
curators, review and apply, the sensitive sidecar and erase, importers, the
MCP server and the UI. Also deferred: restatement taint (MODULES section 4
puts it in the core, and it needs a transcript reader), the per-session
capture cap, the imperative-language tripwire, relative-date checks,
near-duplicate subject warnings, `rejections.jsonl` and `remotes.jsonl`, and
a subject check across inbox proposals (two proposals with one subject can
both land in `inbox/`; apply will have to catch it).
