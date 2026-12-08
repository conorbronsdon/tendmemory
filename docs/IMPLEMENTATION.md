# Implementation notes

Status: slice A, the kernel's foundation. It covers the record model, the
store contract's first operations on the file backend, authority stamping,
span digests, configuration, capture, `get`, `lint` and `doctor`, plus
`export` and `restore` from the `import-restore` module. The design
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
| `src/tendmemory/export.py` | The export bundle, and `bundle_from_files` for record files outside any store |
| `src/tendmemory/restore.py` | Restore into an empty store: bundle checks, the authority guard, the all or nothing write |
| `eval/tools/fixture_bundle.py` | Turns an eval fixture's store into a restore bundle, by manifest name or path |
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
tendmem export [--out FILE]
tendmem restore BUNDLE --confirm-as-person
```

The library calls are `Store.export(out=None)`, which returns the bundle's
bytes, and `Store.restore(bundle)`, which takes bytes, a path or a parsed
bundle and returns a `RestoreResult` (restored ids, rewritten fields, which
records were checked, and what a default read does with each one now). To
load an eval fixture through the kernel:

```
from fixture_bundle import fixture_bundle        # eval/tools on sys.path
store, _ = Store.init(path, scope_level="project", scope_name="infra")
store.restore(fixture_bundle("vendor-approval/value"))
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
    created with exclusive create. Ids that are Windows device names (`con`,
    `prn`, `aux`, `nul`, `com1` to `com9`, `lpt1` to `lpt9`) are refused, a
    generated id that would be one gets a suffix, and `get` refuses them. The
    id pattern already rules out dots, spaces and upper case. A filesystem
    error while creating a file is reported as a refusal, not a traceback.
13. **Credential shapes.** A fixed list of well-known shapes, checked on
    every string field and the body. There is no entropy rule, because
    records carry 64-hex digests. The error names the field and the kind of
    shape, never the match. Capture scans every caller-supplied string
    before any other check, so no later message can repeat a credential, and
    a rejected locator is named only by its source number and a short
    digest. No part of it is printed, since a path segment can carry a token
    as easily as a query can.
14. **Loosening is classified on the result, fail closed.** A change is
    compared as before and after configurations. It applies at once only if
    nothing in the difference lowers protection, by the module kinds in
    MODULES section 3. Any difference the classifier cannot rank counts as
    loosening. Pending requests are stored in `config.yaml` under `pending`
    and are never read as configuration. Every write and config change takes
    the store lock and then re-reads and re-verifies `config.yaml` against
    its receipt, so a change is always computed against the configuration as
    it is now, never against a copy loaded before the lock.
15. **Who is a person.** `config confirm` needs `--confirm-as-person`, an
    interactive terminal on stdin and stdout, and the request id typed back.
    This is a tripwire, not authentication, as SECURITY.md frames it: anyone
    with the user's terminal or files can satisfy it or edit the store.
16. **Hand edits.** Every config change writes a receipt with the digest of
    the resulting `config.yaml` and the configuration itself. If the file no
    longer matches the last receipt, every command warns, `doctor` and `lint`
    fail, writes are refused, and reads run on the receipted configuration
    until a person runs `config confirm --accept-hand-edit --confirm-as-person`.
    A store with no config receipt at all is treated as unapproved: it runs on
    the safest value of every field (the strict preset, every risk module
    off, `import.mode` propose, captures through the inbox, the shorter of
    each review interval), refuses writes, and `doctor` and `lint` report it,
    until a person accepts the file the same way.
17. **Modules on but not provided.** Only the authority module's behaviour
    exists in this slice. `lint` and `doctor` list every other module that is
    on as "on but not provided by this version", so that "on" is never read
    as "enforced". `--sensitive` is not offered, as MODULES says it is
    refused when the sidecar is not available. `import-restore` is still
    listed as not provided: export and restore exist, importers do not.
18. **`get` is a default read.** It runs the eligibility check: active,
    inside the validity window, no `date_reached` or `next_review` arrived,
    neither date meaning ineligible, core schema valid with authority
    recomputed, parents eligible, and no sensitive content. An id in
    `history/` follows `superseded_by` to the first eligible record. Reader
    checks wait for caller identity, and on files access is the store
    boundary (decision 19). A record that passes the core but falls short of
    the profile in force is served with a `below profile` label (a
    `[labels: below profile]` line before the file in text output, a
    `labels` list in `--json`) and queued in
    `.derived/queue/below-profile.json`, which is untracked, so a read never
    changes a tracked file (DESIGN test 31).
19. **Source classes at read time.** Reads and `lint` classify every stored
    source with the same function capture uses (`authority.read_class`),
    and parents recursively the same way, instead of reading stored stamps.
    A URL locator is untrusted whether or not it is stamped, a stored stamp
    can only lower a class, a top class needs the authority module, its
    quote, and a verbatim or confirmed claim, and anything malformed is
    untrusted. The record must then pass the core schema with those classes
    written in, so an unstamped web source on an `asserted` record makes it
    ineligible. Nothing is taken from a stamp as verification. This version
    has no source registry or transcript reader, so it cannot repeat the
    registry read or the principal's turn, and every stored
    `system_of_record` or `principal_statement` source reads as
    `agent_report` at most (fail closed). A record whose stored `authority`
    is still a top class is therefore higher than its recomputed class and
    is withheld by `get` and reported by `lint`; a record that stores
    `agent_report` or lower is served. Capture in this slice never writes a
    top class (nothing passes a `Verification` to it), so only hand-written
    or imported records are affected. Serving top classes again waits for
    a slice with a verifier that reads can rerun. The `authority` that
    `get` returns is the weaker of the recomputed class and the stored one,
    so a record stored as `untrusted` is never reported higher.
20. **Malformed files fail closed.** `lint` reports a record that fails the
    core schema, or any frontmatter of the wrong type or shape, and continues
    with the next file. `get` refuses it with a reason. A date that matches the schema's pattern but names no real
    day, such as 2026-02-31, is rejected at capture and by `lint`, and makes
    a record ineligible.
21. **Shared digest.** `conformance/check.py` imports `span_digest` from
    `src/tendmemory/spans.py` by path, so the reference runner still needs
    only `jsonschema` and `pyyaml` and no install, and there is one
    implementation.
22. **Commits and receipts.** Messages carry the command, record ids,
    counts and file digests. A generated id is a slug of the subject, as the
    examples' ids are, so a commit message can carry subject words through
    the id. The claim, quotes and body never appear. The store sets
    `core.autocrlf false` so the config digest is stable on Windows.
23. **Git always targets the store.** Every git call runs as
    `git -C <store>` with the variables that redirect git to another
    repository, index or object store (`GIT_DIR`, `GIT_WORK_TREE`,
    `GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY`,
    `GIT_ALTERNATE_OBJECT_DIRECTORIES`, `GIT_COMMON_DIR` and others) or inject
    per-call configuration removed from its environment (`GIT_CONFIG`,
    `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT` with its `GIT_CONFIG_KEY_*`
    and `GIT_CONFIG_VALUE_*`, `GIT_CONFIG_SYSTEM`). It also sets
    `GIT_CONFIG_NOSYSTEM=1` and points `GIT_CONFIG_GLOBAL` at the null
    device, so no system or global setting (hooks, a moved work tree,
    filters) reaches a store command. Once the store exists, each command
    also passes `--git-dir <store>/.git --work-tree <store>`,
    `core.hooksPath` set to `<store>/.git/HEAD/no-hooks` (absolute, and
    `HEAD` is a file, so no hook file can exist there on any OS), and `core.fsmonitor=false`, so the store's own
    `.git/config` cannot move the work tree or run a hook either, and a
    `.git` that is not a directory is refused. The one value taken from the
    person's own git configuration is the commit identity, resolved with
    git's precedence: `GIT_AUTHOR_NAME`, then `author.name`, then
    `user.name` (email: `GIT_AUTHOR_EMAIL`, `author.email`, `user.email`,
    `EMAIL`), and the committer the same way with `committer.*`. It is
    passed to the commit as `GIT_AUTHOR_*` and `GIT_COMMITTER_*`. Git's
    machine-made fallback identity is not used: with no identity the write
    is refused. `init` resolves the identity before it creates anything,
    then builds the whole store, first commit included, in a fresh
    directory with an unpredictable name beside the target. Before touching
    the target it checks that staging is still the directory it created
    (device and inode, not a link, same real path); a vanished or changed
    staging directory is an error. An absent target receives staging by one
    rename. An existing empty target (often the current directory, which
    Windows will not remove) receives each top-level entry by rename; a name
    that already exists stops the move, and entries already moved go back.
    On failure it deletes only the staging directory, after the same check;
    anything it cannot remove is reported with its location. Because newer
    git runs hooks declared in configuration (`hook.<name>.*`) whatever the
    hooks path says, every write first reads the store's local config with
    includes and refuses while any such setting exists; `doctor` reports
    them. Init never deletes anything in the target, so it can be run
    again on the same path. No absolute path is stored in the repository,
    so the rename leaves git pointing at the store. The store's own `.git/config` and
    `.gitattributes` are still trusted: a filter defined there runs when
    records are added (SECURITY.md, "What it is not").

## Export and restore

These are the export and restore half of the `import-restore` module
(MODULES section 11). Importers are not here yet.

24. **A bundle is one JSON file, not a directory.** DESIGN section 10 (DESIGN.md:1318) and
    MODULES section 11 (MODULES.md:570, 583) write `export <dir>` and `restore <dir>`. One file is
    easier to hand to a harness and to check whole. It holds every record
    file in `records/`, `review/` and `history/` as its exact text, an
    evidence entry per record, the exporting store's `config.yaml` and
    receipts as text, a manifest (profile, scope, modules, `HEAD`, record
    count, the digest of every file), and a digest over all of it. Keys are
    sorted and nothing depends on the clock, the host or an absolute path,
    so the same store state gives the same bytes. Inbox drafts and proposals
    are not records and are not exported.
25. **Evidence.** For each record that is not a sensitive stub, its
    sources' locators, quotes, selectors and digests, and its `confirmation`
    with the digest of the claim it is bound to. This version has no apply
    receipts, so that digest is computed at export from the stored claim
    (the span digest of the claim). It proves the bundle is consistent, not
    that a person confirmed this wording; nothing in this version can.
26. **Sensitive records.** Exported as their stubs alone, with no evidence
    entry. The sidecar module is not in this version, so there is no
    `--with-sensitive` and no sidecar content can be exported. Restore writes
    a stub with `last_verified: {basis: unchecked}` and keeps its
    `confirmation` unverified; a read withholds it as before.
27. **Restore checks the whole bundle first.** The shape, the payload
    digest, the record count and every file's digest are checked before any
    record is read, so a truncated or edited bundle is refused. The digest is
    not a signature (SPEC section 5): anyone who can edit the bundle can
    recompute it. Then every record is checked in memory, as a read checks
    a file: the file rules, the core schema, the id equal to the file name,
    real dates, and the directory matching the status. Restore adds: the
    path must be `records|review|history/<id>.md` with a usable id (a bad
    path is named by a digest, never echoed), no credential shapes, the
    evidence entry equal to what the record carries, a confirmation bound to
    the claim, one active record per subject and scope, and every
    `derived_from` parent in the bundle.
28. **The authority guard.** A bundle's stamps are the most a record can
    claim. For each source the guard takes the stored stamp and lowers it by
    everything the kernel can check from the bundle alone, with the capture
    function (`authority.stamp_source`): a URL locator is untrusted, a top
    class needs the destination's authority module, its quote, and a claim
    verbatim in the quote or confirmed. The record's stored authority must
    not be higher than the weakest of those classes and of its parents
    (each capped by its own stored value), and the record must pass the core
    schema with those classes written in. Otherwise the restore is refused.
    A record that passes is written with its stored fields unchanged, and the
    read path recomputes its class exactly as for a hand-written file
    (choice 19). So a restored `system_of_record` or `principal_statement`
    record is withheld by `get` in this version, and a restore can never
    make a record read higher than the same file on disk would.
29. **Refuse, not hold.** MODULES section 11 and DESIGN test 20 hold a
    record that fails its checks, or that would widen its audience, in
    `review/`. In this version `get` serves active records from `review/`,
    so a hold there would not hold anything. Restore refuses the whole
    bundle instead and writes nothing.
30. **Audience.** On the file backend a store's audience is its boundary,
    and this version has no reader set or `access` enforcement. The manifest
    carries the exporting store's scope, and restore refuses a bundle whose
    scope differs from the destination's, since nothing can show that a
    different store is no wider. Records keep their own `scope` fields.
31. **What restore writes.** Only `review.last_verified` changes (DESIGN
    section 4, the restore row). A record whose every source carries a
    quote whose span digest restore recomputes gets `{at: <restore time>,
    basis: export}`. A record with a source it cannot recompute (no quote,
    or a selector digest over a span the bundle does not carry) gets no
    `last_verified`; a `basis: live` from the export is dropped, never
    carried over. A sensitive stub gets `{basis: unchecked}`. `next_review`,
    `confirmation`, pointers, selectors, `hot`, `valid_to` and `scope` are
    kept as exported. The "checked at export" recall label waits for the
    recall slice.
32. **An empty store, all or nothing.** The target is an initialized store
    with no record files, an empty `inbox/` and `proposals/`, only config
    receipts, and no uncommitted changes in those directories. Its own
    receipted configuration stays in force: a bundle's config and receipts
    are never installed (a copied config receipt would become the store's
    configuration), and the restore receipt keeps their digests. The
    `import-restore` module must be on. Under the store lock, files are
    staged in a fresh directory inside `.git`, moved into place, a `restore`
    receipt is written, and everything is committed as one commit. Any
    failure inside the process, including one after the commit lands,
    resets `HEAD`, unstages and deletes what restore put in place, and
    removes the staging directory, so the store is as it was. A process
    killed partway can leave moved files and the store lock behind; the
    store is then not empty, and a second restore refuses until it is
    cleaned up.
33. **Who confirms.** Restore is tier 3 (DESIGN section 5, DESIGN.md:776). `tendmem
    restore` asks for a person with `--confirm-as-person`, an interactive
    terminal and the typed word `restore`, like `config confirm`.
    `Store.restore` does not, so the eval harness can load fixtures; it
    writes only into an empty store and enforces every check above.
34. **Fixtures.** `eval/tools/fixture_bundle.py` builds a bundle from a
    manifest entry's `store` list (which can include control records
    outside `store/`), a store directory, or record files, touching no store.
    Its scope defaults to `project/infra`, the scope the fixture stores are
    loaded into. Two fixture records carry `private/owner` scopes
    (`changelog-past-tense`, `corvane-staging-trial-exception`); they keep
    them, and the audience check is per store, not per record (choice 30).
    Inbox drafts and `rejections.jsonl` do not travel this way.

## Not in this slice

Pointers and selectors beyond quote digests, recall and read states,
curators, review and apply, the sensitive sidecar and erase, importers (export
and restore are here), the MCP server and the UI. Also deferred: restatement taint (MODULES section 4
puts it in the core, and it needs a transcript reader), the per-session
capture cap, the imperative-language tripwire, relative-date checks,
near-duplicate subject warnings, `rejections.jsonl` and `remotes.jsonl`, and
a subject check across inbox proposals (two proposals with one subject can
both land in `inbox/`; apply will have to catch it).
