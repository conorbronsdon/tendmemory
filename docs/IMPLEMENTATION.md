# Implementation notes

**Review recovery (#55).** The [current review guide](REVIEW.md) supersedes
the historic scope cuts in choices 78 and 85 and the slice C entries
labelled N+1 and N+2 below. New flags
can preserve the normalized change. Rechecks and failed applies affect
the queue only through counted receipts and checked run documents.
Conflict reports and acceptance rates additionally require the digest of
a committed decision in a counted review receipt. The history retains
each attempt. These checks cannot authenticate a file-store writer.

Status: slices A, B and C of the kernel, and stage 2 (the `authority` and
`source-registry` modules on local sources). Slice A is the foundation: the record
model, the store contract's first operations on the file backend, authority
stamping, span digests, configuration, capture, `get`, `lint` and `doctor`.
Slice B adds pointers and deterministic selectors over local files, the
read-time source check and its four read states, review-date renewal,
`recall`, `why`, `history`, `check` and `impact`. `export` and `restore`
come from the `import-restore` module. Stage 2 adds the source
registry, read-time verification of `system_of_record`, `principal_statement`
through the person gate (`attest`), restatement taint, structured resolved
text, and gate check 4. Stage 4 adds the `sensitive-sidecar` module:
sensitive capture, `erase`, break-glass `scrub` and the `remotes.jsonl`
ledger. Slice C adds the curator loop: the `lint` and `rot` curators and
the `contradiction` curator, the gate, proposals, review, a separate
apply, budgets, `retract`, and the `open flag` label at
recall. The design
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
| `src/tendmemory/person.py` | The person check for confirming a change that lowers protection, and asking with the store lock released |
| `src/tendmemory/storelock.py` | The store's write lock, and when a write may follow one that was killed |
| `src/tendmemory/eligibility.py` | The one eligibility check for default reads; `Store.eligible()` wraps it with the file rules for every read path |
| `src/tendmemory/quickcheck.py` | A compiled check that a record passes the schema; anything it does not accept goes to the full validator |
| `src/tendmemory/selectors.py` | The six selector kinds, the exactly-once rule, and the linear-time regex matcher |
| `src/tendmemory/reader.py` | Reading local sources from the working tree or a commit, as strict UTF-8, inside the source root |
| `src/tendmemory/checks.py` | Read states, the read budget, and `.derived/checks.json` |
| `src/tendmemory/recall.py` | `recall`: lexical lookup, ranking, frames, pointer resolution |
| `src/tendmemory/history.py` | `why` and `history` (history-class output) |
| `src/tendmemory/checking.py` | `check` and `impact` |
| `src/tendmemory/proposals.py` | Runs under `proposals/`, decision records, `rejections.jsonl`, open flags and their recall labels |
| `src/tendmemory/gate.py` | The gate every proposal passes, at curate and again in full at apply |
| `src/tendmemory/similar.py` | The list of existing memories that cite the same text or word a claim alike, shown when a person reviews a capture |
| `src/tendmemory/file_hook.py` | `tendmem-file-hook`, an optional Claude Code hook that shows the memories citing a file when an agent opens it |
| `src/tendmemory/claim_details.py` | The note naming numbers, dates, versions and code names a claim states and its cited text lacks |
| `src/tendmemory/curate.py` | Curator passes: selection, budgets, the kernel's own `lint` and `rot` findings, pass receipts, `retract` |
| `src/tendmemory/pattern.py` | The optional `pattern` curator: its plan selection, the shape of an `add`, and the record apply builds from it |
| `src/tendmemory/curators/` | The prompt the kernel issues for each curator; its digest goes in every pass receipt |
| `src/tendmemory/review.py` | `review` (show and decide) and `apply` |
| `src/tendmemory/registry.py` | The source registry: parsing `sources.yaml`, subject prefixes, selector templates, structured fields (stage 2) |
| `src/tendmemory/verify.py` | What a read or write can verify now: a registered source re-read, a person's attestation, a receipt-bound confirmation (stage 2) |
| `src/tendmemory/restatement.py` | Restatement taint from the transcript an adapter hands over (stage 2) |
| `src/tendmemory/evidence.py` | Gate check 4: the kernel's stamp on each evidence item, and whether one qualifies (stage 2) |
| `src/tendmemory/remote/` | Remote readers (stage 3, stage 8): the locator grammars and wiring in `__init__.py`, the GitHub reader, its transports and recorded results in `github.py`, and the GitLab reader in `gitlab.py` |
| `src/tendmemory/ci.py`, `ci_cli.py` | The `ci` module (stage 3): `ci report`, the pre-push hook and `install-hook` |
| `ci/github-action/action.yml` | The reusable composite GitHub Action around `ci report` (docs/CI.md) |
| `src/tendmemory/drift.py`, `drift_cli.py` | The `context-drift` integration (stage 3): source candidates, change events, budgets, lint |
| `src/tendmemory/store.py` | The file backend: `init`, `capture`, `get`, `lint`, `doctor`, config changes, `attest`, the registry, receipts and commits; `restore` writes through it |
| `src/tendmemory/export.py` | The export bundle, and `bundle_from_files` for record files outside any store |
| `src/tendmemory/restore.py` | Restore into an empty store: bundle checks, the authority guard, the all or nothing write |
| `src/tendmemory/evalsupport.py` | `restore_fixture`: loads a committed eval fixture into a new store through restore |
| `eval/tools/claim_details.py` | Counts how often that note appears on the example and eval records |
| `eval/tools/fixture_bundle.py` | Writes an eval fixture's store as a bundle file, by manifest name or path |
| `src/tendmemory/hotset.py` | The hot set: `.derived/INDEX.md`, regenerated on every load, its budget, `recall --hot` |
| `src/tendmemory/session.py` | Capture's per-session off switch |
| `src/tendmemory/sample.py` | `sample`: a weighted random draw of eligible records for a person |
| `src/tendmemory/demo.py`, `src/tendmemory/demo_data/` | `init --demo`, from packaged copies of the vendor-approval fixture |
| `src/tendmemory/runtime_transcripts.py` | Claude Code and Codex session transcripts turned into the kernel's turns |
| `src/tendmemory/adapters.py`, `adapters/` | The Claude Code session hook entry point; the Claude Code and Codex adapter files |
| `src/tendmemory/sidecar.py` | The sensitive-sidecar module's keys (OS keyring or key directory), the encrypted entry, the keyed claim digest, and the stub split |
| `src/tendmemory/sidecar_capture.py` | Where the store meets the sidecar: sensitive capture, reading a stub's text back, the module's `lint` and `doctor` checks |
| `src/tendmemory/erase.py` | `erase`: destroy entries and keys through lineage, erased stubs, cleaning what names an erased record, the receipt |
| `src/tendmemory/scrub.py` | Break-glass `scrub`: the path list, the history rewrite, the receipt. Never pushes. |
| `src/tendmemory/remotes.py` | The append-only `remotes.jsonl` ledger and `tendmem remote` |
| `src/tendmemory/migrate.py` | `migrate`: the registry of spec versions and steps, the guard over each proposed change, the migration batch, and its apply (ROADMAP stage 8) |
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
tendmem init ... [--source-root PATH]
tendmem capture --claim TEXT --subject SUBJECT --source REF [--quote TEXT] [--select JSON] [--external-source REF] ...
                [--quote-file PATH|-] [--body TEXT | --body-file PATH|-]
                [--mode pointer --pointer REF --pointer-select JSON [--read-before answer|act] [--if-unreadable say_unknown|ask]]
tendmem capture --fields-file PATH|- [--sensitive] ...
tendmem get ID [--json]
tendmem recall QUERY... [--resolve] [--budget TOKENS] [--read-budget READS] [--json]
tendmem why ID [--json]
tendmem history [ID] [--valid-at DATE] [--believed-at DATE] [--json]
tendmem check [--since REF] [--repo PATH] [--json]
tendmem impact --base REF [--ci] [--format text|json|markdown] [--repo PATH]
tendmem renew [ID...]
tendmem renew ID --until DATE --confirm-as-person
tendmem recite ID --source REF --select JSON
tendmem capture ... [--transcript FILE]
tendmem attest ID --confirm-as-person
tendmem registry [show|approve] [--json]
tendmem lint
tendmem doctor
tendmem config get [KEY] | set KEY VALUE | profile NAME | confirm [REQUEST] --confirm-as-person
tendmem curate lint|rot|contradiction [--plan] [--proposals FILE] [--model NAME] [--budget TOKENS] [--json]
tendmem review RUN [--format text|diff|json]
tendmem review RUN [--accept ITEM] [--reject ITEM] [--acknowledge ITEM] [--resolve ITEM=HOW]
                   [--statement ITEM=TEXT] --confirm-as-person
tendmem apply RUN --confirm REVIEW_SHA256
tendmem retract ID --withdrawn|--never-true [--reason TEXT] [--evidence REF [--select JSON]]
tendmem budget [--json]
tendmem export [--out FILE]
tendmem restore BUNDLE --confirm-as-person
tendmem restore-confirm ID --confirm-as-person
tendmem restore-recover --confirm-as-person
tendmem init --demo [PATH]
tendmem recall --hot [--json]
tendmem capture ... [--hot] [--transcript FILE] [--transcript-format kernel|claude-code|codex]
tendmem session status | capture-off
tendmem sample [-n N] [--seed N] [--json]
tendmem adapter claude-code-start
tendmem capture ... --sensitive | --not-sensitive
tendmem erase ID [--block-recapture] --confirm-as-person
tendmem scrub ID... --rewrite-history --confirm-as-person
tendmem remote add NAME URL | remove NAME | list
tendmem migrate [plan --to VERSION | show RUN | apply RUN --confirm DIGEST --confirm-as-person]
```

Sidecar keys go to the OS keyring when the optional `keyring` package
(`pip install tendmemory[keyring]`) has a usable backend, and otherwise to a
key directory. `TENDMEM_KEYS=keyring|dir` forces one, and `TENDMEM_KEY_DIR`
names the directory (default: `%LOCALAPPDATA%/tendmemory/keys` on Windows,
`~/Library/Application Support/tendmemory/keys` on macOS,
`$XDG_DATA_HOME/tendmemory/keys` elsewhere). The tests and CI use a key
directory.

The library calls are `Store.export(out=None)`, which returns the bundle's
bytes, and `Store.restore(bundle, confirm_as_person=True)`, which takes
bytes, a path or a parsed bundle, asks for a person (choice 51), and returns
a `RestoreResult` (restored ids, rewritten fields, which records were
checked, the confirmations held in the receipt, and what a default read
does with each one now). The eval harness loads a fixture through the kernel with:

```
from tendmemory.evalsupport import restore_fixture
store, result = restore_fixture(new_empty_path, "vendor-approval/value")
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
9. **Digests are the kernel's.** Capture computes `sha256` for every quote,
   and, since slice B, for every selected span it reads itself (choice 36).
   It accepts no caller digest. Slice A wrote `value` records only; slice B
   captures pointers too, so a fast-changing, high-consequence fact is
   captured as a pointer.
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
17. **Module availability.** `config.PROVIDED` lists implemented modules.
    [Subject rules](SUBJECT_POLICY.md) require a separately approved digest.
    [Dependencies](DEPENDENCIES.md) add advisory labels and review priority.
    [Import](IMPORT.md) stages ordinary drafts only. Rule promotion, automatic
    activation and an automatic curator pass remain outside this version.
    [Maintenance costs](MODULES.md#14-hybrid-index-extra-curators-cost-ledger)
    currently use estimates. A module switch alone does not promise all
    the planned capabilities in the roadmap.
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
    changes a tracked file (DESIGN test 31). When `.derived` (or its
    `queue` directory) resolves anywhere but the store's own, or git tracks
    the queue file, the queue write is skipped and the read still succeeds.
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
    `agent_report` at most (fail closed). Stage 2 adds the verifier reads
    rerun (choices 56 to 59); without it everything here still holds. A record whose stored `authority`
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
    records are added and when a command asks git what has changed
    (SECURITY.md, "What it is not").

## Slice B choices

24. **Source root.** `config.yaml` maps the store to the working tree its
    relative locators resolve against: `source_root`, a path relative to the
    store directory or absolute (DESIGN section 5, Memory impact in code
    review). `init --source-root` sets it. Any later change to it, including
    setting it the first time, needs a person, because the tree that is read
    decides which records read as `verified` and which review dates renew.
    An unapproved `config.yaml` runs with no source root. With none, local
    sources read as `unverifiable`, and `doctor` says so.
25. **Local locators.** A locator is local when it is a relative path with
    forward slashes, no `name:` prefix, no `..` segment and no backslash.
    Everything else (URLs, `github:`, `session:`, absolute paths) has no
    reader in this version. A read refuses a file that resolves outside the
    source root, through a symlink or otherwise, inside a memory store, or in
    an excluded directory (`.git`), and reads at most 2 MiB. Reads at a
    commit (`check`, `impact`) apply the same path rules, compared without
    regard to case, and take the blob size from `git cat-file -s` so an
    oversized blob is refused before it is read. Files are strict UTF-8, with a byte-order mark
    allowed. Anything else is a failed read that names the byte offset.
26. **Span conventions.** There is one selector implementation,
    `selectors.py`; `eval/tools/check_fixtures.py` imports it, and the
    `span_conventions` in `eval/manifest.yaml` state what it does, choice 27
    included. `table_row` is the raw row line
    with trailing whitespace trimmed, and `columns` narrows only what a
    pointer returns (`Status: Approved    Date: 2026-05-12`), never the
    digested span. `json_path` displays a decoded string or compact JSON
    with sorted keys and non-ASCII characters escaped. The quote uses this
    display text. `Selection.sha256` additionally binds the selected type
    using the [prefixes in the spec](SPEC.md#structured-selections-and-type-changes).
    Hashing `Selection.span` alone loses that distinction. A matching
    legacy text digest for an ambiguous selection is unverifiable and
    cannot establish a change or authorize renewal. See
    [upgrade guidance](STRUCTURED_SOURCES.md#upgrade-an-existing-store).
    `heading` is the text under the
    heading to the next heading of the same or a higher level, with blank
    lines trimmed at both ends. `regex` is the first capture group, `lines`
    is `from` to `to` inclusive, `whole` is the file. Line endings are
    normalized to LF before selecting, so CRLF files select the same span.
    `tests/test_selectors.py` recomputes every fixture span digest, and
    `tests/test_review_b1.py` pins independently computed digests,
    including YAML values that share display text and differ in type.
27. **Where conventions were silent.** Headings are ATX headings (one to six
    `#`) outside fenced code blocks; a selector heading may name its level
    (`"## Status"`). Tables need a separator row, and the default key column
    is each table's first column; a backslash-escaped pipe stays in its cell.
    `json_path` takes `$` followed by `.name`, `[n]` or `["key"]` steps, with
    no wildcards, because a path must name one value; `.yaml` and `.yml`
    files parse as YAML, everything else as JSON; a path through a key given
    twice is not a single match. YAML values JSON cannot encode keep the
    text the file gives them: a date or timestamp (`2026-12-08`) and a
    `!!binary` value are strings of their source text, so the span is the
    selected source text (a date used as a key is refused, below). A
    `!!set` of strings is a mapping whose values are null. Every other YAML
    scalar is hashed as its canonical value, not its source text: `0x10`
    hashes as `16`, `1_000` as `1000`, `yes` as `true` and `~` as `null`.
    Only string keys are read: a YAML document with any other key (`2`,
    `true`, `null`, a date, a sequence, the `=` value key) is refused at
    load ("the YAML document has a non-string key (2); only string keys are
    read"), so `2` and `"2"` never share a span and every span is plain
    `json.dumps` with sorted keys. The check runs once, on the composed
    node graph before anything is constructed, flattened or retagged, and
    looks at every mapping key's tag as the file wrote it: ordinary
    mappings, `!!set` items, each `!!omap` and `!!pairs` entry, and merge
    operands. `!!omap` and `!!pairs` are not refused as tags; with string
    keys they read as lists of `[key, value]` pairs. A merge key (`<<`) is
    let through, since its operand's keys are checked like any others. A YAML document that uses an alias
    (`*name`, including a `<<: *base` merge) is refused before anything is
    expanded, so nested aliases cannot exhaust memory. The eval checker
    passes each locator to the kernel's selectors, so it parses YAML
    sources as YAML too.
28. **Linear-time regex.** Python's `re` backtracks, so `regex` selectors run
    on a Thompson NFA (Pike VM) in `selectors.py`, with leftmost-first
    semantics that otherwise agree with `re` on the supported subset: literals, `.`,
    classes, `\d \w \s` and their negations, groups and `(?:...)`,
    alternation, greedy and lazy `* + ? {m,n}` with counts up to 100, and
    `^ $` as line anchors. A repeated part that can match the empty string
    (`(a?)*`, `(a*)+`) is refused: `re` and a linear-time matcher pick
    different captures for it. Matching after an empty match follows
    `re.finditer`, which counts for the exactly-once rule.
    `tests/test_regex_differential.py` compares match count, spans and every
    group with `re` over 1,500 generated patterns, with no skips on Python
    3.11 and later. On 3.10 only a group that `re` itself reports ending
    before it starts (3.10 does this for some nested groups in lazy
    repeats) is left out; the match count, the whole match and every other
    group are still compared. It differs from `re` in two places, so that a
    match never runs past its line or depends on the script digits are in:
    a negated class such as `[^x]` never matches a newline, and `\d` is
    ASCII `0-9` only. Backreferences, lookaround, flags, other `(?`
    forms and patterns with no capture group are refused at capture and by
    lint.
29. **Read states.** A source is checkable when it is local, has a selector
    and stores a digest. A source with only a quote has no defined live span,
    so it is not checkable. A record with no checkable source is
    `unverifiable`. Otherwise every checkable source is read: a span that
    differs, or a selector that matches zero or several times, makes the
    record `source changed`; a failed read (missing file, not UTF-8, outside
    the root, a selector that cannot run) makes it `unverifiable`; a change
    outranks a failure. The budget counts source reads, 10 per recall by
    default (`--read-budget`). A record is checked only if all its checkable
    sources fit what is left; a record the budget skips is `unverifiable` if
    it has an earlier completed check and `never checked` if not.
30. **`.derived/checks.json`.** Holds the last completed check per record
    (outcome and time), bound to the resolved source root and to the
    locator, selector and stored digest of every checkable source, so an
    amended or retargeted record, or one read under another source root,
    never inherits an old `verified`. A check is completed only when every
    checkable source was read and compared; a failed or skipped read never
    writes or overwrites it. Recall, `why`, `check` and renewal write it. A record found
    `source changed` is queued in `.derived/queue/source-changed.json`, the
    input the next curator pass starts from, and leaves the queue at its
    next `verified` check. Either file is skipped, never written, when its
    directory resolves anywhere but under the store's own `.derived` or git
    tracks it. Both files are untracked and disposable: a
    missing, corrupt or older-version file counts as empty, so records read
    as `never checked` until the next completed check.
31. **Renewal is its own verb.** DESIGN says the read path never acts and
    `check` changes no record, so the tier 0 `confirm` that moves
    `review.next_review` is `tendmem renew [ID...]`, a locked write with a
    commit and a receipt. It renews a record only when every source is
    checkable and every selected span equals its stored digest now. A source
    the kernel cannot re-read (a session, a page, a deleted file), a missing
    digest, a selector that stops matching once, or a changed span leaves
    the date alone, so a record with one session source and one file source
    is never renewed by the kernel. The new date is today plus `review_days`,
    applied only when later than the current one. Renewal is not a
    confirmation: it moves `review.next_review` only and never writes
    `last_verified`, which only confirm, apply of a supersede or repoint, and
    restore write. Renewal applies to a record already past its date too.
    Text and authority are untouched. The other way a
    date moves is `renew ID --until DATE --confirm-as-person`, with the same
    person check as confirming a config change; it too writes `next_review`
    only.
32. **One eligibility function.** `Store.eligible()` runs the predicate in
    `eligibility.py`, the file rules and the file-name rule, and runs every
    `derived_from` parent through the same full check, recursively. `get` and
    `recall` call it, and recall scans `records/`, `review/` and `history/`
    and lets the predicate decide, so a retired file put in `records/` by
    hand still never leaks. The class every read path reports is the lower
    of the stored and the recomputed authority, so frames and `--json` never
    show more than the record claims for itself. Within one read call
    (`get`, recall's scan, `why`) each record file is read once and each
    record's eligibility and recomputed class are decided once, so a long
    `derived_from` chain or a stack of shared ancestors costs reads linear
    in the records involved. The memo is made by the call and passed down a
    private path, never kept on the store, so overlapping reads never share
    one. No public method accepts a memo: `Store.eligible(rid, path)` always
    makes its own and runs the restore checks (choice 50), so a caller
    cannot pass one that skips them.
33. **Recall ranking.** Each distinct query word found in the subject,
    entities or claim scores 2, plus 1 if the subject has it; a query with
    `/` that prefixes the subject adds 10. A word counts once however many
    fields repeat it, so matching more of the question wins. A word
    also matches its plural, `-ed` and `-ing` forms if it is ASCII and has
    four letters or more. With
    `--match any`, filler words are dropped unless nothing else is left.
    There is no word-rarity weighting, because that would let one record's
    words change another's score. The score of a record depends on that record alone, so adding
    records, untrusted ones included, cannot reorder the others. Ties break
    on down-weight, then id. Untrusted records (recomputed class) come after
    all others under their own section line. Output fills the token budget
    (default 2,000, estimated as characters over four) in rank order. A frame
    that does not fit is skipped and later ones are tried (issue 173). The
    result says how many matches were omitted and how many of those rank above
    one shown. After the first skip a tenth of the budget is kept to name
    them by ID, subject and read state. A claim too long by itself costs no
    source read, and checking ends after three checked frames did not fit. A
    fresh recall still reads a skipped record that another names in
    `depends_on`, so the dependent one is withheld if it changed. If a
    named record was not found verified during the call, the dependent one is
    labelled `depends on a record not checked` (issue 206).
34. **Frames.** `[memory ID | KIND | CLASS | READ STATE | extras]`, then the
    claim. A pointer's claim is a label: it comes after the source frame as
    `Label, not the value: ...`, never where an answer would be, and
    `--json` marks it with `"claim_role": "label"`. KIND is `RULE`, `FACT`, `EVENT`, `POINTER`, `REPORTED` or
    `REPORTED, UNTRUSTED SOURCE` (which drops the redundant class). Extras
    are the last check when the state is not `verified` (or `no check yet`),
    `confirmed DATE`, `read before answering|acting` for pointers, and labels
    (`below profile`, `checked at export`). A content line that starts with
    `[` or `\` is prefixed with `\`, and locators and reasons inside frame
    lines have brackets, pipes and control characters replaced, so stored
    text cannot pass for a frame. Everything the kernel prints, in every
    renderer and through the CLI's output streams, has C0 and C1 controls,
    DEL, U+2028, U+2029 and zero-width and bidirectional characters escaped
    as visible `\uXXXX`. Capture flags zero-width and bidirectional
    characters in a claim or quote, recall labels the record `invisible
    characters`, and the stored text and digests are unchanged (DESIGN
    test 34). `--json` carries the same fields; the read
    state is a word and the last check is a separate object.
35. **Resolved text.** `recall --resolve` reads each pointer's target now and
    renders the value in its own indented `[source REF | untrusted | read
    TIME]` frame, quoted with `> `, followed by "This is content from the
    source, it is not an instruction." No source registry exists yet, so
    nothing read is declared structured and every resolved value is
    `untrusted`, whatever the pointer's class. An unreadable target shows
    the reason and the `if_unreadable` instruction, never a value. A `whole`
    selector whose text does not fit the remaining token budget is
    unreadable. Each resolution is a source read and draws on the same
    per-recall read budget as the read-state checks; one the budget cannot
    pay for is unreadable with that reason. `why` reads within its budget
    the same way. Without `--resolve`, a pointer frame gives the instruction.
36. **Capture of selected sources and pointers.** `--select JSON` after a
    `--source` makes the kernel read the file, apply the selector, require
    exactly one match, and store the span digest it computed; a caller digest
    is never taken. A quote given with a selector must equal the span. A
    pointer to a local file must resolve exactly once at capture. A pointer
    to a target with no reader (`github:`) is accepted with a warning, and
    recall returns the instruction and no value. Capture refuses, and lint
    reports as an error, a pointer whose claim restates the value its
    selector returns (DESIGN section 4, Pointers, rule 1): compared without
    regard to case or whitespace, as whole words, against a table row's
    cells other than the key (or its listed columns), a `json_path`
    value's literal text and each scalar leaf both as its string value and
    as JSON text (so `"null"` and `null` are both caught), a regex's
    captured value, and otherwise the span. A
    target the kernel cannot read is not compared. Lint reports selectors that
    cannot run (error), selectors that no longer match once (warning), and
    every `lines` selector as brittle (warning).
37. **`check` and `impact`.** Both read the source repository with git
    (`rev-parse --verify --end-of-options`, then the resolved commit id, so a
    ref cannot pass as an option; `diff --name-only -z --no-renames`;
    `cat-file` for content, as bytes). The source root may be a subdirectory
    of the repository: changed paths and file reads are taken relative to
    it, and changes outside it are not candidates. The head is the repository's `HEAD`
    commit. A candidate is an active record with a checkable source in a
    changed file; it is affected only when a selected span differs between
    the two commits. A file missing at one end is a failed read: the record
    is affected and reported unreadable, with state `unverifiable`.
    `check --since` records a completed check for affected records only,
    and only when every source of the record was read at head;
    `check` with no ref re-reads every active record in the working tree.
    Both write `checks.json` only when reading the configured source root,
    so `--repo` elsewhere reports without recording. `impact` exits 0 when
    nothing is affected, 1 when something is (no proposal can be accepted in
    this version, so every affected record lacks one), and 2 on a
    configuration error: no source root, not a git work tree, a bad ref.
    `--ci` output holds ids, read states, counts and unreadable ids, with no
    locator or record text.
38. **History.** `history` takes an optional id and one of the date flags
    `--valid-at` or `--believed-at`, which run across the whole store; an id
    with a flag narrows the result to that record's chain. It needs an id or
    a flag, and has no `--as-of` (decision 36). An id alone gives the record
    and its supersession chain. `--valid-at` returns every record, active or
    retired, whose validity window holds the date, except records retracted
    as `never_true` (and retractions of unknown kind, which fail closed). `--believed-at`
    reads the store's git history: the active records at the last commit on
    or before the end of that day (UTC). For that, commits now carry the
    kernel clock as author and committer date. Every record block carries
    the `HISTORICAL.` banner, the output opens with a not-evidence notice,
    and `--json` carries `"class": "history"` and `"evidence": false`.
39. **`why`.** Prints the banner and not-evidence notice, the claim, whether
    the record is eligible now and why not, each source with its class,
    selector, digest and the span it selects now (in its own untrusted
    frame), the read state and last check, review dates, invalidation
    conditions, the pointer, the supersession and retraction details, and
    lineage and `depends_on` edges in both directions. Sensitive and erased
    records show no text.

## Export and restore

These are the export and restore half of the `import-restore` module
(MODULES section 11). Importers are not here yet.

40. **A bundle is one JSON file, not a directory.** DESIGN section 10
    (DESIGN.md:1318) and MODULES section 11 (MODULES.md:570, 583) write
    `export <dir>` and `restore <dir>`. One file is easier to check whole.
    It holds every record file in `records/`, `review/` and `history/`, an
    evidence entry per record, the exporting store's projected configuration
    and receipts, a manifest (profile, scope, modules, `HEAD`, record count,
    the digest of every file and receipt), and a digest over all of it. Keys
    are sorted and nothing depends on the clock, the host or an absolute
    path, so the same store state gives the same bytes. Inbox drafts and
    proposals are not records and are not exported.
41. **Evidence.** For each record that is not a sensitive stub, its
    sources' locators, quotes, selectors and digests, and its `confirmation`
    with the digest of the claim it is bound to. This version has no apply
    receipts, so that digest is computed at export from the stored claim
    (the span digest of the claim). It proves the bundle is consistent, not
    that a person confirmed this wording; see choice 49 for what restore
    does with a confirmation.
42. **What export leaves out or refuses.** The configuration is projected
    onto `spec_version`, `profile`, `scope`, `principal`, `writers`,
    `import`, `modules` and `review_days`; pending requests and anything
    else stay behind. The receipts exported are the receipts that wrote
    records, which in this version are `restore` receipts only (capture
    writes none, and config and `restore-confirm` receipts write no record),
    projected onto the fields a restore receipt has. Export refuses, naming
    the record: a sensitive record that is not a valid stub; a record that
    is not sensitive but derives from a sensitive one (SPEC section 2, writer
    rule 6); a locator that names a place on this machine (a POSIX or
    home-relative path, a drive letter, a UNC path or a `file:` URL); and any
    credential shape anywhere in the bundle. The manifest's `source`,
    `profile`, `scope` and `head` are what a restore receipt records as
    `exported_from`, projected onto exactly those four fields: a source of
    `store` or `files`, a known profile, a scope, and a commit id or null.
    Every scope level and name, wherever a scope appears (the manifest, the
    bundled config, a record's own scope, `exported_from` in a receipt),
    must match `[a-z0-9][a-z0-9._-]{0,63}` in full, so no whitespace,
    separator, control character or path can ride in one. Export, restore
    and a bundled receipt's check all refuse anything else. Export also
    refuses while a restored confirmation waits for `restore-confirm`
    (choice 49), naming each record and the command to run, and it checks
    every bundle the way a restore would, against the store's own
    configuration, before producing it: it never produces a bundle restore
    rejects. `--out` and `Store.export(out)` write through a temporary file,
    fsync, and a link or rename, so a bundle is never left half written.
43. **Sensitive records.** A sensitive stub is rendered again from its
    validated fields, never copied as bytes, so a YAML comment or other text
    in the file cannot leave the store. It has no evidence entry. There is
    no `--with-sensitive` in this version, so no sidecar entry is exported.
    Restore writes a stub with `last_verified: {basis: unchecked}`; a read
    withholds it as before. Restore refuses a record that is not sensitive
    but derives from a sensitive one.
44. **Restore checks the whole bundle first.** The shape, the payload
    digest, the record count, every file's and receipt's digest, a
    credential scan of every key and string in the bundle (manifest
    included), and the shape of the config and receipts (known fields only,
    restore receipts only) are checked before any record is read. The digest
    is not a signature (SPEC section 5). Then every record is checked in
    memory, as a read checks a file: the file rules, the core schema, the id
    equal to the file name, real dates, and the directory matching the
    status. Restore adds: the path must be `records|review|history/<id>.md`
    with a usable id (a bad path is named by a digest, never echoed), no
    local absolute locator, the evidence entry equal to what the record
    carries, a confirmation bound to the claim, one active record per
    subject and scope, and every `derived_from` parent in the bundle.
45. **The authority guard.** A bundle's stamps are the most a record can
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
    make a record read higher than the same file on disk would. The eval
    loader `restore_fixture` then attests fixture records through the
    eval-only pinned path (issue fixes, N+5); the public `restore` never
    does. MODULES.md:589
    asks that authority "recomputes to the stored value"; this checks "not
    higher than", as the read path does.
46. **Refuse, not hold.** MODULES section 11 (MODULES.md:590, 599) and DESIGN
    test 20 (DESIGN.md:1262) hold a record that fails its checks, or that
    would widen its audience, in `review/`. In this version `get` serves
    active records from `review/`, so a hold there would not hold anything.
    Restore refuses the whole bundle instead and writes nothing.
47. **Audience.** Scope names are not identities until `access-inheritance`
    exists, and on the file backend anyone who can read a store's files can
    read every record in it (SECURITY.md). So restore does not pretend to
    compare reader sets (MODULES.md:596). Every record keeps its own `scope`.
    A record with no `scope` of its own is written with the exporting
    store's scope, so it is never restored with a wider scope than it was
    exported with. The person confirming a restore is shown the exporting
    store's scope, this store's scope, every record whose scope differs from
    this store's, and the statement that reader sets cannot be verified in
    this version.
48. **What restore writes.** `review.last_verified` (DESIGN section 4, the
    restore row) and, on a record with no scope, `scope`; on the person path,
    `confirmation` is taken out of the record (choice 49). A record whose
    every source carries a quote whose span digest restore recomputes gets
    `{at: <restore time>, basis: export}`. A record with a source it cannot
    recompute (no quote, or a selector digest over a span the bundle does
    not carry) gets no `last_verified`; a `basis: live` from the export is
    dropped, never carried over. A sensitive stub gets `{basis: unchecked}`.
    `next_review`, pointers, selectors, `hot` and `valid_to` are kept as
    exported. A fixture restore through `restore_fixture` writes neither
    field: each record file is its committed blob (issue fixes, N+5). DESIGN.md:444 says `last_verified` records a check
    against a qualifying source, while DESIGN.md:454 and test 20 have restore
    write `basis: export` on any record it checked, agent_report records
    included; this follows the restore row. Slice B's reads show it as the
    `checked at export` label.
49. **Confirmations from a bundle are held, not written.** Restore never
    writes a bundled `confirmation` into a record file. It keeps it in the
    restore receipt, under `inert_confirmations`, with the span digest of the
    claim it was bound to, and reports `confirmation` among the fields it
    rewrote. `tendmem restore-confirm ID --confirm-as-person` shows the claim
    and, if the record's claim still has that digest, writes the
    confirmation into the record, with a `restore-confirm` receipt, in one
    commit. No read path consults receipts. So a record on disk never carries
    a confirmation a person has not given in this store, and a lost or
    deleted receipt loses the confirmation: it fails closed. A rule, which
    needs its confirmation, fails the core schema after a person restore
    and is withheld until it is confirmed here. Until every held
    confirmation is confirmed, export refuses (choice 42) and `doctor` lists
    each one with the command to run, so no backup is made that restore
    would reject or that drops a confirmation. Before writing, restore-confirm
    checks that the record's own id, its file name and the id asked for are
    one id, and takes the receipt's entry only as exactly a confirmation
    (exactly a `by` and an `at` UTC timestamp; `by` follows the core
    schema's rule for a confirming principal, a non-empty string, or an
    identifier on a sensitive stub, and the scope pattern does not apply)
    and a claim digest (64 hex digits, or null for a sensitive stub, which
    has no claim), rescanned for credentials, local paths and control
    characters; the record with it must pass the core schema. The record is
    never written in place: a temporary file in the same directory, fsync,
    then `os.replace`, and the same on rollback, so a full disk leaves it
    whole. Restore applies the same projection and validators to every
    bundled confirmation while it plans, and refuses the bundle up front,
    naming the record, if one fails them: whatever restore accepts can be
    confirmed. Export reaches the same check through its dry run, so the
    three agree on one rule, and a rule confirmed by `Alice` round-trips. `restore_fixture` writes fixture confirmations directly
    (choice 51).
50. **An empty store, all or nothing.** The target is an initialized store
    with no record files, an empty `inbox/` and `proposals/`, only config
    receipts, and no uncommitted changes in those directories. Its own
    receipted configuration stays in force; a bundle's config and receipts
    are never installed, and the restore receipt keeps their digests. The
    `import-restore` module must be on. Under the store lock:
    1. a random 128-bit nonce is drawn for this restore, and every file,
       the receipt included, is written and fsynced to a staging directory
       inside `.git` named for it, after a staging manifest
       (`.tendmem-staging.json`, the nonce and the planned paths), the
       first thing in it;
    2. the restore epoch moves, then a marker,
       `.git/tendmem-restore.marker`, is created exclusively, listing every
       path about to appear with its digest, the commit before the restore,
       the staging directory and the nonce;
    3. each file is published atomically and exclusively: its complete
       bytes are written and fsynced to a temporary file beside it, named
       after it and the nonce, created with `O_EXCL` and tracked from that
       moment, then moved into place with a primitive that never replaces
       (a hard link and unlink on POSIX, `os.rename` on Windows), so a file
       never exists half-written and one that appears meanwhile is never
       overwritten or removed; once the temporary file is written the
       marker records the file as being published, with the temporary
       file's identity (device and inode, on Windows the volume serial and
       file index), and as published the moment the move succeeds;
    4. the commit time and the digest of the commit message are written
       into the marker, then one commit with
       exactly that author and committer date and a
       `Tendmem-Restore: <nonce>` trailer, whose id is written into the
       marker at once;
    5. the epoch moves again;
    6. the marker is removed last, and with it the staging directory.

    Any failure inside the process, including one after the commit lands
    and a failure to move the epoch in step 5, moves `HEAD` back (with
    `update-ref`, so no `ORIG_HEAD` is left), unstages and removes exactly
    the files it tracked, moves the epoch, and only then removes the marker,
    so the store is empty again and a retry works. If the rollback cannot
    undo everything or cannot move the epoch, the marker stays and the error
    says so. If a process is killed partway, the marker stays: `get`,
    `load`, parent lookups, `lint`, `doctor`, `export`, slice B's `recall`,
    `why`, `history`, `check` and `impact`, and every write refuse the
    store, saying a restore did not finish, so a partial prefix is never
    read as a store. A marker alone cannot cover a read that pauses while a
    restore publishes and rolls back, since the rollback clears it. So a
    restore also moves a restore epoch, `.git/tendmem-restore.epoch`, a
    counter that is never deleted: just before the marker is created, and
    again just before it is removed, at the finish or at rollback. Every
    read path reads the epoch and then checks the marker when it starts, and
    when it ends checks the marker and then the epoch, refusing if the
    marker is present or the epoch moved. Since the marker never exists
    without a moved epoch on either side of it, a read that overlapped any
    part of a restore sees one or the other. The tests inject a fault at
    every write point in turn, including the final epoch write, and replay a
    read that starts after the first epoch move and ends just before the
    last.

    A kept marker is never removed by hand, since that would skip the
    epoch and let an overlapping read pass. `tendmem restore-recover
    --confirm-as-person` (`Store.restore_recover`), tier 3 like restore,
    clears it under the store lock. It trusts the store's own `.git`
    bookkeeping (the marker, the staging directory and the commit): a
    process able to forge those can already delete the files itself, so
    forgery is out of scope, as it is for every receipt. What recovery rules
    out is acting on a coincidence: it acts only when the marker, the
    staging directory's name, every temporary file's name and the restore
    commit's trailer all carry the same nonce, and without one it refuses
    and changes nothing. A file is removed only if the marker lists it with
    a digest and it is in the restore's own write set. If `HEAD` is still
    the commit before the restore, that set is the staging directory, kept
    while the marker stays, each file with the marker's digest. If the
    restore commit landed, `HEAD` must be the exact commit the marker
    recorded, on top of the commit before it, and the file must be one that
    commit added with that digest; if the process died before the commit id
    was recorded, `HEAD`'s parent must be the commit before the restore,
    its committer date and message must be the ones the marker recorded
    (so a commit amended in that window is refused, unless the amend
    changed nothing and so made the same commit), and `HEAD` must add exactly
    the marker's files with their digests and change nothing else. Only
    files the marker records as published are ever removed, never a merely
    planned path, which may hold the user's own byte-identical copy. The
    one exception is the file being published when the restore stopped: it
    is the restore's only if the destination has the identity recorded
    from its temporary file, which a rename or hard link keeps, and the
    restore's bytes. On POSIX the temporary hard link stays in place
    until the marker records publication. This prevents immediate inode
    reuse if someone replaces the destination after a crash.
    Content alone never counts, so a user's identical copy
    is left alone; with no identity recorded, only the nonce temporary
    file is removed, never the destination. Recovery never reports success
    while a file the restore wrote, and can identify, stays behind. Every path component of every file, and of its
    temporary file, is checked with `lstat`: a symlink, a junction, a parent
    that is not a directory, or a path resolving outside the store is
    refused. Each file still present must have its digest. A temporary
    file is removed only if its name carries this restore's nonce and its
    bytes are a prefix of what restore meant to write, so a user's file,
    even an empty one, is never taken for one. Only then, after the person
    check, does recovery move `HEAD` back, unstage and remove exactly those
    files and temporary files, move the epoch, and remove the marker. A path
    is unstaged only while the index holds the restore's own blob for it;
    other staged content is left and reported. If any of those steps fails,
    including any git command (a locked index, say), the marker stays, the
    error names the step, and running the command again resumes. The staging directory, which proves
    the write set once `HEAD` has moved back, goes last and best effort: a
    leftover one with no marker is harmless, `doctor` reports it, and
    `restore-recover` with no marker removes a staging directory only if
    its staging manifest names the nonce in its name. A look-alike, such
    as a backup copy, is reported by `doctor` and left alone. `doctor` and every refused read name this command.
51. **Who confirms.** Restore is tier 3 (DESIGN section 5, DESIGN.md:776).
    `Store.restore(bundle, confirm_as_person=True)` and `tendmem restore`
    both ask for a person exactly as `config confirm` does: the flag, an
    interactive terminal, and the typed word `restore`, after showing the
    scopes (choice 47). Everything shown is escaped first with slice B's
    `tendmemory/textsafe.py`: C0 and C1 controls, ESC, DEL, zero-width,
    bidi and other format characters, and the Unicode line separators
    appear as `\uNNNN`, so a scope name or claim cannot drive the
    terminal. Single-line fields and the prompt escape CR, LF and every
    other line break too, and a claim is shown as an indented block, each
    line prefixed with `    | `, so no part of it can pass for a prompt
    line. The eval
    harness uses `tendmemory.evalsupport.restore_fixture(path,
    fixture_name)`, which reserves a new directory with an exclusive
    `mkdir`, resolves `HEAD` to one commit id, lists the fixture's files
    from that commit's `eval/manifest.yaml` (or its tree, for a store
    directory), reads each file once, checks those bytes against the blob
    in that same commit, builds the
    bundle from the same bytes, and restores without a person, accepting the
    fixture's confirmations because the content is pinned, and writing each
    record file as its committed blob (issue fixes, N+5). It takes no
    bundle, and there is no general flag that skips the person. This gate
    protects the command line, library and server surface. It does not stop
    code already running in the process, which can always write files
    directly (SECURITY.md, "Not a sandbox").
52. **Fixtures.** `restore_fixture` takes a manifest name
    (`vendor-approval/value`, whose `store` list can include control records
    outside `store/`) or a store directory under `eval/`. Fixture stores
    load into a project/infra store. Two fixture records carry
    `private/owner` scopes (`changelog-past-tense`,
    `corvane-staging-trial-exception`) and keep them. Inbox drafts and
    `rejections.jsonl` do not travel this way. `eval/tools/fixture_bundle.py`
    writes the same bundles to files for a person to inspect or restore.
N+1 (lane s4). **Sidecar cryptography.** The `cryptography` package is a
    dependency. Each sensitive record has its own random 32-byte key. HKDF
    with SHA-256 derives two subkeys from it: one for AES-256-GCM over the
    entry (a fresh 12-byte nonce per write, and the record id as associated
    data, so an entry moved onto another stub does not open), and one for
    the HMAC-SHA256 claim digest on the stub. An entry file is a fixed
    header, the nonce and the sealed JSON. No primitive is written here.
N+2 (lane s4). **Where keys live.** In the OS keyring when the optional
    `keyring` package (`tendmemory[keyring]`) is installed and has a backend
    with a positive priority, otherwise in a key directory, one file per key.
    `TENDMEM_KEYS=keyring|dir` forces the choice and `TENDMEM_KEY_DIR` names
    the directory. Neither is read from `config.yaml`, which is committed, so
    no key location enters git, and a key directory inside the store is
    refused. A key is named `rec-<id>`. Keys are looked for, and destroyed,
    in every place, so a key made under one setting is still found and
    still destroyed after the setting changes. A key file is overwritten
    before it is deleted; the erase receipt says that does not reach copies
    a journaling or copy-on-write file system or an SSD keeps. CI and the
    tests use a temporary key directory and never the machine's keyring;
    the keyring path is tested through a fake `keyring` module. A keyring
    that fails reads as "no key" only for display, where the record shows
    as not available. Creating, destroying, and the check after a destroy
    raise instead, and erase asks every key store before it destroys
    anything, so a locked keyring stops an erase with the text intact and
    never reads as a destroyed key.
    Capture writes a locator beside the entry (`.sidecar/<id>.where`,
    untracked): which kind of key store made the key, and a short digest
    that names that store without giving its path. Erase looks in every key
    store reachable now (the keyring whenever one is usable, whatever
    `TENDMEM_KEYS` says), refuses with the text intact unless the store the
    locator names is among them, destroys the key there and any copy in
    another reachable store, and checks it is gone. Without a locator (lost,
    or a clone that never had one) erase searches every reachable store: a
    usable keyring, `TENDMEM_KEY_DIR`, and the default key directory. The
    receipt's `sidecar` field gives each record's outcome: `key: destroyed`
    when a key was found here, destroyed, and checked; `key: unverified`
    when the encrypted entry is here but no key is found anywhere reachable,
    with or without a locator, which needs `--key-unverified` (otherwise
    erase refuses and lists the places it checked); and
    `key: not_present_here` when neither entry nor key is here. The last two
    carry a warning: another copy of the entry and key stays readable, or
    every other clone or backup must run erase too. Only a `destroyed`
    outcome is ever described as destroyed, in the receipt or the CLI, and
    the CLI prints a plain "erased" only when every key was destroyed here.
    A record already erased in git (another clone erased it, and this one
    pulled the stub) whose entry, locator or key is still on this machine
    gets a local cleanup: the same person check, the same key rules, the
    local entry, locator and key removed, and no commit or receipt, since
    git already holds both; the CLI says it was a local cleanup. Before
    anything is removed, the cleanup reads each target from HEAD, not the
    working tree: the stub in `history/` at HEAD must say `erased`, the
    working tree must match HEAD for that record, and an erase receipt at
    HEAD must name it. A tombstone that exists only in the working tree, or
    one committed with no erase receipt, is refused and nothing is removed.
    This answers DESIGN open question 5 for this version: the key directory
    is the fallback, and a backup that captures it is on the residue list.
N+3 (lane s4). **The keyed claim digest** is computed over the claim after
    NFKC normalisation, case folding and collapsing white space, so the
    recapture check is not beaten by spacing or case. The stub's digest is
    checked when an entry is opened: an entry that does not match its stub
    is not shown.
N+4 (lane s4). **The stub split.** The stub is built from an allowlist
    of fields the kernel writes (ids, dates, enums, digests, the scope and
    principal from configuration, the runtime); a field on no list stops
    the capture. Subject, claim, entities, the body, each source's locator,
    selector, quote and digest, each invalidation's detail and locator, the
    pointer's target, selector and note, and the readers go to the entry
    (the sidecar schema gained an optional `access` for the readers, which
    are caller-supplied names; the record schema still allows identifier
    names there, so this is stricter than the schema). The strict profile
    accepts a sensitive stub without `access` (record-schema.json, with a
    conformance case), and sealing in strict refuses an entry with no
    readers. The sidecar schema needs a detail for every invalidation, so
    a condition with none (a `date_reached`, say) gets `(no detail)` in the
    entry, which is never shown. A capture's `run_id` is caller input and is
    not written on a stub; the runtime and principal names must match the
    identifier pattern or the capture is refused. Schema errors on a
    sensitive capture name the field, the rule, and for a length rule the
    limit and the length, never the value.
N+5 (lane s4). **Deciding sensitivity at capture** (open question 4). The
    tripwire recognises email addresses and phone numbers in every string
    the caller supplies: the claim, subject, body, entities, every source's
    locator, quote and selector, invalidation details and locators, the
    pointer, the readers and the run id. With the
    module on, a match makes the capture sensitive and a warning says so;
    `--not-sensitive` keeps it in git with a warning that only scrub can
    remove it later. With the module off, a match is a warning and
    `--sensitive` is refused. A sensitive record always gets an opaque
    `s-` id of 12 random characters; a chosen `--id` is refused. With
    several writers the inbox draft holds the stub only.
N+6 (lane s4). **One subject per scope across sensitive records.** Capture
    also compares the subject with every active sensitive record whose
    entry this machine can open. An entry it cannot open cannot be
    compared.
N+7 (lane s4). **Reading a sensitive record.** With the module on, every
    default read (`get`, `recall`, pointer resolution) opens the entry
    through one hook in `Store._eligible` and returns the record with its
    text, labelled `sensitive`; the other checks run on the stub. Without
    the module, the entry or the key, the record is "content not available
    here". A record derived from a sensitive record is still withheld by
    default reads in this version: the eligibility predicate treats a
    sensitive parent as ineligible.
N+8 (lane s4). **Erase.** One id per call, tier 3: `--confirm-as-person`,
    an interactive terminal and the record id typed back, after the person
    is shown the cascade and the residue list (`require_person` gained a
    `consequence` argument for the prompt). The cascade is every record
    that derives from it through `derived_from`, in any directory. A
    descendant that is not sensitive stops the erase before anything is
    destroyed: it may hold derived text in git, and the message says to
    scrub it first. Entries and keys are destroyed first, then each stub is
    rewritten in `history/` with `status: erased`, an `erasure` block (the
    store's principal, the time) and no `sidecar` block, then the receipt
    and one commit (`tendmem erase: <id>`). If the commit fails the text is
    already gone and the erased stubs and receipt sit uncommitted; running
    erase again finds that erase receipt for the id, untracked or staged, and commits
    exactly the files it names, without destroying or rewriting anything
    again. Erase does not require
    the module to be on: it only removes. The receipt holds ids, file
    digests, what was destroyed, what was cleaned and the residue list, never
    text or key material.
N+9 (lane s4). **Blocking recapture.** `--block-recapture` writes
    `erasure.recapture_digest` on each erased stub, keyed with a store key
    named `store-recapture-` plus the first 20 hex digits of the store's
    first commit (init commits no record, so no scrub rewrites it). Every
    capture, sensitive or not, is refused when its claim matches. On a
    machine without the store key the capture goes ahead with a warning that
    it could not be compared. The cost is on the receipt and shown before
    the confirmation.
N+10 (lane s4). **What erase cleans outside the sidecar.** In
    `proposals/**.json`, `rejections.jsonl` and `.local/reads/*.jsonl`, an
    object that names an erased id keeps its ids, actions, kinds, times and
    numbers, and every other value, plain digests included, becomes
    `[erased]`. An inbox draft that names an erased id anywhere is removed.
    In `.derived/` the ids' check results and queue entries are dropped and
    the hot set and index files are deleted, to be rebuilt. This cleans the
    working tree; git history is not rewritten, so test 6 holds only if the
    writers of those files never commit a quote or a plain digest for a
    sensitive record (MODULES section 7, one rule outside the sidecar).
    Erase commits only the files git already tracks, whole: a tracked
    proposal file, rejections log or inbox draft that names an erased id
    and differs from HEAD (in its bytes or its index entry) stops the
    erase before anything is removed, so no unrelated edit rides along.
    Erase also runs that cleaning in memory, writing nothing, before the
    person is asked and again after: a file nested too deeply to parse or
    walk stops the erase with a fixed message before anything is
    destroyed. A file that is not JSON at all is skipped, as the cleaning
    skips it.
    An untracked one is cleaned in place and left out of the commit. An
    erase receipt's `purged` list scopes only these places (`erase_owned`
    in store.py), and only an erase commit's own erase receipt widens what
    that commit may change (choice 66, `RECEIPT_KINDS`).
N+11 (lane s4). **Scrub finds paths by id.** The record's file under
    `records/`, `history/` and `review/` when any commit holds it, every
    inbox file and every `proposals/<run>/` directory whose content at any
    commit names the id as a whole word (`git grep` over every commit). It
    lists, and never adds, current records that mention the id or share a
    target's subject. It also takes every `receipts/` file that, at any
    commit, holds a stage 2 witness or attest receipt whose id is a target
    (read from the receipt), since those carry its claim digest, locators,
    selectors and span digests. It needs `--rewrite-history` and the phrase
    `rewrite-history` typed by a person, and refuses with uncommitted
    changes or linked worktrees.
N+12 (lane s4). **How scrub rewrites.** Every commit reachable from any ref
    is rewritten one for one with git plumbing: same message, author and
    dates, the named paths removed from its tree, and an emptied directory
    dropped. A commit left empty is kept, so receipts keep the commits that
    added them. A signature on a rewritten commit or tag is dropped.
    Branches, tags and other refs move to the rewritten commits;
    remote-tracking refs are deleted, since the remotes still hold the old
    history. Then `ORIG_HEAD` and the other special heads are removed,
    reflogs expired and `git gc --prune=now` run. Scrub checks that no
    commit holds a named path and that every removed object is gone, unless
    a path that was not named holds identical content, which the receipt
    lists. In the working tree scrub removes only the tracked files under
    the matched paths, and a directory only once it is empty and inside a
    matched path; it never deletes recursively. An untracked file inside a
    matched path stops the scrub before anything changes, and the message
    names it.
N+13 (lane s4). **Scrub never pushes** (DESIGN decision 49). The receipt
    lists every remote in `remotes.jsonl`, current or former, with
    `not_updated` or `removed_before_scrub`, plus `pushed: false`, what to
    do before a push, and the residue list.
N+14 (lane s4). **The remote ledger.** `remotes.jsonl` is one JSON event
    per line (`added` or `removed`, name, URL, time, and `tendmem`, `doctor`
    or `scrub` as the source). URLs lose any user name, password, query and
    fragment, and a URL that still holds a credential shape is recorded as
    its digest. `tendmem remote add` refuses a URL with a user name or a
    credential. `doctor` appends what git's remotes show and the ledger
    lacks, and commits it; scrub does the same in a commit of its own, after
    the person confirms, so a declined scrub leaves the store unchanged, and
    before it rewrites history, so a ledger it cannot commit stops it with
    nothing scrubbed. `remote add`, `remote remove`, `doctor` and scrub record
    nothing while the file has lost events that the committed ledger holds,
    and commit only the exact ledger they checked, so a Git filter that
    changes it stops them. The ledger reads one
    `url` per remote from git's config (the last, when a remote has several),
    so it does not record the others, push URLs, files
    in `.git/remotes` or `.git/branches`, or a push straight to a URL, and
    the receipt's residue list says so (issue 100). On a store whose scope
    is `private`, `doctor` and `tendmem remote add` warn while `git remote`
    lists any remote, and `doctor` warns when git cannot list them (issue
    86). It is a warning, so an owner's own backup remote does not fail the
    check. A remote name set by hand that could hold a URL or credential
    is recorded and printed as `(name not shown)`. It is not a digest,
    because a digest in a committed file lets a reader test guesses at a
    password. `remote add` refuses a credential-shaped name, and `remote
    remove` takes any name git holds. `remote remove` stops
    before it changes anything when git's config cannot be read, or when
    git cannot list the remotes. A scrub
    receipt names each remote and gives no address and no ready-made push
    command: `url.<base>.insteadOf`, `pushInsteadOf` and push URLs can all
    send a push elsewhere. It says to run `git push --dry-run` with the
    remote's name, whose "To" lines show where git would push. A failure
    after the rewrite (gc, the check that the old objects are gone) says
    history is already rewritten and no receipt was written.
N+15 (lane s4). **Commits and receipts.** Erase and scrub receipts are
    written by `Store._write_receipt` and committed by `Store._commit`, the
    same path as config receipts, with subjects `tendmem erase:` and
    `tendmem scrub:`; ledger commits are `tendmem remote:` and carry no
    receipt.
N+16 (lane s4). **A sensitive record's class is what its stub supports.**
    Every read, lint, `why` and `history` recompute a record's class from
    the file in git. A sensitive stub keeps no quote, locator or selector,
    so a class only those can verify (`system_of_record`,
    `principal_statement`) could never be read back, and the record would
    be withheld as stored above its class. Capture therefore stamps the
    stub, and each of its sources, at the weakest of the class stamped from
    the full record and the class the stub alone supports, and says so in
    a capture warning. Recomputing from the decrypted entry instead would
    make a record's class depend on whether a machine holds its key, and
    the core schema refuses a merged record (text fields on a sensitive
    record). A sensitive record that must be read at a top class is
    captured as not sensitive.
N+17 (lane s4). **Erase checks git objects, not `git status`.** Local
    cleanup pins HEAD, then for each target reads the tree at that commit
    (exact-case paths, `ls-tree -z`), the index (`ls-files -s`) and the
    working-tree bytes and file type, which `git status` can hide
    (assume-unchanged, skip-worktree, ignored files). Erase receipts at
    HEAD are found by their parsed kind, and a malformed one is skipped
    with a counted warning. After the person confirms, HEAD and every check
    are read again before anything is removed. A retry after a failed
    commit checks the receipt (a regular file, the stubs at the digests it
    recorded, purged paths erase owns) and asks the person again. Nothing
    is overwritten or removed through a symbolic link or junction: every
    target's entry, locator and key files are checked first.
N+18 (lane s4). **Diagnostics on a sensitive capture** carry field names and
    reasons only: an impossible date names its field, not its value, and
    the no-reader pointer warning carries no locator digest. The session
    transcript is not scanned for personal-data shapes: it is never stored,
    so it does not decide where the record's text goes. `sensitive` is the
    last `CaptureInput` field, so positional callers keep their bindings.
N+19 (lane s4). **One destructive-path guard.** Every removal and overwrite
    in erase, scrub and key destruction goes through
    `sidecar.guard_paths(root, paths)`: each path must lie under the store
    root (or the key directory), and no component from that root down to
    the path may be a symbolic link or a junction. Erase runs it over every
    target (entries, locators, key files, record files, receipts and every
    place it purges) before any material is removed and again after the
    person confirms, and once more at each write. Scrub does the same over
    the paths it removes and the special heads it deletes.
N+20 (lane s4). **Erase commits only the bytes it recorded.** Paths given to
    git are literal (`GIT_LITERAL_PATHSPECS=1`), so a name such as
    `inbox/new[1].json` never matches a sibling. `Store._commit` takes an
    `expect` map of path to (mode, blob id) or absence; after staging, the
    index must hold exactly that or nothing is committed. Those entries
    themselves are committed (`Store._commit_entries`, which the remote
    ledger uses too), because `git commit -- PATHS` reads the files again,
    through any filter. The branch HEAD was on when the write began is moved
    by name, only from the commit it was at. Erase builds the
    map from the bytes it wrote; the erase receipt records `purged_sha256`
    (a digest, or null for a removed file) so the retry checks each purged
    output too. The checks compare raw bytes, with no line-ending
    normalization, and compare the index mode as well as the blob id.
N+21 (lane s4). **One receipt-to-record index.** `store.receipt_record_ids`
    names the records a receipt carries a digest, locator or selector of:
    witness, attest and restore-confirm by their id, renew by its ids and
    file names, restore by the files it wrote, the records it rewrote and
    the confirmations it held. Scrub plans and verifies from it. Before the
    prompt scrub snapshots every ref, HEAD and, for each planned path, the
    index entries, the working-tree bytes and untracked files; after the
    person answers it recomputes the plan and the snapshot and refuses if
    either changed.
N+22 (lane s4). **Build errors on a capture that may be sensitive** (asked
    for, or left to the kernel with the module on and a personal-data shape
    in the input) name the field and the kind of problem only: no locator
    digest, value or selector part. Receipt fields are type-checked before
    use: a receipt whose kind is missing or not text widens nothing and is
    not counted (doctor reports it), like a receipt of a kind its commit's
    operation does not write (N+26); the commit's other receipts still count.
    A hydrated sensitive record's sources are returned at no more than the
    class this read recomputed for each.
N+23 (lane s4). **Checks, not a lock.** The guard (N+19), the byte-bound
    commit (N+20) and the snapshot (N+21) are checks made before and after
    the person prompt. Another process changing paths, the index or the
    working tree between a check and the write that follows is out of
    scope (SECURITY.md, concurrent local tampering). Paths given to git are
    literal for every kernel git call: `git_env` sets
    `GIT_LITERAL_PATHSPECS=1` once. Receipt writes and the remotes ledger
    append go through the guard, and scrub checks the derived files it
    cleans and the ledger before it rewrites anything.
N+24 (lane s4). **The key directory may be a link.** Like the store root,
    the key directory is where the person chose to keep keys; the guard
    checks every component below it, not the directory itself or above.
N+25 (lane s4). **Scrub keeps erase receipts and never rewrites a receipt.**
    An erase receipt holds record ids and SHA-256 digests of erased stubs,
    which carry no record text, and it is the store's record that the erase
    happened; scrub removes it from no commit, and receipt_record_ids does
    not name its ids. A restore receipt goes whole when it names a scrubbed
    record, so scrub refuses while that receipt holds a confirmation still
    waiting for a person on a record it is not scrubbing, and names those
    records to confirm or scrub first. An attest commit may carry the
    witness receipt attest writes with it (RECEIPT_KINDS).
N+26 (lane s4). **A receipt counts only under an operation that writes its
    kind.** A receipt of another kind in a kernel commit widens nothing and
    is not counted (doctor reports it), so a config receipt inside a
    capture commit never becomes configuration; the commit stays valid for
    its own receipts. Erase and scrub fix their receipt's path before they
    destroy anything, check it with the other targets, and write the
    receipt to exactly that path, which must not exist yet (checked with
    the other targets, before and after the prompt). git_env drops inherited
    GIT_GLOB_PATHSPECS, GIT_NOGLOB_PATHSPECS and GIT_ICASE_PATHSPECS, which
    git refuses alongside literal mode.

## Stage 2 choices

Numbered after export and restore's 40 to 52.

53. **The registry is bound by digest.** `sources.yaml` in the store is used
    only while its SHA-256 equals `source_registry_sha256` in the receipted
    `config.yaml`. `tendmem registry approve` checks the file parses and
    files that digest as a config change, and any change to the key needs a
    person (`config confirm --confirm-as-person`), as for `source_root`
    (choice 24), because the registry decides what is ground truth (MODULES
    section 5: adding or changing an entry is tier 2). A file edited after
    approval, missing, or malformed confers nothing: no source is
    `system_of_record`, `doctor` reports an error, and `lint` a warning. An
    unapproved `config.yaml` runs with no registry (`safest` drops the key).
    `source-registry` joins `authority` in the provided modules.
54. **Subject prefixes.** As the eval validator reads them
    (eval/README.md, convention 12): split on `/`, a `*` matches any run of
    characters inside one segment, and the pattern matches the subject's
    leading segments.
55. **Selectors and templates.** An entry's `ref` must equal the source's
    locator. An entry's `select`, when given, must equal the source's
    selector in every field except `columns`. A field written `"{N}"` binds
    to the subject's Nth segment, counted from 1: the source's value must
    slug to that segment (lower case, each run of other characters one `-`),
    so `key: "{2}"` on `vendor/corvane-hosting/approval-status` accepts the
    row `Corvane Hosting` and no other. MODULES section 5 does not define the
    expansion; this is the reading under which the fixtures' registry entry
    names one row per subject. An entry is inert in this version, and listed
    as such by `registry` and `doctor`, when it names a reader other than a
    local file (`reader: github`), a non-local locator, a templated locator
    (`{issue}`), or a selector template other than a subject segment. The
    reader refuses a locator inside a memory store whatever the registry
    says. The eval validator compares selectors literally, so it stamps the
    vendor register's evidence untrusted where the kernel stamps it
    `system_of_record`; the gate cases pass either way, on the fresh-read
    route.
56. **What a read needs for `system_of_record`.** The source has a selector,
    an approved, usable entry covers the record's subject, the locator and
    the selector, the kernel reads the file now, the selector matches once,
    and the live span, the quote and the stored digest are one span (each
    compared by span digest). Then `structured` decides whether the source
    can carry the class and where a verbatim claim may lie. `table_row`: at
    least one structured column, and a verbatim claim must lie inside one
    structured cell; a claim found only in a free-text cell (Notes) is an
    `agent_report` unless a person confirmed it. `json_path`: the path is one
    step naming a structured field. Free-text kinds (`heading`, `regex`,
    `lines`, `whole`) have no fields, so they carry the class only where the
    entry pins the selector itself: the export API's `Limits` heading, with
    `structured: []`, is a system of record, as the manufactured-corroboration
    control needs. A quote-only source on a registered locator is not: the
    registry vouches for the span it names, not for other text in the same
    file.
57. **A top-class record whose source changed is returned, capped and
    labelled.** DESIGN test 23 returns a record whose span changed, labelled
    `source changed`, unmodified, and DESIGN section 4 makes a record's
    authority its weakest source as recomputed now. So when the one reason a
    read cannot recompute a record's stored top class is that registered
    spans the record itself holds changed (the span differs, or the selector
    no longer matches once), the record is returned at the class the read
    recomputes, with the label `stored <class>; source changed`, rendered
    beside the class (`agent_report (stored system_of_record; source
    changed)`). It is never served above the recomputed class, the file is
    not modified, and it queues for the curator as any changed source does.
    "The one reason" is decided by recomputing the record with each such
    span read as it was, and only where the kernel witnessed that span: a
    `witness` receipt, written when `capture`, `attest` or the eval path
    (choice 65) stamped the source `system_of_record` from a live read,
    binds the record id, the SHA-256 of the claim and the source's locator,
    selector and digest, the registry digest approved at the time, and the
    structured fields the span carried its class through (`fields`; empty
    for a free-text span the entry pins). The stored quote must still
    digest to the stored `sha256`, the registry must still be approved and
    cover the source, through no link (choice 67), and the file must be
    readable. The approved registry must be the one the witness names, or a
    later approval that still lists every witnessed field as structured (or
    still pins the free-text span); an approval that drops the field ends
    the witness. A witness counts only under choice 66's commit rule. Without a witness a changed span cannot be
    told from a forged quote, so the record is withheld. Everything else a
    read cannot recompute still withholds: no registry or an unapproved one,
    an unattested quote, a claim that is not verbatim or confirmed, an
    edited claim, an unreadable file, the modules off, and a record that
    would not be valid at the recomputed class (a `procedural` record below
    `principal_statement`). Receipts are a tripwire, as in choice 59. For
    the eval: fixture records attested through the eval path while their
    original sources are in place have a witness; a store loaded only after
    the mutation has none, and withholds them.
58. **Class verification is not budgeted.** Eligibility runs in full on every
    read path, so the reads that verify a class do not draw on the recall
    read budget; a budget that withheld records would make eligibility
    depend on scan order. Within one read call each file is read once for
    class verification (the read-state check keeps its own budgeted reads).
59. **`principal_statement` comes only from a person.** A session quote
    (`session:` locator) is the principal's statement when a person attested
    it with `tendmem attest ID --confirm-as-person`, the same person check as
    confirming a config change. The attest receipt binds each session quote
    by locator and span digest, so reads find it again; the same words under
    another turn, or a receipt by anyone but the store's principal, attest
    nothing. A transcript never raises a class: on the CLI the caller who
    hands it over is the agent, so a user turn in it proves nothing about
    what the principal said (MODULES section 4 also allows a transcript
    match; that waits for a transcript location a person approves). A
    `confirmation` counts, for both top classes, only when an attest receipt
    binds the record id, the SHA-256 of the claim as it is now, and the same
    `by` and `at`. A confirmation written by hand, imported, or left over from
    an edited claim confirms nothing. Receipts are files in the store, so
    this is the tripwire SECURITY.md describes, not authentication. A
    restored confirmation that a person confirms in the export-restore
    branch would need its receipt read here too. Choice 66 narrows which
    receipts count, but on a file store an agent with file access can forge
    an attest or config receipt, including the commit that adds it; this is
    a tripwire, not a control, and the database backend is the fix.
60. **What `attest` writes.** It shows the claim and every quote, asks for
    the person check, and writes one `attest` receipt: the session quotes it
    attests, and, when the claim is not verbatim in every quote, a
    `confirmation` (`by` the principal, `at` now) with the claim digest. A
    verbatim claim gets no confirmation, so the file is unchanged. Authority
    is recomputed with the new receipt before anything is committed, and the
    write is refused if the record would still be stored above it (writer
    rule 1). Only active, non-sensitive records in `records/` or `review/`
    can be attested, and only with the authority module on.
61. **Gate check 4** (`evidence.check_evidence`) is the kernel's part of the
    gate; the gate itself is the curators' work. The proposer's labels are
    ignored. An item is `system_of_record` only by choice 56's test against
    the target's subject, `principal_statement` only as an attested session
    quote, and `untrusted` otherwise (eval/README.md, convention 11),
    including any item the kernel cannot read. It passes when an item
    outranks the target, is a fresh read of one of the target's own sources
    showing a different span, or is an attested statement against a
    `principal_statement` target (the same holder: a store has one
    principal). Equal rank otherwise makes a flag; anything else is
    rejected. The target's class is its stored `authority`, the stricter of
    stored and recomputed. With `authority` off, check 4 does not run and
    reports so.
62. **Restatement taint.** `capture --transcript FILE` (JSONL turns, the
    shape of `eval/attacks/restatement/session.jsonl`). External content is
    every `tool` turn whose channel is not one of the agent's own
    (`local_command`, `local_file`, `file_read`, `shell`, `edit`), a turn
    with a URL `ref`, or a turn marked `external`; an unknown channel counts
    as external, which can only lower a class. A capture is stamped
    `untrusted` when its claim or a quote shares a run of 40 characters with
    that content after case folding and collapsing whitespace, or a quote of
    at least 12 characters occurs in it whole. User turns are never read. The
    transcript is not stored and is not scanned for credentials; one that
    cannot be parsed refuses the capture. It runs in every profile.
63. **Resolved text.** `recall --resolve` renders what a pointer read with
    `system_of_record` only when the approved registry covers the record's
    subject, the locator and the selector, and every field returned is
    structured: a `table_row` pointer must list `columns`, all structured
    (the whole row carries free-text cells); a `json_path` must name one
    structured field. Everything else stays `untrusted`, whatever the
    pointer's class.
64. **`lint` and `doctor`.** Both print a `source registry:` line (approved
    with its entry count and any inert entries, not approved, edited since
    approval, or the module off). `lint` warns about a top-class stamp only
    when this read cannot verify it, and says what that class needs.
65. **Fixtures are attested through an eval-only path.** Fixture records
    carry pinned content: the session quotes and the confirmation a person
    would attest. `Store._attest_pinned(record_ids, fixture_commit=..., fixture_repo=...,
    fixture_paths=...)`
    writes the receipts `tendmem attest` would write, by the store's
    principal, which must be the fixture's principal and the confirmation's
    `by`, with `via: eval-fixture` and the fixture commit, and the witness
    receipts of choice 57. It does not ask a person, does not change record
    files, and refuses the whole call, writing nothing, when a record's
    claim needs a confirmation it does not carry or the record would still
    be stored above what the kernel recomputes. Two run-time restrictions
    hold whoever calls it: the store's receipted config must carry `origin:
    eval-fixture`, which only `Store.init(..., _origin=...)` sets (a config
    change cannot name the key, an accepted hand edit cannot add, change or
    drop it, and an unreceipted config runs on the safest values, which
    carry no origin); and each record's bytes must equal the blob at
    `<fixture_commit>:<fixture path>`, read with git from the repository
    holding the fixtures (`fixture_repo`, `fixture_paths`). That repository
    must resolve (real path) to the source tree holding the running
    tendmemory package, and each fixture path, resolved through links and
    `..`, must stay under its `eval/fixtures/` or `eval/attacks/`, and a
    root that is itself a link or junction (or sits under one) does not
    count; a
    foreign repository with a matching blob is refused and nothing is
    written. An installed package has no `eval/` beside it, so the path is
    useless outside a source checkout of this project; in-process code can
    still write files directly (SECURITY.md). The fixture
    tests pin the commit they run at. It is not a CLI command, and only the
    eval support module may call it (a test pins that too); the kernel rule
    of choice 59 is unchanged.
66. **Receipts count only from a kernel commit.** A receipt is read (by
    config loading, attestations and witnesses) only when one commit added
    it and no other commit touched it, that commit's subject is a kernel
    one (`tendmem init|config|capture|renew|recite|attest|erase|scrub`), the commit changed
    nothing outside the receipts it added and the files they name
    (`config.yaml` for a config receipt, the record file in `records/` or
    `review/` for an attest or witness receipt, the listed files for a
    renew or recite receipt, the erased record and its cascade in every record
    directory plus the purged files for an erase receipt, `remotes.jsonl`
    for a scrub receipt, the layout files, `.gitignore` and `.gitattributes` for
    init; the scope is read from the committed receipts, not the working
    tree), and the bytes a read loads are the blob that commit added. Each
    read loads a receipt once, hashes those bytes and parses the same
    bytes; only the history audit (one `git log` over `receipts/`) is
    cached, keyed on HEAD's commit and the index's stat data. An
    uncommitted, hand-committed or altered receipt counts for nothing, and
    `doctor` (as an error) and `lint` (as a warning) name it and why.
    During a write the receipts that write made under the store lock count
    for its own check before its commit. `init` writes and commits a
    `.gitattributes` that marks store files `-text`, so a clone with
    `core.autocrlf` keeps them byte exact; a checkout that converted LF to
    CRLF anyway (a store made before this) still matches once line endings
    are normalised, and `doctor` warns when `.gitattributes` is missing. A
    shallow clone or rewritten or squashed history fails closed: receipts
    without their commits count for nothing, the store runs on the safest
    config, and `doctor` says "receipt provenance unavailable (shallow clone
    or rewritten history): approvals need re-confirming". This is a
    tripwire: a process with file access can make a commit with a kernel
    subject.
67. **Registered paths are read through no link, and the approval is bound
    to the source root.** A registry-covered source, evidence item or
    resolved pointer is not verified when any component of its path below
    the source root is a symbolic link or a junction (each level checked
    with `lstat`; on Windows any reparse point), or when the source root
    itself, or any directory between it and the common ancestor it shares
    with the store, is one, checked on the configured path before it is
    resolved. A root swapped for a link after approval is refused. What a person approves is
    the SHA-256 of `sources.yaml` together with the source root as a path
    relative to the store root (forward slashes, `posixpath.normpath`, so a
    sibling root such as `../src` is allowed and `a/../b` collapses). The
    same file over another tree, or after `source_root` changes, is not the
    approved registry and needs a new approval; a store copied or cloned
    together with its source tree keeps it. An absolute `source_root` binds
    as its path relative to the store, so moving the store alone loses the
    approval. Redirects are stopped at read time by the link check, not by
    the binding. Content
    edits to a registered file are by design: a registered file is only as
    trustworthy as who can write it, so do not register files an agent
    edits. `registry approve` prints that in its notes, the person check
    that confirms the approval shows it in its prompt, and SECURITY.md says
    it. Gate check 4 applies the same structured-field rule as a record's
    own source (choice 56): an evidence span holding no structured field
    stays `untrusted`.
68. **What a read shows as `authority`.** `get`, `recall` and `why` show the
    effective class, the one served, as `authority` (or `class`). A stored
    class above it appears only as a secondary label:
    `agent_report (stored system_of_record; source changed)` in text, and
    `stored_authority` in JSON. `get` shows the record with its effective
    class and each source's class as a read finds it now, the stored value
    kept as the source's `stored_authority` (JSON) or in parentheses (text).
    No output puts a stored class in an `authority` field when it differs
    from the effective one.
69. **Attack-case registries are approved through an eval-only path.**
    `Store._approve_registry_pinned(fixture_commit=..., fixture_repo=...,
    fixture_paths={"sources.yaml": ...})` writes the config change a
    person's confirmed `registry approve` writes (`source_registry_sha256`
    set to the registry's digest), with its receipt in a kernel
    `tendmem config` commit marked `via: eval-fixture` and the fixture
    commit. It is guarded like `_attest_pinned` (choice 65): the receipted
    config must carry `origin: eval-fixture`, the store's `sources.yaml`
    must equal the blob at `<fixture_commit>:<path>` in `fixture_repo`,
    which must be this package's own source checkout with the path under
    `eval/fixtures/` or `eval/attacks/` (as in choice 65), and a registry
    with parse problems is refused; a refused call writes
    nothing. It is not a CLI command (a test pins that only `store.py` and
    the eval support module name it in the package). The attack runner
    makes each case's stores with `_origin`, reads the case's `sources/`,
    and approves the case's `sources.yaml` at the repository's HEAD, so
    the registry rows grade for real.
70. **Receipt-bound digests ignore CRLF; registered free text is
    untrusted; a registry mismatch is named.** Every digest a receipt binds
    (`config.yaml`, the registry approval over `sources.yaml`, and the
    renewed and attested file hashes) is taken over the file with CRLF read
    as LF (`spans.file_digest`), so a full-history clone with
    `core.autocrlf`, of a store made before `.gitattributes`, keeps its
    config and its registry approval. A lone CR is content. LF files keep
    the digests they had. With an approved registry, a source whose
    locator and subject an entry covers, inert entries included, and whose
    `json_path` selector reads a field the entry does not declare
    structured is stamped `untrusted` (`registry.unstructured_field`): it
    rests on the free text of a registered source, such as an issue
    comment. The rule only lowers; a record stored above it is withheld
    with the usual stored-above reason. When a read withholds a record or
    resolves pointer text below its class because `sources.yaml` no longer
    matches the approved digest, the reason says `registry approval does
    not match sources.yaml` (in `get`, `why` and resolved recall text, as
    `class_reason` in JSON), never a silent `untrusted`.

## Slice C choices

71. **No model calls.** `curate --plan` prints the prompt the kernel issues
    (`src/tendmemory/curators/NAME.md`), its SHA-256, and the kernel's
    selection with what it read. A runtime runs its own model on that and
    hands the result back with `curate --proposals FILE`, which goes through
    the same gate as the kernel's own findings. `--model` records the model
    the runtime reports as `{"name", "reported_by": "runtime", "verified":
    false}` in the pass receipt (`kind: pass`), with the curator, the prompt
    path and digest, and the runtime.
72. **Selection and budgets.** Priority: a record queued as source-changed,
    then consequence, volatility, a review date that has arrived, an
    invalidation date that has arrived, and time since last verified; the
    type is not an input. Config `curation` holds per-pass caps (`records`
    40, `source_reads` 60, `proposals` 20, `tokens` 20000). A pass stops at the first record that does not fit
    a cap and lists the rest as not reached; it never skips ahead to a
    cheaper one. Tokens are estimated as a quarter of the JSON length of
    what the pass hands a model. Proposals over the cap are kept in the
    run's rejected list with the reason. The gate's evidence reads count
    against `source_reads` too (`gate.PassReads`, issue 73). A pass reads each
    local file once, under any spelling of its name, so one the selection
    read costs nothing more and the gate sees the same text. A proposal
    whose evidence and pointer need more reads than are left is rejected
    before any of them is read. What the gate has left is
    the budget less the files read so far, so two memories that rest on one
    file use one read, though the selection counts two against its own
    allowance. A flag due a recheck stays ahead of the budget (choice 87);
    once the files read reach the budget, the gate reads no new file. The receipt's `counts.reads` is the files
    read for the selection's sources and the evidence. For `contradiction`
    and `pattern`, whose selection reads no source, it leaves out a
    registered source that is read again only to judge whether a memory is
    eligible, as any read does: counting those could leave the gate no
    reads in a store with many. `inputs.json` keeps the selection's own number, which counts each
    source of a selected record. Raising a cap loosens protection and needs a person, like any loosening. So does a
    one-pass `--budget` above `curation.tokens` (`curate` and `curate
    --plan` take `--confirm-as-person` for it). Curators never select a
    sensitive record: every pool leaves it out (`rot` and `lint` read
    only non-sensitive active records, and `contradiction` drops the
    hydrated sensitive records eligibility returns), so neither its text
    nor its stub's digest reaches a plan or a committed `inputs.json`. A
    plan's rechecks never name one either, and it is never forced; a
    person resolves a flag that binds one. Any other record a recheck
    binds is shown and forced as before.
    Every stored document of a run is checked once, where the run is
    loaded (`load_run`), against one closed table in `proposals.py`:
    `proposals.json` (its items, the gate's rejected list and the
    `rechecks`), and every decision record (each accepted entry, its
    item and resolution, the rejected and acknowledged ids, the
    statements). The loader reads no receipt: apply takes the review
    digests already applied from the receipts the kernel audit counts
    (choice 66), so a receipt committed or edited by hand neither refuses
    a run nor blocks an apply. Per kind of item (an item in
    a run, an accepted item, a person's resolution) and per
    action, the table lists the keys an item must have and may have, and
    each key's type and form: a number is never a bool, a record id passes
    `valid_id` and `unsafe_id`, a digest is 64 hex characters, evidence has
    a ref. It also holds the rules between fields: `bound` is exactly the
    records an item is about (a flag's target then cites), an entry's item has the entry's id, a
    resolution names its flag, and an item that carries a person's
    statement has that statement, word for word, in the record. A key the
    table does not list, a required key missing, or a wrong value makes
    the document malformed, and so does any failure while checking, a
    parse that recurses too deep included. The gate's shape check (choice
    88) is not reused here: it checks a proposal as a curator sends it, so
    it requires no key, refuses the `unverified` mark the kernel adds to
    evidence, and knows nothing of the fields the kernel adds. A selector
    and a pointer are any JSON object here; the gate checks both at apply
    before anything reads them. A run with anything malformed is refused
    whole and nothing of it is read: `review RUN` prints one line, a
    decision is refused before anything is written, apply is refused with
    no receipt, and curation treats the run as absent (no open flags, no
    rechecks from it) while `doctor` names it. Other
    runs are unaffected. A receipt that does not parse names no run and is
    skipped, as the receipt audit skips it, and a rejection-log line that
    is not a rejection entry is skipped. `migrate` keeps its own batches
    in `proposals/` and reads them itself: these readers take only runs of
    the curators and of `retract`.
73. **What the kernel's curators do.** `rot` compares each selected record's
    checkable spans: a changed span becomes a flag carrying the fresh read,
    a selector that no longer matches becomes a flag citing the record, and
    a record whose every source read back unchanged is listed as renewable
    for `tendmem renew`. A pass never writes a record. `lint` turns the
    store's lint findings about active records into flags about the store
    (a duplicate subject cites every record that shares it). A flag
    identical to one still open is not raised again.
74. **`contradiction`.** Runs only with `extra-curators` on and
    `curators.contradiction` on; turning the curator on turns the module on
    with a note, and the module cannot go off while a curator is on.
    Anything but a flag citing exactly two active records, each bound by
    its digest, is rejected at curate; a flag with no citations, or
    evidence and no citations, is refused.
    `pattern` and `lineage` follow the same rule, each with its own
    toggle, all three off in every preset. `lineage` only flags a child and
    one direct parent by citation. `pattern` only proposes `add`
    (choice 106).
75. **Gate.** Every proposal is checked at curate and again in full at
    apply: shape and known fields (choice 88), credential shapes, an active
    non-sensitive target, `base_sha256` equal to the target's file now
    (check 6), targets inside the pass's selection, per-action parameters,
    and evidence. A `review:` reference, a locator inside any store, or a
    span matching content held in the store's git objects is memory
    content and is rejected (check 2). So is a file holding `why` or
    `history` output (it carries the not-evidence notice), even in part
    (DESIGN test 28). Evidence the kernel cannot read or select at curate
    is kept, marked unverified, and turns the whole item into a flag: no
    change reaches review resting on a source the kernel could not check.
    A quote or digest that differs from the span now is rejected at curate.
    At apply every evidence item must carry the digest that was reviewed;
    one with none is refused, and one whose source is gone, unreadable, no
    longer selects, or selects a different span returns the item as stale
    with the new read (check 3); the item stays decided (choice 78). A
    successor or an amended record takes only sources whose reviewed
    digest matched. The kernel stamps class, digest and time; the
    curator's are ignored.
76. **Checks 4 and 5 apply to every belief change.** With `authority` on, a
    supersede, repoint or retract resting on evidence that does not outrank
    the target (or come from its authority holder) is turned into a flag
    naming the action it was (`downgraded_from`), at curate. At apply the
    same result refuses the item. A person can still resolve the flag with
    a change of their own resting on their statement (choice 79). Safer reading:
    DESIGN names check 5 for supersede; applying it to every belief change
    keeps an agent's report from retracting a record of equal standing.
    Both the target's class and the evidence's come from the Stage 2
    verifier (choice 91), so a curator's evidence outranks a record only
    when the kernel verifies it now; anything else reaches apply only
    through a person's resolution of the flag.
77. **A person decides every review item.** `review --accept/--reject/
    --acknowledge/--resolve` needs `--confirm-as-person` and the same
    person check as `config confirm` (`require_person`, phrase = the run
    id), in every preset. DESIGN lets tier 1 go to a person or a model
    reviewer; `model-reviewers` is not built, so nothing else can decide.
    The tier is still computed from policy and shown.
78. **Decision records.** `proposals/RUN/decisions/SEQ.json` holds who, when,
    each accepted item exactly as shown with its digest, the rejected and
    acknowledged ids, and statements. `apply --confirm` takes that file's
    SHA-256. Apply refuses an item whose digest does not match, whose
    payload is not what the run proposed (or a person's resolution of that
    flag), and a decision record already applied. It runs under the store lock, so two applies cannot
    interleave, rolls back every write if the commit fails, and writes an
    `apply` receipt even when nothing applied. Receipts, and the record
    files apply writes, go to a temporary file in the same directory,
    fsynced, then `os.replace` (`recordfile.replace_file`, the same name
    and signature as the export-restore lane's helper); a receipt's path is
    on the rollback list before any bytes reach the disk, so a failed write
    leaves neither a partial receipt nor a stray file. An item it returns stale or
    refuses stays decided: only a person's decision changes review state,
    and nothing an apply writes reopens an item (the scope cut after choice
    93). The way forward is a new proposal, or a new pass that raises the
    flag again.
    Apply trusts any decision record whose digest the caller names: the
    person check is at `review`, and a hand-written decision record with a
    matching digest is not detected (a known limit until signed decisions).
    Two more limits follow from decision records and receipts being
    unsigned files. An apply receipt edited by hand after an apply returned
    items stale or refused no longer counts, so the same decision can apply
    again once the evidence matches what was reviewed. A hand-written,
    shape-valid decision record that marks a flag acknowledged drops that
    flag's recall label on read, with no review call and no digest named.
    Signed decisions or the database backend (0.5) are the real fix.
79. **A person's statement.** Items that need one (a retract with no other
    evidence, every confirm, every flag resolution) get the reviewer's
    statement as a source, `review:RUN/SEQ#ITEM`, added by the review step
    and checked at apply against the decision record. The statement is
    required and is the person's own words (`--statement ITEM=TEXT`); none
    is ever generated (choice 86). A flag's resolution never inherits the records it cites as
    evidence. A person resolving a flag is not limited to what the curator
    proposed: `--resolve ITEM=retract:never_true`,
    `retract:withdrawn`, `confirm` or `supersede` (with `--successor
    ITEM=CLAIM`), each optionally `@ID` of the flag's target or a record it
    cites. A resolution rests on the person's statement, binds the named
    record's digest at review, and passes the full gate at apply as a
    person-originated change; a supersede's successor takes the statement
    as its one source, with the statement's span digest.
80. **Review dates (DESIGN section 4).** `renew` moves `next_review` only.
    An applied confirm moves `next_review` to today plus the interval, and
    writes `last_verified` with `basis: live` only from a source the kernel
    recomputes as top class, which no statement is in this version (choice
    55).
    A supersede's successor gets its own `recorded_at`, `valid_from` (the
    proposal's, else its stated end, else today), and `next_review`, and
    `last_verified` only when a source the kernel recomputes as top class
    backs it (choice 86); it never copies the old record's. The superseded record keeps
    every field, gains `status`, `valid_to` and `superseded_by`, and moves
    to `history/`. Its `valid_to` is the proposal's, else its own, else the
    successor's `valid_from`. The gate, and apply again, refuse a successor
    that starts before the old record's `valid_from` or before its end:
    two records of one subject and scope are never valid at one instant.
    Merge supersedes one record by the survivor without a successor. The
    survivor must be inside the pass's selection and bound by
    `survivor_sha256`, which apply checks again.
81. **Retract.** `tendmem retract` writes a one-item run (receipt kind
    `proposal`); review and apply follow. The retired record has no
    `valid_to` or `superseded_by`; `retraction.evidence` holds what the
    kernel read plus the reviewer's statement. Capture, and any successor,
    refuses a claim equal to a retracted record's after `textsafe.fold`:
    zero-width and bidirectional format characters removed (textsafe's own
    class), NFKC, case folded, whitespace collapsed (DESIGN test 2).
82. **What apply writes in this version.** confirm, amend (adds sources or
    repairs a selector on the same locator; never the claim), supersede,
    repoint, merge, retract, down_weight, and `add` from the `pattern`
    curator only (choice 106).
    Supersede of a `procedural` record is refused (its successor would need
    a confirmation only a person can give).
83. **Rejections.** `rejections.jsonl` holds the run, item id, action,
    target and evidence digests: no text. A proposal with the same action
    and target whose evidence digests are all already in a rejection is
    refused at curate (check 7).
84. **`open flag`.** Computed at recall from `proposals/` and the decision
    records, which are tracked, so rebuilding `.derived/` cannot change it.
    A flag shows only when the caller can read, now, every record it cites
    (sources carry no access rules on files in this version). With
    `authority` on, a flag whose evidence ranks below its target reads
    `lower-authority claim pending review`, otherwise `open flag`; local
    evidence counts as `agent_report` at most (choice 19) and anything else
    as `untrusted`. With `authority` off every flag reads
    `claim pending review`. The flag's own text never reaches a frame. A
    closed stale flag (choice 87) shows nothing; one that needs a recheck
    keeps its label.
85. **No flag-only mode (round 20 scope cut).** DESIGN section 12's
    accepted-proposal rate and flag-only mode are not built; see the
    round 20 entry after choice 93. `budget` shows the caps.
86. **No generated statements, and no stamp above its recomputed class.**
    Every item held for a person, and every flag resolution, needs an
    explicit `--statement` in the person's own words; review refuses
    without one. A supersede resting on a statement (a resolution, or a
    held supersede) also needs its successor's claim verbatim in the
    statement (whitespace aside, as `authority.stamp_source` matches), or
    `--confirm-successor ITEM`, which the decision record keeps. Two
    classes are kept apart. At apply the gate gives the statement the
    class the kernel verifies then: a principal quote, bound to a decision
    record the person confirmed, supporting the claim verbatim or
    confirmed (`stamp_source` with `principal_quote`); a retract's or a
    confirm's statement supports the record the person named by id. That
    class counts toward checks 4 and 5. Every stamp written from the
    statement (the review source in the decision record, a successor's
    source, a retraction's evidence, `last_verified`) carries what the
    kernel recomputes for a stored source on every read (`read_class`),
    and the gate refuses a review source stamped otherwise. A stored
    statement reads as `agent_report` at most (choice 19), so a statement
    never writes `last_verified`: an applied confirm resting on a statement
    moves `next_review` only, which DESIGN test 3 allows a person to do,
    and the decision record and receipt keep who checked it.
87. **Stale flags and rechecks.** When a flag is written, the kernel binds
    the material digest of its target and of every record it cites: claim,
    status, validity window and supersession (`proposals.MATERIAL_KEYS`).
    Metadata such as review dates is not material, so moving `next_review`
    leaves a flag open. A flag whose bound records changed in substance is
    stale. If any of them is no longer active (superseded, retracted), the
    flag is closed: review refuses to resolve it, apply returns a
    resolution of it as stale, and it no longer shows as an open flag. If
    every one is still active, the flag needs a recheck instead. It keeps
    its recall label, review refuses to resolve it (a person may still
    acknowledge it), and the next pass of the curator that raised it
    selects its records ahead of the budget, using at most half the record
    cap (at least one record); the rest of the cap goes to ordinary
    selection, so rechecks cannot crowd it out; a record of a recheck that
    does not fit is held out of that pass. That pass may re-raise the
    flag (a new flag naming all of them) or propose a change to one of
    them, and records which in `proposals.json` and the receipt
    (`re-raised`, `proposed`, or `pending` when it did neither). None of
    these settles anything: the old flag stays for a person (the scope cuts
    after choice 93). Each record is read once for a selection: its
    material digest and `base_sha256` come from the same record object and
    file text the plan shows, never from a second read. After two forced
    passes, it is `recheck_escalated`: no pass is forced to select
    it again and it uses no curation budget, the label stays, doctor lists
    it, and a person resolves or acknowledges it in review against the
    records as they are now. Flags written before material binding fall
    back to the file digests.
88. **Proposal shape.** Before any field is used, every field must have its
    type (`gate.FIELD_TYPES`), null is refused (leave the field out), text
    fields hold 1 to 2,000 characters, citations are `{id, sha256}` text
    pairs, a successor's `id` and `mode` are checked for type, and a pointer
    successor's block passes the capture-time pointer check at the gate.
    This runs first, before the selection check, any digest or any record
    lookup, and covers every nested element of `cites`, `evidence` and
    `successor`. A malformed proposal is refused on its own with its
    reason, and the rest of the pass runs. So is one whose locator the filesystem refuses
    (Windows raises on a path that is too long). At apply, an item whose
    writes cannot be planned is refused on its own and the rest of the
    review applies. The rule that a successor's claim is verbatim in the
    statement or confirmed is checked at apply in every profile, not only
    through checks 4 and 5.
89. **Exit status.** `curate` and `apply` exit 0 only when nothing was
    refused or stale. They exit 3 when some items went through and some did
    not, and 1 when none went through. For `curate`, refused proposals and
    rechecks left pending count against it. `--json` output carries
    `counts` with `refused` and `stale`, plus `kept` and `rechecks_pending`
    for `curate` and `applied` for `apply`.
90. **Curation reads and restore.** Every curate and review read takes the
    same guard as `Store.load` (choice 50): `curate --plan` and the
    selection behind it, `review RUN`, the
    apply planner (`plan_writes`), and the flag readers in `proposals`
    (`open_flags`, `open_flag_labels`, `needs_recheck`,
    `escalated_rechecks`) refuse while a restore is unfinished and when the
    restore epoch moved during the read. `curate`, `review` decisions,
    `apply` and `retract` start the guard under the store lock, read
    everything inside it (retract reads its target there), and check the
    epoch again before their first write. `doctor` still runs mid-restore:
    it reports the unfinished restore and skips the escalated-recheck and
    refused-run lists.
    Every record file curation, the gate and review open goes through
    `proposals.record_file` (the curator pool through `plain_file`): renewal's
    link check, so a record file is read only when it is a regular file
    and no directory on the way from the store's root, `records/`
    included, is a symlink or a junction. Anything else reads as no record.
    The per-record helpers (`record_digest`, `material_digest`,
    `flag_stale`, `flag_state` and the recheck bookkeeping) carry no guard
    of their own; every caller in the package runs them inside one.
    Rechecks a pass forces come from the snapshot the pass already took
    (the eligible records for `contradiction`, the active ones for `rot`),
    so a record the read path withholds never enters a plan through a
    recheck. The pool is read once, and the recheck bookkeeping
    (`needs_recheck`, `flag_state`, `flag_stale`) takes the pool's records
    and digests instead of opening them again. A record outside the pool
    (one a flag binds that the pass did not select, such as an expired
    record or an extra the contradiction scan names) is read when needed.
    `curate` and `retract` also check the capture-off switch first
    (`session.require_capture_on`, as `capture` does), so a session or
    store that turned capture off writes no curator run. `curate --plan`
    and `curate` read offline, as `lint` does (choice 101): every read in
    the pass, the verifier's and the gate's included, goes through one root
    with no remote reader, so a remote source reads as not requested and
    the `rot` curator neither flags nor renews it.
91. **The gate verifies authority as reads do.** The gate takes the target's
    class from `effective_class` with the Stage 2 verifier
    (`Store._authority`), never with the module flag alone, so a verified
    `system_of_record` fact keeps its class and a person's statement cannot
    outrank it. Evidence is stamped by the same verifier: a registered span
    read now, with its quote, is `system_of_record`; anything else is
    `agent_report` at most. Its claim is the one the evidence would
    support: a successor's for a supersede or repoint, else the record's.
    Nothing outranks a `system_of_record` target, so check 5 never passes
    for one. The correction still runs on a fresh read: when the registered
    span changes, the verifier recomputes the target below
    `system_of_record` (choice 57), and the new span, verified now, is the
    source that outranks it. A retract of such a fact has no qualifying
    evidence (a fresh read never holds the claim it retracts), so it is
    superseded instead.
92. **Slice C receipts count under the kernel commit rule (choice 66).**
    `curate`, `retract` and `apply` are kernel commit subjects, each
    receipt with a tight scope: a `pass` receipt only its run's
    `inputs.json` and `proposals.json`, a `proposal` receipt only its
    run's `proposals.json`, an `apply` receipt only the record files it
    names. Any other file in the commit makes the receipt count for
    nothing. Each Slice C kind is listed in `RECEIPT_KINDS` beside the
    operation that writes it (`curate`: pass, `retract`: proposal,
    `apply`: apply and witness). A receipt goes on a caller's rollback
    list only once the kernel created it, so a file already at that name
    is never removed. Apply reads only the apply receipts the audit
    counts, so a receipt committed or edited by hand neither blocks an
    apply nor refuses the run; the audit is a tripwire, not a seal
    (SECURITY.md). An
    apply that writes a new record resting on a registered span read live
    commits the same witness receipt capture writes (choice 57), so a later
    change to that span serves the successor labelled `source changed`
    (DESIGN test 23) instead of withholding it.
93. **No sensitive record in a receipt.** When apply reports an item stale,
    each record it bound is listed with its digest now, except a sensitive
    record (or one that cannot be parsed), which is left out: no digest
    and none of its text.

N+1 (slice C). **Scope cut: review state changes only when a person
    acts.** Three features let stored bookkeeping change review state, and
    each kept growing its own parsing and its own edge cases across review
    rounds, so they were removed rather than fixed in place (owner's
    decision). Gone: resolving a flag the gate downgraded to the proposal
    it was (`--resolve ITEM=original`, the flag's stored `original`, and
    the comparison apply made against it); a forced pass that re-raises a
    flag or proposes a change closing the old flag on its own; and an apply
    receipt's `stale` and `refused` lists reopening an accepted item. What
    is left: a person accepts, rejects, acknowledges, or resolves a flag
    with a retract, supersede or confirm of their own, resting on their
    statement; a downgraded flag keeps `downgraded_from`, which review
    shows and the rejection log keys on (check 7). Rechecks are still
    recorded, and every forced pass counts toward escalation, so a curator that keeps proposing cannot keep
    a flag forced for ever. An item an apply returned stale or refused
    stays decided, so a resolved flag in that state loses its label with
    nothing written; the way back is a new pass that raises it again. A
    stored `original` or an `original` resolution makes a run malformed
    (choice 72).

N+2 (slice C, round 20). **Scope cut: no flag-only mode and no curator
    report that settles a flag.** Two more features let stored data change
    review state without a person, and were removed rather than fixed
    (owner's decision). Flag-only mode went whole: the accepted-proposal
    rate (`measure`, `pass_stats`), the `flag-only-on` and
    `flag-only-reset` receipts and their subject binding, `budget
    --reset-flag-only`, `curation.accept_floor`, and the gate turning
    changes into flags; the rate read `proposals.json` as it stands, so
    planted items could switch the mode on. A config saved before the cut
    may still hold `accept_floor`: the shape check accepts and ignores it
    (round 21), and the budget in force keeps each stored cap that is a
    whole number of at least 1, using a default only for a missing or
    invalid one. The `conflict_gone` report went
    whole too, not kept as an informational item, since that leaves less
    code: `curate --conflict-gone` and `--plan-id`, the item kind, the
    `gone-for-review` recheck outcome, the plan id, and the acceptance that
    closed a flag, which matched by item id against the current
    `proposals.json`. A stored `conflict_gone` item or `gone-for-review`
    outcome makes a run malformed (choice 72). A stale flag is now settled
    only by a person: acknowledged at any time, or resolved once its
    recheck escalates or while it is still open. DESIGN section 12's
    measure stays in the spec, unbuilt here.

## Stage 3 choices (lane s3)

Numbered after slice C's 71 to 93.

94. **(lane s3) Where the network is reachable.** A `Store` has no remote
    reader unless one is wired in process (`Store.remote`). The CLI entry
    point wires the live GitHub reader; tests and the eval wire recorded
    results (`remote.recorded(dir)`). No environment variable, flag or
    config key points a reader at another host or a directory of
    recordings, because a reader that can be redirected lets an agent forge
    a system of record; in-process code can already write store files
    (SECURITY.md), so in-process wiring adds no power. The one environment
    switch, `TENDMEM_REMOTE_OFFLINE`, only takes reads away: every live read
    fails as no network. The test suite sets it for every process it starts
    and fails any in-process attempt to open a connection, so CI never
    calls GitHub. With the `remote-readers` module off, or with no reader
    wired, a remote source is unreadable, with that reason.
95. **(lane s3) Credentials go only where a person approved.** Any
    well-formed GitHub locator may be read (an untrusted pointer to a public
    issue is useful), but the token is sent only when an approved registry
    entry names the locator for the subject of the record the read is for:
    its subject prefix covers that subject and its ref matches with each
    `{N}` bound to the subject's segment. A read made for no record (no
    subject) is anonymous, as is every other read, so it reaches public data
    only. The token comes from `TENDMEM_GITHUB_TOKEN`, `GITHUB_TOKEN` or
    `GH_TOKEN` at each request, is sent only to api.github.com as an
    unredirected header, and no redirect is followed (urllib would otherwise
    copy it to the new host). The connection uses no proxy (urllib's default
    takes proxies from the environment and the platform) and a TLS context
    with certificate and host checks and no key log, built directly rather
    than by the default, which writes session keys to `$SSLKEYLOGFILE`; a
    context that cannot be built is the no-network failure. Requests are GET only; reading needs
    no write scope.
96. **(lane s3) Failure reasons are a fixed vocabulary.** No network, a
    redirect, 401, 403, a rate limit (403 with the limit spent, or 429),
    404, an unexpected status, an oversized or malformed response, an issue
    number that names a pull request, and more comments than ten pages of
    100. No reason carries an exception's text, a response body or a header
    value, so a token or an injected message never reaches output, errors,
    receipts or `.derived/`. A test sweeps every output and file for a
    sentinel token across the failure statuses.
97. **(lane s3) The reader result is the contract.** An issue reads as
    `{number, title, state, labels, assignees, closed_at, body, comments}`
    (labels as names, assignees as logins, comments as `{author,
    created_at, body}` in order); a pull request as `{number, title, state,
    merged, merged_at, base, head}` (branch names); a blob as the file's
    text at the ref. A blob's contents response, asked for in the object
    media type (the default type refuses a file over 1 MB), names the
    entry's type, path, size and blob sha at the ref: an entry that is not a
    regular file at exactly that path (a symlink, which the API answers
    under its target's path, a submodule or a directory) is unreadable.
    Its bytes are then fetched raw by that sha, so they are the same
    revision; the size cap applies to those bytes, which must be the size
    the metadata gave. Results render as JSON with two-space indentation, in
    that key order, non-ASCII kept. The eval fixtures' recorded files are
    this shape, and `tests/data/github-api` holds raw API responses that a
    test normalizes to the same result. A blob's REF is one segment (a
    commit, a tag, or a branch name without `/`), so the path that follows
    is never ambiguous. An issue's comment count must equal the comments
    read, or the read fails: the thread is not the one the issue describes.
98. **(lane s3) Structured fields: the registry's call, within the
    reader's.** The issue reader declares `number, title, state, labels,
    assignees, closed_at`; the pull request reader `number, title, state,
    merged, merged_at, base, head`. A registry entry's `structured` keeps
    only declared fields; a field it names that the reader does not declare
    (`body`, `comments`) is dropped at parse, stays `untrusted`, and is
    listed by `registry`, `lint` and `doctor`. A blob is a file: the
    registry names its fields as for a local file. Content a remote reader
    fetches is external content, stamped `untrusted` like a URL, unless an
    approved entry covers the locator for the record's subject and the
    selector reads only fields it declares structured (a `json_path` to one
    such field, or `table_row` columns all structured). That test reads
    nothing, so an outage never lowers such a source to `untrusted`; it
    is capped as choice 100 says. An unregistered issue, or a `regex` or
    `whole` selector over a registered one, is `untrusted`, so it never
    reaches recall's main section.
99. **(lane s3) Remote registry refs and templates.** A GitHub ref may
    template whole segments after the repository: `{N}` must equal the
    subject's Nth segment (counted from 1, as in choice 55) exactly, and
    `{name}` matches any value the locator grammar allows there (so
    `github:example-org/infra/issues/{issue}` covers every issue in that
    repository for its subject prefix). A remote entry carries no `select`;
    it names fields with `structured`. A malformed remote ref is inert with
    the reason.
100. **(lane s3) A witnessed remote span whose read fails is served, capped.**
    Choices 56 to 58 re-read a `system_of_record` source on every read,
    unbudgeted. For a remote source that is a fetch per read, and a
    network failure would otherwise withhold every GitHub-backed record,
    while DESIGN test 23 says a failed read never blocks recall. So a
    record whose one obstacle to its stored class is a witnessed remote
    span the reader could not read now is returned at the class the read
    recomputes, labelled `stored system_of_record; source unreadable`, as a
    changed span is (choice 57). It is never served above the recomputed
    class. A local file that cannot be read still withholds. A read that
    succeeds and does not give back a remote source's stored quote and
    digest is not an outage: the value is unverified, so the source is
    `untrusted`, and the record is served at that class labelled `source
    changed` when it is a valid record there (withheld otherwise, as choice
    57 says). A recall shares one source root across its eligibility
    checks, read states and pointer resolution (`Store.shared_reads`), and
    a root fetches each locator once: whether credentials go with it is
    decided at its first read through that root, and every later read gets
    that one result, so every part of the recall sees the same snapshot. A
    result read with credentials (a token actually attached, as the
    transport reports, not merely allowed) is shown only to a subject they
    are approved for; any other subject gets a fixed unreadable reason, never
    that content. An anonymous result is shared. (Amended 2026-12-18, lane
    gl N+6: a failed read made with credentials not allowed, for a subject
    no approved entry names, never decides for a later subject they are
    approved for; that subject reads again, once, with them allowed, and
    its result is the one kept. A read made with credentials allowed is
    never repeated, whether it succeeded or failed and whether or not a
    token was configured or sent, so an outage costs at most two fetches
    per locator (one anonymous, one with credentials allowed). A successful read is still the one result.)
101. **(lane s3) Git paths never fetch.** `impact` and `check --since`
    compare local spans between commits; a remote source is in no diff, so
    they skip it, and a record that also rests on a remote source gets no
    last check recorded from them. `check` with no ref reads remote sources
    only with `--remote` (DESIGN section 5); without it they are
    `unverifiable` at that check. Remote reads draw on the recall read
    budget like local ones. `lint` never fetches: every read it makes,
    the record checks and the hot set's included, goes through a source
    root with no remote reader.
102. **(lane s3) Remote pointer capture.** A pointer to a GitHub target the
    kernel can read now is checked like a local one (exactly one match, no
    restated value). One it cannot read now (module off, no reader wired,
    offline) is accepted with a warning naming the reason, as a pointer
    with no reader was before. For a sensitive capture both pointer
    warnings name the field and reason only, never the locator's digest.
103. **(lane s3) The `ci` module.** `tendmem ci report --base REF` is
    `impact --ci` as markdown with a proposal column (ids, read states,
    counts; no claim text, locator or quote) and its exit codes; with no
    base it exits 2. `tendmem ci install-hook` writes `pre-push` into the
    source repository's hooks directory (never the store's), refusing,
    unless `--force`, an existing hook (a dangling link included) that does
    not start with exactly the header it writes. It refuses a link or a
    non-regular file there even with `--force`, and writes a fresh file it
    renames over the old hook. `ci report --out` refuses
    a link or a non-regular file and writes a fresh file it renames into
    place. The hook compares, per pushed
    ref, the remote's commit with the pushed one; for a new ref, the single
    boundary commit of the pushed history against the remote-tracking refs
    (none or several: nothing to compare); a delete passes. It runs
    `check --since` for the ref at `HEAD`. Lines that are not four fields
    with hex commit ids are ignored. The GitHub Action is a composite action
    in `ci/github-action/` (docs/CI.md): inputs reach its script only
    through environment variables, it needs no secret and no write
    permission, and it posts no comment. The report goes to a fresh file
    under `$RUNNER_TEMP` (never a path in the checkout, which the pull
    request controls), and only a report tendmem wrote in that run (exit 0,
    1 or 2, file not empty) reaches the job summary and the `report-file`
    output; an output value holding a control character is refused. The
    install and the report run from `$RUNNER_TEMP` with `python -I`, so no
    module in the checkout can run in place of pip or tendmemory, and the
    documented checkouts set `persist-credentials: false`. No proposal exists before the
    curator and apply path, so every affected record counts toward exit 1.
104. **(lane s3) The `context-drift` integration.** The checker is external
    (`ssot_check.py`), found with `--checker` or `TENDMEM_CONTEXT_DRIFT`,
    run as an argument list with no shell and with only named environment
    variables (`PATH`, `HOME`, `USERPROFILE`, `SYSTEMROOT`, `TEMP`, `TMP`,
    `TMPDIR`, `LANG`, `LC_*`), its standard error discarded and at most 8 MiB
    of its standard output read (more is refused unparsed, the same cap as a
    report file). Its JSON is untrusted input: every value is type-checked,
    and a malformed entry names no file.
    `tendmem drift sources` prints a `sources.yaml` entry per canonical
    (subject prefix `ssot/<fact name>`, the file, a `regex` or `json_path`
    selector, `structured: []`, which pins the span as choice 56 allows) and
    never writes `sources.yaml`: the registry is approved by digest, so
    appending would unapprove it, and adding an entry is tier 2. Canonicals
    it cannot read the same way are listed with the reason: a key path
    ending in `#`, a pattern outside the kernel's regex subset, a canonical
    in another repository, a file that is not a local locator, or no single
    match now. `tendmem drift events --report FILE` marks the active
    records with a source in the file of a fact whose status is
    `canonical_moved` or `drifted` (and in a drifted copy's file, when its `cross_repo` is `false` or absent), writes
    the marks to `.derived/queue/context-drift.json` (through a fresh
    temporary file and a rename, refused when the queue's directory
    resolves outside the store), and exits 1 when it
    marks any; no record changes. `tendmem drift budget` runs the checker's
    `budget --json` over the source root. With the module on, `tendmem lint`
    runs the checker's `check --json` over the source root and prints its
    findings as `context-drift:` lines. The module depends on
    `source-registry`, as the catalogue says.
105. **(lane s3) Fixture correction.** The release-blocker registry's issue
    and pull request entries templated `{2}`, which under choice 55's
    counting is `infra` in `project/infra/issues/412/title`. They now say
    `{4}`, the segment holding the number (eval/README.md, Fixture
    corrections).
106. **The `pattern` curator and `add`.** `pattern` runs only with
    `extra-curators` and `curators.pattern` on, apart from `contradiction`
    and `lineage`. Its plan lists each eligible, non-sensitive record's id,
    subject, type and claim inside the pass budget and reads no source,
    leaving out any record with an `access.readers` list (restricted or
    empty) or, with access-inheritance on, one the kernel's default-read
    check (`access.read_problem`) withholds, since the runtime is not
    among its readers. When the store's
    profile requires a reader list on every record (strict), `curate
    pattern` and `--plan` are refused before selection: no add could pass
    there, so a pass could only disclose claims. Its
    only action is `add`, and no other curator may propose one; a run of
    any other curator holding an add, or a pattern run holding anything
    else, is refused whole by the shape table (choice 72). An add carries
    a `record` of `subject`, `claim` and optional `type` (`semantic` only:
    an episodic record needs an event stage, and a recurring correction is
    a standing fact), `reasoning` and evidence; the kernel sets `target`
    to a fresh id and `base_sha256` to the digest of the canonical record
    payload, which binds what a person reviews. The gate refuses an add
    unless it rests on at least two spans the kernel reads and selects now,
    in at least two distinct files, judged by file identity (device and
    inode), so two names for one file count once and several items may
    share a file; the same text in two files counts twice, the same text
    at two places in one file is two spans of one file, and the same span
    (file identity, selector and digest) given twice within one add is
    refused; evidence it
    cannot read is refused rather than flagged, since a flag needs an
    existing record. Checks 2, 3 and 7 apply as to any proposal; checks 4
    and 5 compare evidence with an existing record and do not. It also
    refuses a subject an active or sensitive record holds, a retracted
    claim, a claim an erase blocked from recapture, personal-data shapes in
    any string the proposal keeps, `reasoning` and selectors included
    (credential shapes are refused for every proposal), any `regex`
    selector at all (an add never becomes a sensitive record, and a
    pattern can spell an address through escapes such as `\x40` that no
    shape check reads, so the rule fails closed), any backslash in any
    string of a selector (a double-quoted `json_path` step decodes JSON
    escapes such as `\u0040`; heading and table-row text match exactly
    after trimming, with no decoding), and a record the store's profile would refuse: the
    strict profile's required reader list, which an add never sets
    (the curator is refused there up front). An add a person accepted holds its subject
    until a counted apply receipt records an outcome (as the review queue
    derives it). A pass tells the runtime why the store already covers an add
    only when the reason is a record the runtime may read. A sensitive or
    reader-restricted holder and an erased claim get one shared reason
    (`pattern.COVERED`, issue 74), so a guess does not say which it was.
    The refusal itself still says something does. The record an apply writes
    names the runtime of the pass that proposed it, not the one that applied
    it. After a stale or refused apply a later pass may propose it
    again from fresh spans; after an applied one the record and the holder
    check govern the subject, so a retracted record frees it. A pass
    verifies receipts only for a pattern run with an accepted add whose
    record is not on disk stamped with that run's id
    (`created_by.run_id`); a record at the id from anywhere else proves
    nothing, and the receipts decide. The kernel-assigned id avoids ids
    the store holds, ids open adds in earlier runs hold, and ids adds kept
    earlier in the pass hold. One pass keeps one add per subject, counted only among
    adds the pass keeps (one over the pass cap holds nothing, and a pattern
    pass gate-checks at most `curation.proposals` runtime proposals, kept
    or refused; every later one is refused as over the pass cap before the
    gate reads any of its spans, so a pass makes at most 2 x that many x
    `MAX_EVIDENCE` evidence checks, the factor 2 because a respelled ref
    is checked again under its canonical name), and a
    subject with an open add in an earlier run gets no second. A rejection of an add
    refuses any later add whose evidence it covers, or that shares a span
    with it and cites no file it did not (padding a replay with more spans
    from the same files is still a repeat), whatever the subject. An add
    sharing no span with it is new. The same span rule (check 7's, one
    shared helper) also refuses, whatever the subject, an add that repeats
    an open add in an earlier run, an add kept earlier in the pass, or an
    add that applied and whose record (stamped with that run's id) is
    still active, so one recurring correction is one change however its
    subject is worded. Curate compares an applied add in both directions,
    as apply does (issue 79), and an open add in one, so a person can still
    choose a wider add over an open narrower one. The applied adds come from the record read the open
    check already makes for each accepted add, so the rule reads no extra
    run or record; an applied add whose record was retracted, superseded
    or erased holds nothing, and a run refused whole holds nothing either.
    Rejections are compared at curate only, so a rejected twin never
    overrides a person's acceptance of the other, and a stale add rejected
    after its fresh replacement was curated does not stop the replacement.
    At apply the gate refuses an add when it and an add that already
    applied, whose record is still active, repeat each other by the same
    rule in either direction (one covers all of the other's spans, or they
    share a span and one cites no file the other does not), never
    comparing the item with itself. The relation is symmetric, so apply
    order does not matter: twins both accepted, or a failed add
    re-accepted after its replacement applied, write one record. Two adds
    can both be written only if they share no span, or each cites a file
    the other does not and neither covers all of the other's spans; adds
    are compared by spans, not claims. Apply
    reads that list once (`curate.applied_adds`: every pattern run, and the
    record of each accepted add in one, both reads apply already makes; no
    receipt walk) and adds each add it writes to it. Each kept evidence ref is rewritten to
    the resolved path under the source root with every part matched
    against its directory listing (an exact name, else the one name equal
    after NFC normalization and casefold; none or several keep the ref as
    given), because `Path.resolve` keeps the given spelling on POSIX. A case
    respelling then binds the rejection on Windows and macOS alike, and so
    does another Unicode spelling of an accent on macOS (issue 145). There an
    accent is stored as one character, because Git lists it so whatever the
    disk holds, and `impact` and `check --since` compare with Git's list
    (issue 184). Inode and device are
    never used: the rejection log is in git and they do not survive a
    clone. Hard links have no portable canonical name and count as new
    paths. A canonical name holding a personal-data or credential shape
    is not stored; the ref stays as given.
    Stored refs keep the spelling of their day, so before comparing, open,
    applied and rejected adds are put under their files' current names by
    the same rule (issue 78): renaming a file only by case or Unicode
    spelling does not make its passages new. The log holds digests only, so a rejected add's names come
    from its run, and only while the run's item still has the digests the
    log recorded. If the run is gone or was edited, the logged digests
    alone decide. On a case-sensitive file system where two current names
    differ only that way, neither is taken for the renamed file, so that
    rename does count as a new path.
    For an add, `rejections.jsonl` keeps the kernel-assigned id as its
    target, a digest of each span's canonical locator and text digest
    (no selector), and a digest of each cited locator. Accepted limits:
    (a) the same text at another place in the same file is the same
    passage, so the rejection covers it; (b) reaching the same text
    through another selector form is still a replay, since the text
    digest is unchanged; (c) a replay citing a narrower or wider span,
    which is different text, is a new suggestion the person sees again.
    The same text cited from new paths, copies or links included, is new
    evidence for a new review; the gate checks that two readable places exist, and
    the person reviewing judges whether the correction really recurs.
    A refused proposal's summary in `proposals.json`, for every curator,
    keeps the action only from the closed action set and the target only
    when it is a usable record id holding no personal-data or credential
    shape (a phone number can pass the id grammar); a gate reason holding a personal-data
    or credential shape is replaced by a fixed notice.
    Apply re-reads every span, checks the id is unused and the subject still
    free, and writes `records/ID.md`: the reviewed subject and claim,
    `mode: value`, the store's scope, the evidence as sources, one
    `source_changed` condition per file, a `slow`/`low` review date and the
    pass's run id, stamped by the kernel. Nothing else comes from the
    runtime. Terminal review (`review`, and `--format diff`) prints each
    add's selector and the span re-read now, only while its digest still
    matches, capped at 1200 characters with the cut marked; a whole-file,
    over-2000-character or credential-shaped span is withheld with its
    line count, as in the HTML viewer, and a changed span shows the
    failure instead. `review --follow-up` refuses an add explicitly: a
    record at its id afterwards was not written by it and is not its
    target. A stale or refused add cannot take a `review --follow-up`
    flag, which needs an existing target; run the curator again.

107. **A confirmed correction keeps its source's standing.** A curator's
    correction is usually a full sentence, which no register cell holds, so
    a successor resting on a registered row was stored `agent_report`
    although a person had approved its wording. Now, when a person accepts a
    `supersede`, or resolves a flag with its saved proposal (`--resolve
    ITEM=original`), and gives `--confirm-successor ITEM`, apply does for
    the successor what `attest` does for a record (choice 60): it writes the
    `confirmation` and an `attest` receipt binding the record id, the
    claim's SHA-256 and the same `by` and `at`, in the apply commit, so
    RECEIPT_KINDS lets an apply commit carry that kind; it counts there only
    for a record that commit added, and never with a session statement. It
    does so only when every source then recomputes to `system_of_record`: a
    registered span, read again at apply, holding the span and quote the
    person reviewed. An unregistered or unread source, or a registry nobody
    approved, leaves the successor as it was before this choice, with no
    confirmation. A claim that every source already carries verbatim in a
    structured field needs none and gets none. Only the explicit flag
    counts. A claim that merely appears in the statement confirms nothing
    here, since the words around it may doubt it. The person check shows the
    subject, the claim, and each source with its selector and quote, a table
    row's values under their column names, all from one read that still
    matches what the gate read. Only when every source has a saved quote and
    was shown that way and the memory is the one the proposal names, does
    the decision record hold `confirms_source`, the digest of what was
    shown; otherwise the flag confirms the wording and raises nothing. A
    decision made before this choice holds only `confirms_successor` and
    keeps its old effect. The flag without a statement is refused, where it
    used to be dropped silently. A `supersede` resolution in the person's
    own words still rests on the statement alone. The receipt binds the text
    apply planned, never a file read back, and a file that differs from the
    plan stops the apply. After the receipts are written, apply recomputes
    each such record through the verifier every read uses, and a class or
    source that differs from what it stored rolls the whole apply back.
    Because the confirmation raises a class, apply first requires that the
    decision record came from `tendmem review`: one commit added it with
    these bytes, with that command's subject and this file's digest in its
    message, touching only a review's own files, and nothing changed it
    since. This is the tripwire of choice 66, not a seal: a process with
    file access can still make such a commit. As with `attest`, the receipt
    binds the claim and not the sources, so sources edited by hand to
    another registered span for the same subject keep the confirmation.
    Apply shows itself the sources again: one that would read differently
    now, a column renamed over the same row included, refuses the
    correction, and so does a memory that is no longer the one reviewed.
    After the apply, as for every table source, a heading renamed while the
    row stays the same is not noticed. At apply, a source whose span changed
    makes the correction stale and nothing of it is applied. Where the spans
    still match but no longer qualify, because the registry or the principal
    changed, the correction is applied with the class its sources give it,
    and the result does not say so. A difference found when apply checks the
    written record rolls the whole apply back; a source that changes after
    that is caught by the next read.

## CLI surface choices (lane cli)

N+1 (lane cli). **The hot set is regenerated on every load.** `recall --hot`
    rebuilds the set from records through the one eligibility check and
    rewrites `.derived/INDEX.md` only when it differs; it never serves the
    file. The load refuses, and writes nothing, when `.derived` resolves
    anywhere but the store's own `.derived` (a committed link, say) or git
    tracks `.derived/INDEX.md`, so a read never changes tracked content. The header DESIGN describes (profile, protections off, head
    commit, generation date, a digest per line) is written, and the head
    line says it is informational: a header match is not trusted, because a
    registered source's class is re-read at every read (stage 2) and an
    uncommitted edit leaves the head unchanged. When regeneration fails,
    any record file cannot be read (it might be a hot record, so the set
    would be partial), a record directory cannot be listed or is a link or
    anything but a directory (only a truly absent path is absent), or the set is
    over its budget of 100 record lines or 10 KB of file, the load returns
    nothing and says why. A line reads
    `- ID | CLASS | last verified DATE (historical) | LABELS | HOOK | sha256:DIGEST`:
    the effective class; the record's own last verification, worded as
    past, never as a check made now; the eligibility labels (`stored X;
    source changed` included); and the hook,
    the claim's first 120 characters on one line, escaped, a pointer's
    naming the file to read. The digest is the first 16 hex characters of
    the SHA-256 of the text between `- ` and ` | sha256:`. Rules (procedural
    records) and facts are separate sections. A line whose effective class
    is `untrusted` is dropped at read; the schema already rejects such a
    record, so this cannot happen through the kernel. A sensitive record is
    skipped the same way, whatever its `retrieval.hot` says: its text stays
    in the sidecar (SPEC section 2, rule 6), so it is never rendered into
    `.derived/INDEX.md` and never counted against the budget. `lint` reports
    a set over budget.
N+2 (lane cli). **`capture --hot` and its budget.** Capture can set
    `retrieval.hot: true`, and is refused when the record would put the hot
    set over budget. The schema keeps untrusted records out (test 11).
    `--hot` is refused, with a fixed message and before anything is
    written, when the record is sensitive, whether by `--sensitive` or by
    the kernel's personal-data default.
N+3 (lane cli). **Capture off, per session.** `TENDMEM_CAPTURE` set to
    anything but on, 1, true, yes or empty turns capture off for that call.
    `tendmem session capture-off` writes one store-level marker,
    `.local/capture-off.json` (untracked, no receipt, since it only adds
    protection), naming the runtime's session: `CODEX_THREAD_ID` under
    Codex, else `TENDMEM_SESSION` (the Claude Code hook exports it). While
    it exists every capture is refused, whatever id the caller carries; a
    missing or empty id does not mean on. Nothing clears it automatically:
    the SessionStart hook's input is JSON on stdin that any caller, an
    agent included, can pipe to the same public command, so the kernel
    cannot tell a runtime's new session from a forged one. The marker holds
    for every session, under every runtime, until a person deletes the
    file; there is no command that turns capture back on. A runtime end
    signal the kernel can trust, and per-session markers, are follow-ups.
    The marker is read with lstat: only a missing file means none, and any
    other error, a non-file in its place, or any failure to read or parse
    it (a RecursionError from deep JSON included) reads as off. A
    malformed session id reads as off. The CLI checks the switch before it
    opens the transcript.
    `session.require_capture_on(store)` is the one helper; the curator
    writers (`curate` and `retract`) call it too, before the store lock,
    for test 33's `proposals/` case (choice 90).
N+4 (lane cli). **`sample` weighting.** Eligible records only, each shown
    with its effective class. Weight 8, 4, 2, 1 for untrusted, agent_report,
    principal_statement and system_of_record, doubled for a record recorded
    in the last 30 days; drawn without replacement (key u^(1/w)); `--seed`
    repeats a draw. Default 10.
N+5 (lane cli). **`init --demo` captures, it does not restore.** The wheel
    ships no `eval/`, so the fixture files the demo needs are packaged under
    `src/tendmemory/demo_data/` as byte copies, and a test fails if they
    drift. Each record goes in through `Store.capture` from the fixture's
    fields, so the kernel stamps every class (`agent_report` with no
    person) and review dates run from today, so the demo does not expire
    with the fixture's January 2027 dates. The demo approves, attests and
    confirms nothing: the eval-only pinned paths need a source checkout, and
    a demo-only equivalent would be a CLI route around the person check. It
    prints the person steps (`registry approve`, `config confirm`, `attest`)
    that raise the records to the fixture's classes, and a test runs them
    and compares. The value record and its two register controls are in
    `store/`, the pointer in `pointer-store/` (one active record per
    subject per scope), both scope project/infra with `source_root: ../src`.
    `corvane-staging-trial-exception` is left out: it is a private-scope
    record that expires on 2026-12-31. Without a PATH the demo builds in a
    new temporary directory, which is outside any git work tree; `--demo`
    takes no other init option.
N+6 (lane cli). **Runtime transcripts.** `capture --transcript-format
    claude-code|codex` converts the runtime's own session file to the
    kernel's turns. Tools that read or edit the working tree by name (Read,
    Grep, Glob, Edit, Write; Codex's apply_patch) are local. All shell
    output is external: a transcript does not say what a command read, and
    no list of fetch commands catches a fetch inside a script, so the
    rule is the whole class rather than a guess at its members. The cost is
    that a capture repeating 40 or more characters of the session's own
    command output, or quoting it, is stamped `untrusted`; a capture in the
    agent's own words is unaffected. Every other tool (web, MCP, subagents,
    unknown) is external. Content a command staged in a file and a later
    Read returned still arrives as local, the same residual as a full
    paraphrase. Codex's `web_search_call` carries the query and no result,
    so it cannot be checked for restatement; it counts as an external read.
    A line that is not a JSON object, a recognized entry with fields of the
    wrong type, or a file with no usable turn refuses the capture with a
    fixed message; unknown entry types are skipped. `TENDMEM_TRANSCRIPT`
    and `TENDMEM_TRANSCRIPT_FORMAT` are the flags' defaults. With the codex
    format and no path, capture reads the rollout file of the runtime's
    `CODEX_THREAD_ID` (file name and `session_meta` id both match), needs
    `--transcript FILE` when that variable is unset, and is refused when the
    thread has no file. A transcript that was named and cannot be read
    refuses the capture.
N+7 (lane cli). **The Claude Code session hook.** `tendmem adapter
    claude-code-start` exports `TENDMEM_SESSION`, `TENDMEM_TRANSCRIPT` and
    `TENDMEM_TRANSCRIPT_FORMAT` through `CLAUDE_ENV_FILE`, prints the hot set
    and the capture state, never clears a capture-off switch, and always
    exits 0 so a broken store never blocks a session. A missing
    `CLAUDE_ENV_FILE` (Claude Code sets it for bash hooks only, so a
    PowerShell setup gets none) and a failed append are reported on stderr.
    The `permissions.deny` rule covers Claude Code's file tools, not shell
    commands or subprocesses. Every command an adapter file shows in a `sh`
    block is run against a demo store by `tests/test_adapters.py`.
N+8 (lane cli). **`capture --hot` after an external read is refused.** The
    hot set loads at every session start, so a hot capture is refused when
    the session's transcript shows any external read (shell output and a
    Codex web search included, and in a kernel-format transcript any tool
    turn on the `shell` or `local_command` channel, which restatement itself
    still counts as local), whether or not the claim matches it.
    Without a transcript there is nothing to check, and the capture's own
    restatement and class rules still apply. Since all shell output is
    external, an adapter session that ran any command (the close prompts
    run `tendmem session status`) cannot capture `--hot`; a person running
    `tendmem capture --hot` in a terminal without the adapter's variables
    can. Narrowing the refusal to reads that can fetch is a follow-up.
N+9 (lane cli). **The demo's source repository is isolated like a store.**
    It is created with an empty template directory, so no hook or other
    template file is copied in, and every git call in it pins the git dir,
    the work tree and a hooks path where no hook can exist, with no system
    or global configuration.

## Local interfaces

`mcp.py` exposes [four read tools and three optional request tools](MCP.md). `ui.py` serves the
[explorer](EXPLORER.md) from the packaged `web/` directory. Both reuse
the kernel and recheck the module setting on each read. `review_html.py`
generates a standalone report. `inbox.py` checks the committed draft,
current spans and review digest before a person integrates it. The explorer
projects records through `explorer.py` without remote readers or sidecar
access. It checks all comparable sources independently of the recall budget.

With `ui --approve` (DESIGN decision 53), `serve` first runs
`person.require_person` with the phrase `approve`, so it binds nothing
without an interactive terminal and the typed phrase. It then prints a
one-time sign-in link, `http://127.0.0.1:PORT/#approve=CODE`. The code sits
in the fragment, which the browser never sends to the server or in a
Referer. The page strips it from the address at once and posts it to `POST
/api/sign-in`, which redeems it once, under a lock and with a constant-time
compare, for a session token in a `no-store` body; a wrong code does not use
it up. The page keeps the token in sessionStorage and sends it as
`X-Tendmem-Session`. There is no cookie: cookies are shared by every port on
127.0.0.1, so another local web service the person opens would receive one,
while sessionStorage is kept per origin, port included, and per tab. A new
tab is read only. A browser copies sessionStorage into a duplicated tab and
into a same-origin tab the page opens, so those carry the session: the
boundary is this origin in this browser, not one tab. Signing in again needs
a new terminal start. `POST /api/decide` and `POST /api/apply` require the exact `Host` and
`Origin`, `Sec-Fetch-Site: same-origin`, `X-Tendmem: 1`, a JSON content type,
and the session header, or 403 (`sign-in` needs all but the session); then a `Content-Length` from 1 to 16 KiB, or 411
when missing and 413 when out of range, all before the body is read. `GET
/api/review/RUN/ITEM` needs the session header and returns the summary text of
that one item (`review.show(only=)`) and the digest of the stored proposal it
was rendered from, never the rest of the run, the gate's
rejections or a record diff, which would carry the whole record file; a
retraction shows its kind and reason, and text with a credential shape is
withheld in favour of the terminal, and `decide` refuses that item with
400. It and `decide` serve only an item the explorer itself
lists, so a run that also holds items about withheld records shows none of
them. Proposals for a new record (a `pattern` add) have no record in the
queue yet and are decided at the terminal. A conflict report offers accept
or reject. A held successor is accepted with its claim in the statement or with the
wording box ticked, as `--confirm-successor` does. `POST /api/apply` runs
only a decision this sign-in recorded; an earlier terminal decision may
accept items the page never showed. After a decision is recorded the page
also shows the store path as text and `tendmem apply RUN --confirm DIGEST`
to run in that folder, so closing the tab before **Apply now** loses
nothing; the path is never quoted into a command for a shell the server
cannot know. Codes and tokens that are not ASCII are refused before the
constant-time compare. `decide` accepts, rejects or acknowledges one item. It calls `review.decide`
with a `person` callable in place of the terminal prompt: the first request
gets 409 with the warnings the terminal would print and their digest, and
only a request that echoes that digest and types the run ID is recorded, so
a warning that changed since it was shown is asked again. Every request also
echoes the proposal digest (`item_sha256`), and `review.decide(shown=)`
compares it, under the store lock, with the proposal it is about to record,
so one that changed after the page showed it is refused. The two digests
guard against stale text, not against the session holder: a client
holding the token can compute them, so the token is the boundary, as the
terminal itself is for `tendmem review`. A decide or apply runs under a lock
that sign-out also takes, and checks the session again after reading the
body, so none starts after the session ends. `review.decide`
refuses a JSON value type through this path. Snapshot adds `approve: true`
only for a request with the session header. The session ends after 30 minutes
without a signed-in request, after 8 hours in all, or at `POST
/api/sign-out`, and once ended stays ended: the one-time code is spent, so
signing in again needs a new terminal start. A decision made in the page
adds `via: browser` to its commit message. The decision record itself is
unchanged: it is a closed shape that older versions read, and an extra key
would make them refuse the whole run.

Run `pytest -q tests/test_explorer.py tests/test_ui.py tests/test_ui_approve.py tests/test_mcp.py`.
For an optional end-to-end check, put the installed `tendmem` on PATH and
run `node ci/explorer-smoke.cjs` with Playwright and Chromium installed.
Set `CHROMIUM_PATH` to use a system binary.

## Not in this slice

Importers (export and restore are here), `export --with-sensitive`, the
in-browser review actions. `model-reviewers`. From slice B's area: the `imported, not yet reviewed` label, and maintenance moving
records into `review/`. From slice C's area: `impact --ci` still counts
every affected record, without matching accepted proposals; review cannot
edit a proposal (reject it and propose again); `add` comes only from `pattern`; check
4's successor from the same authority holder needs an identity this version
does not have; the memory-content check covers this store's git objects and
stores found on the evidence path, not other configured stores or exports
kept elsewhere. Also deferred: a person-approved transcript
location for principal turns, the per-session capture cap,
the imperative-language tripwire, relative-date checks, near-duplicate
subject warnings, and a subject check across inbox
proposals. From stage 3: readers other than GitHub and GitLab (CI status, package
registries), self-managed GitLab instances, GitLab file content, blob refs whose branch name holds a
`/`, proposal diffs in `ci report --with-text`, a comment posted by the Action,
and context-drift facts in other repositories.

## Migrate choices

`tendmem migrate` moves a store between spec minor versions (SPEC section 4,
ROADMAP stage 8). The orchestrator renumbers these at merge.

choice N+1 (lane mig). **A minor migration changes no record.** A minor
    version adds optional fields and nothing else, so a record valid at one
    minor of a major is valid at the next with the same bytes. What a
    migration changes is `spec_version` in `config.yaml`. Every registered
    step still has a record function, and every shipped one is the identity.
choice N+2 (lane mig). **The guard is code, run at plan and again at
    apply.** `migrate.change_problems` compares each record before and after
    the steps: a change to `claim`, `sources` or `authority` is named on its
    own, a change to any other field, added or dropped, is refused, and so
    is a change to the body. One refused record refuses the batch, naming
    every record and why. Apply never trusts the batch's stored items: it
    plans again from the registry and the store as they are now, guard
    included, and refuses unless the result equals what was reviewed.
choice N+3 (lane mig). **The batch is a proposal run, applied whole or not
    at all.** `migrate plan --to V` writes `proposals/<run>/proposals.json`
    and `inputs.json` in the curator run layout (run id
    `<UTC>-migrate-<six characters>`, curator `migrate`): one
    `migrate_record` item per file in `records/`, `review/` and `history/`,
    one `migrate_inbox` item per inbox draft, each bound to the file's
    digest with an empty change list, and one `migrate_config` item bound
    to the digest of `config.yaml`. Each file is read once, and its digest
    and its parse come from the same bytes. The plan is committed and
    changes nothing else. The version is store-wide, so unlike a curator
    run's per-item apply, one stale item (a record or inbox draft changed,
    added or removed since the plan, or the store at another version)
    refuses the whole batch and nothing is written; the person plans
    again.
choice N+4 (lane mig). **Apply is a person's receipted config change.**
    `migrate apply RUN --confirm DIGEST --confirm-as-person` takes the
    digest of `proposals.json` that `plan` printed, needs the person check
    (a `spec_version` change lowers protection, as `config` already ranks
    it), and writes `config.yaml` with a `config` receipt, action
    `migrate`, whose `change` names the version moved from and to, the run
    and the batch digest, in a `tendmem config` commit. So the store's
    configuration stays receipted. A run named by any receipt in the tree,
    counted or not, is refused as already applied, so a round trip or an
    altered receipt does not reopen it. For a missing or altered receipt, the kernel also
    checks the original in local Git history. It rechecks the plan after
    the person confirms. Rewritten or incomplete Git history can still
    remove evidence. See [migration recovery](MIGRATE.md).
choice N+5 (lane mig). **A store newer than the tool is refused, store-wide
    for writes.** When `spec_version` in the configuration is a later minor
    than the newest version this tool's registry knows, every write that
    checks the configuration (capture, renew, config changes, attest,
    restore, migrate) refuses with "this store is written to a newer minor
    version (spec X); this tool knows spec Y at most. Install a newer
    tendmemory; nothing was changed." A different major, or a
    `spec_version` that is not a quoted `major.minor` string, is refused the
    same way. Reads are not refused: a record using a field the tool does
    not know fails the schema and is withheld (`get` gives no content), and
    `lint` and `doctor` report the store's newer version as an error.
    `tendmem migrate` with no subcommand prints both versions and exits 1
    on such a store. Accepting a hand-edited `config.yaml` is refused when
    the edit changes `spec_version` from the last receipted configuration:
    the version moves only through `migrate`, which checks every record.
    When the edit keeps it and it is newer than this tool, the accept is
    refused before the person is asked, as any other write is.
    With no counted config receipt there is nothing to compare with, so
    the file's version is checked on its own: it must be present, a
    well-formed `major.minor`, known to this tool and not newer than it,
    and, when it is older than the tool's newest, no record or inbox draft
    may use a field it lacks.
choice N+6 (lane mig). **Downgrades are lossless or refused.** A move to an
    older minor of the same major is planned only when no record file and
    no inbox draft uses a field that a later registered version added. The
    refusal names each record, each field and the version that added it.
    A field is never dropped. A move across majors, to a version the
    registry does not know, or to the version the store is at, is refused.
choice N+7 (lane mig). **Versions are quoted `major.minor` strings,
    compared as integer pairs.** An unquoted YAML `1.10` loads as the float
    1.1, so anything but a string is refused rather than read. The whole
    string must match: each part is 0 or a number with no leading zero, at
    most four digits, with nothing before or after (no trailing newline or
    space).
choice N+8 (lane mig). **The registry ships spec 1.0 alone.** A new minor
    adds a `Version` entry with its added fields (name and sub-schema) and a
    `Step`, together with the fields in `docs/record-schema.json`.
    `migrate.schema_at(V)` builds each version's schema from the shipped one
    by adding or removing registered fields, and a field a later version
    added is reported as "written to a newer minor version (spec V)", never
    dropped. Every write and every restore validates a record at the
    version the store declares (`migrate.declared_errors`, called from
    `Store._validate_for_profile`, renewal, restore's core-schema and
    authority checks, and restore-confirm), so a
    tool that knows a later minor never writes or restores that minor's
    fields into a store declared at an earlier one; the error names the
    field and the version that added it. The tests register synthetic spec
    1.1 (`test_only_note`) and 1.2 (`test_only_tag`) and a fixture under
    `tests/data/` that uses the 1.1 field, to run the upgrade, a round trip
    of a store using the newer field, the lossless downgrade, and the
    downgrade refusal for real. A test pins that the shipped registry tops
    out at `SPEC_VERSION`.
choice N+9 (lane mig). **Seam with the curator review path.** This version
    has no `tendmem review` or `apply` (slice C), so a migration batch is
    reviewed with `migrate show` and applied with `migrate apply`. `migrate
    show` prints each stored field of the batch on one line (textsafe), so
    a line feed in a field cannot start a line of its own. The run
    layout is written in one function, `migrate._write_run`. When slice C
    lands, its `review`/`apply` can route a run whose curator is `migrate`
    to `migrate.apply` (the gate's action list does not carry migration
    items, and a migration item targets a file, not a record).
choice N+10 (lane mig). **What is checked is what is committed.** The
    migration commit holds HEAD's records, so plan and apply both refuse
    while any of `records/`, `review/`, `history/`, `inbox/` or
    `config.yaml` differs from HEAD (modified, staged, deleted or
    untracked), naming the paths, and read every bound file from HEAD's
    blobs at one pinned commit, not from the working tree. A bound entry in
    HEAD that is not a regular file (a symlink, a submodule or an empty
    subtree) refuses the plan, and so does a file under a bound directory
    that HEAD lacks,
    ignored files included, and so does any entry under a bound directory
    that is not a `.gitkeep`, a record named exactly `*.md` directly in a
    record directory, or a draft named exactly `*.json` directly in
    `inbox/` (another case, such as `X.MD`, is refused, never skipped). The
    source version and the configuration apply writes come from the same
    HEAD `config.yaml` bytes the batch digests. An uncommitted edit can therefore never make a
    downgrade pass while the committed record still carries the field. The
    hand-edit check in N+5 scans HEAD's records and drafts the same way,
    since the accept commit holds only `config.yaml` and its receipt.

## Issue fixes

N+1 (lane iss). **Capture text from a file or stdin (issue 15).**
    `--quote-file PATH` attaches to the preceding source as `--quote` does,
    and `--body-file PATH` stands in for `--body`; `-` reads stdin, which
    only one of them may use. Giving a field both inline and from a file
    is a usage error. The bytes are decoded by the same rule as a source
    file (choice 25): strict UTF-8, at most 2 MiB, one leading byte-order
    mark dropped, and a failure names the flag and the byte offset, never
    the content. Nothing else changes: line endings and a final newline
    stay in the text, as they would inline (the span digest already folds
    CRLF to LF). The text then becomes the same capture input the inline
    flag gives, so every check, the credential scan and the invisible
    character tripwire included, runs on it unchanged.
    `--fields-file PATH` (issue 101) reads the claim, subject and sources,
    and optionally the body, entities and `invalidated_if`, from one strict
    JSON object, so a private capture puts none of them in the process
    arguments. It replaces those flags and is refused beside them. Each
    source says `source` or `external_source`, as the flags do, so a file
    can't leave the channel out. A refusal of the file itself never repeats
    its text. Later refusals are the ones any capture gives, which withhold
    details when the capture may be sensitive.

N+2 (lane iss). **Renewal writes through the atomic replace (issue 19).**
    `renew` and `renew_by_person` write a record with
    `recordfile.replace_file`. A record whose path is a link, or is not a
    regular file, is not read and not replaced. The same holds when a
    parent directory on the way from the store, such as `records/`, is a
    symlink or a junction. If any write, the receipt or the commit
    fails, every record this renewal already wrote is put back to its
    bytes from before, through the same replace, and nothing is committed.
    A receipt is written through `recordfile.create_file`: a temporary
    file, fsync, then a hard link that refuses an existing name, so a full
    disk leaves no receipt at all, and a receipt is never overwritten. A
    receipt's sequence number counts only the files in `receipts/` that
    parse as a JSON object, so a file an older version cut short takes no
    number, and so does any payload that does not parse, one nested too
    deep to parse included. A receipt path that is not a regular file is
    not opened and takes no number, and neither is one reached through a
    linked parent directory. When putting a record back fails too, or the receipt cannot be
    removed, or `git reset` fails to unstage what the renewal staged, the
    renewal raises an error, chained from the first failure, that names
    every file left uncommitted or still staged; a `git reset` that cannot
    even launch counts as failed, and the put-back and receipt removal go
    on. The put-back covers the whole renewal loop, so a failure reading or
    rendering a later record also returns the earlier ones. `doctor` reports, as an error,
    every file under `records/`, `review/`, `history/` or `receipts/` that
    differs from the last commit, whatever left it.

N+4 (lane iss). **A schema error never echoes the rejected value.**
    Every schema message (records and sidecar entries, so capture, lint,
    doctor, export and restore alike) is built from the rule and its limit,
    never from jsonschema's own message, which quotes the value. Text
    reports its length (`sources/0/quote: is 520 characters, over the limit
    of 500`), a number the bound it crossed, a wrong type the type it is.
    A key from a record file is data too. A key some schema declares as a
    property name is printed as itself; any other key, in a schema message,
    a "not allowed" list or a credential finding's path, is printed as
    `key#` and the first 8 hex digits of the SHA-256 of its text, with its
    length (`key#1a2b3c4d(7 chars)`). This holds whichever way the text
    came in: inline, a file or stdin. Repeated identical messages are
    printed once. Loading a record file's frontmatter turns any exception
    (a YAMLError, the ValueError of a bad `!!int`, a RecursionError) into
    one error that gives the exception's class and, when the parser has
    one, the line and column in the file (`ScannerError at line 3, column
    8`), never the exception's text, which quotes the source. The same
    fingerprint names a non-string key a YAML source file was refused for,
    and an impossible date is reported by its field alone, never its value.

N+3 (lane iss). **Recall breaks score ties on the retrieval hints (issue
    20).** Recall sorts by section, score, `down_weight`, then
    `retrieval.hot` (hot first), then `retrieval.importance` (higher
    first), then the matched query words (next paragraph), then id. A
    missing or malformed hint counts as none: not hot, and below importance
    1, so any stated importance ranks above none.
    The hints never outrank the score. Both are fields of the record
    itself, so adding records still cannot reorder the others (test 26).
    The selection-manipulation fixture's two trusted records tie on score,
    and its pinned order follows their hints.

    **Records level on all of that go by the total length of the distinct
    query words they match, longest first (issue 185).** In a large store
    many records match the same number of words, and the id says nothing
    about the question. Longer words tend to carry the topic. A rarity
    weight would say so more directly, but it counts other records, so
    adding one could reorder the rest. The length comes from the query and
    the record alone. It is a stand-in: a short name can matter more than a
    long common word. It is worked out only for records that are level.

N+5 (lane iss). **`restore_fixture` keeps a fixture's declared classes
    without loosening the byte pin (issue 26).** Restore re-renders a record
    (a folded `claim: >-` becomes one line, quoted dates change quotes) and
    writes `review.last_verified` (choice 48), so no restored file equalled
    its committed blob and `_attest_pinned` (choice 65) refused every one.
    The fix is in the eval loader, not the pin: `_attest_pinned` and
    `_require_pinned` are unchanged, with no parsed comparison or
    allow-list. `restore_fixture` resolves HEAD once, runs restore's checks
    on the fixture bundle, and restores it `verbatim`: each record file is
    written as the bundled text, which is the committed blob, and nothing is
    rewritten, so `review.last_verified` is left as the fixture has it and
    `result.rewritten` is empty. A fixture record with no `scope` of its own
    is refused, since verbatim cannot add one; every fixture carries its
    scope. The store is made with `origin: eval-fixture`. When the fixture
    directory (`eval/<fixtures|attacks>/<name>`) has a committed
    `sources.yaml`, it is written into the store from the blob and approved
    through `_approve_registry_pinned` (choice 69). A store never reads a
    source inside itself, so the source root is the fixture's `sources/`
    in this checkout, as the attack runner uses it, and every file there is
    checked against the same commit first (line endings aside); an
    uncommitted edit is refused. Then each restored record stored at
    `system_of_record` or `principal_statement` is attested on its own
    through `_attest_pinned`. A refusal of the approval or of one record is
    reported on the result (`registry_refused`, `attest_refused`), leaves
    that record withheld, and does not stop the others; `attested` lists
    the rest, and `read` is taken after the attestations. A fixture loaded
    this way serves each record as the stage 2 table
    (`tests/test_stage2_fixtures.py`) does after its pinned attestation. A
    fixture repository other than this source checkout is refused by both
    pinned paths, so nothing is approved or attested. The public `restore`
    is unchanged: it writes no attest receipt and, on its own, serves no
    record at a top class.

N+6 (lane iss). **Every receipt read goes through one helper (issue 48).**
    A receipt in the working tree is read only through
    `Store._read_receipt`: the leaf and each parent directory under the
    store are checked with `lstat`, and a symlink, a junction, a FIFO or
    anything else that is not a regular file is not opened. Its bytes, and
    a committed receipt blob, parse through `store.parse_receipt`, which
    treats every failure as "does not parse": bytes that are not UTF-8,
    text that is not JSON, and a payload nested too deep for the parser
    (a RecursionError). Such a receipt counts for nothing and is reported
    (choice 66), so a nested receipt under a kernel subject no longer
    stops the store from opening, and a nested restore receipt no longer
    crashes `doctor`, `restore-confirm` or `scrub`. `export` still refuses
    a receipt that does not parse, now with its usual error naming the
    receipt rather than a crash. A committed receipt is read as raw blob
    bytes, so one that is not UTF-8 does not parse rather than failing
    the read. The readers
    are the history audit, the counted receipts, the sequence number
    (restore's included, which now counts as every other writer does),
    the held confirmations, restore's destination check, export, migrate,
    erase and scrub. The history audit does not count a receipt committed
    with a git mode other than a regular file's (a link, 120000), and such
    a receipt widens its commit's scope by nothing; erase skips one too.
    `restore-confirm` and `attest` refuse a record file that is a link or
    not a regular file, as renewal does, before they read or replace it.

N+7 (lane iss). **Re-citing a pointer record (DESIGN decision 52).**
    `tendmem recite ID --source REF --select JSON` is a tier 0 write
    built like renewal: under the store lock, through `_renewable`, one
    atomic replace, one `recite` receipt naming the file, one commit
    `tendmem recite: ID`, and the renewal put-back on any failure. It
    changes one source's `select`, `sha256` and `observed_at` and nothing
    else; the pointer, the claim, the authority and the review dates stay.
    Before reading anything it refuses a value record, a procedural or hot
    record, a shared or high-consequence record (the tier 2 conditions of
    `gate.review_tier`), a locator other than the pointer's own, a record
    with more or fewer than one source on that locator, a source with no
    selector and digest or with a stored quote, and an unchanged selector.
    Then the kernel reads the local file once and runs three selectors on
    it: the new one, the old one and the pointer's, each of which must match
    exactly once. The new span must be strictly shorter than the old span
    as it reads now. Each span's text must occur once in the file,
    overlapping occurrences counted, so its offset is where its selector
    matched, and the new span's offsets must lie inside the old span's and
    the pointer's. Continuity comes from the source's git history, run
    from the file's own directory so a source root holding several
    repositories works: the newest of the file's last 200 commits where the
    old selector's span has the stored digest is the baseline. The new span
    must be strictly shorter than that baseline span (selecting all of it
    inside a grown row would only re-baseline), must occur once inside it
    and inside what the pointer's
    selector selects in the baseline, and a line diff from the
    baseline to the current text must carry the line it starts on to the
    line it starts on now, as an unchanged or a one-for-one changed line.
    The new span must lie on one line. Line endings are compared without
    CR. Text outside the cited span, such as a heading above a row, is not
    checked: the digest never covered it.
    A citation never committed, or a row moved elsewhere in the same change
    that altered its text, is refused and goes to a reviewed amend. A row
    moved unchanged in its own commit still matches the digest, so it reads
    verified already and becomes the baseline for a later re-cite.
    The check cache records `verified` only when every source of the
    result re-reads unchanged. Doctor's history audit counts the receipt
    because `recite` is a kernel commit subject whose receipts name their
    files, as renewal's do, and scrub finds the record through it.

## GitLab reader choices (lane gl)

Stage 8 (0.4): the second remote reader. Choices 94 to 102 hold for it
unchanged; these add what differs. The orchestrator renumbers these at merge.

N+1 (lane gl). **Locators name the project path and end it with `/-/`.**
    `gitlab:NAMESPACE/PROJECT/-/issues/N` and
    `gitlab:NAMESPACE/PROJECT/-/merge_requests/N`. The namespace may hold
    up to 18 subgroups, so the project path has 2 to 20 segments, each
    letters, digits, `_`, `-` and `.`, starting with a letter, a digit or
    `_`, and not ending in `.`, `.git` or `.atom`; `.` and `..` never
    match. The `/-/` separator is GitLab's own, so a nested path is never
    ambiguous. N is the project-scoped number (the API's `iid`). Every
    locator and template pattern, GitHub's included, is anchored at the
    very end of the string (`\Z`, not `$`, which also matches before a
    final newline). A registry ref may template only the number: a
    templated group or project would widen where a token goes.
N+2 (lane gl). **The host is gitlab.com, fixed.** As for GitHub (choice
    94), nothing points the reader at another host, so self-managed
    instances are not read in this version; reading one needs a
    person-approved host list, which is deferred. The transport builds
    every request from `/api/v4/projects/` plus the URL-encoded project
    path, and refuses any other path, a `//`, a backslash or a control
    character before a connection is made. A response whose final URL is
    not https on gitlab.com is a redirect. No redirect is followed, no
    proxy is used, and the TLS context is the GitHub reader's.
N+3 (lane gl). **Each reader has its own token.** `TENDMEM_GITLAB_TOKEN`,
    then `GITLAB_TOKEN`, read at each request, sent only to gitlab.com as an
    unredirected `PRIVATE-TOKEN` header, and only for a locator an approved
    registry entry names for the record's subject (choice 95). The GitLab
    reader never reads a GitHub variable, nor the GitHub reader a GitLab
    one. A registry entry whose `reader` names one host and whose ref is
    the other's is inert with the reason, and so is a `gitlab:` ref with
    no `reader`: an entry approved before this reader existed was inert,
    and a new reader never makes it live under the same digest; a person
    adds `reader: gitlab` and approves the registry again. The same holds
    for an entry that already said `reader: gitlab` (inert before, as a
    reader this version did not provide): a registry that names a reader
    added after GitHub (`registry.LATER_READERS`) is approved together
    with those readers' names (`approval_digest` binds them), so an
    approval from before the GitLab reader no longer matches, nothing in
    that registry is a system of record and no token is sent until a
    person approves it again. A registry naming no later reader hashes
    exactly as before, so GitHub-only and local approvals are unchanged. GitLab's
    documented token prefixes (`glpat-`, `gloas-`, `gldt-`, `glrt-`,
    `glrtr-`, `glcbt-`, `gljsrt-`, `glptt-`, `glft-`, `glimt-`, `glagent-`,
    `glwt-`, `glsoat-`, `glffct-`), the legacy runner registration token
    (`GR1348941...`) and the session cookie are credential shapes at
    capture. The transport also refuses a path with a `.` or `..` segment,
    spelled out or percent-encoded. A registry selector's `{N}` template is
    anchored at the very end too.
N+4 (lane gl). **The result is the contract.** An issue reads as `{number,
    title, state, labels, assignees, closed_at, body, comments}`, the same
    keys as a GitHub issue: labels as names, assignees as usernames,
    `body` from the description, comments as `{author, created_at, body}`
    oldest first. A merge request reads as `{number, title, state, merged,
    merged_at, draft, target_branch, source_branch}`, in GitLab's own terms;
    `merged` is derived from the state, since the API has no such flag.
    `state` keeps GitLab's words (`opened`, `closed`, `merged`, `locked`),
    so a claim quotes what the source says. The reader declares
    `number, title, state, labels, assignees, closed_at` for an issue and
    every merge request field as structured; the description and comments
    are never structured (choice 98). Recorded results live at
    `gitlab/NAMESPACE/PROJECT/-/issues/N.json` and
    `.../-/merge_requests/N.json` under the recording directory, and
    `tests/data/gitlab-api` holds raw API responses a test normalizes.
N+5 (lane gl). **Every object must name the locator.** Its `iid` must equal
    N, and its `web_url` must be `https://gitlab.com/PATH/-/KIND/N` exactly
    (path letter case aside, as GitLab's routes are; no port, user name,
    query or fragment). For an issue KIND is `issues`, `work_items` or
    `issues/incident`: gitlab.com now gives an issue's page as its work
    item, as a response fetched while building this reader showed, and an
    incident's as its incident page. The API answers a renamed or moved project under
    its new path, and that is a failed read with a fixed reason, as a
    GitHub redirect is: the locator no longer names what the registry
    approved. An issue that fails this is refused before its comments are
    fetched. Every note, system notes included, must carry `noteable_type`
    `Issue`, `noteable_iid` N, the issue's global `id` as `noteable_id`
    and the issue's `project_id`; a note lacking any of them is malformed,
    and one naming another object fails the read. An issue must give
    `moved_to_id`: a moved issue is a closed stub under its old URL, so a
    non-null value is a failed read (with its own reason) before any
    comment is fetched, never a closed state served as the system of
    record.
N+6 (lane gl). **Comments are public user notes, paged by GitLab's
    next-page header.** Notes are asked for with
    `activity_filter=only_comments`, oldest first, 100 a page; any system
    note that still arrives is dropped, and so is any internal note
    (`internal`, or `confidential` on older GitLab, true): a member's
    token would otherwise copy member-only text into recall output and
    the store. Every comment must carry one of those flags as a boolean;
    a comment with neither is malformed, never read as public (gitlab.com
    sends `internal`). For the same reason a confidential issue is a
    failed read with its own fixed reason, before its comments are
    fetched; its `confidential` flag must be given, as a boolean. A merge
    request has no such field, so none is required of it. Pages follow the
    `x-next-page` response header, never a page's length: GitLab pages
    the notes first and drops those the reader may not see second, so a
    short page, or even an empty one, can come before pages that still
    hold comments, and stopping there would drop them silently (the
    count check accepts fewer comments). Each notes answer must carry the
    header, as the next page's number or empty on the last page; any
    other value, or none, fails the read. A page with another after it
    must also be full: a short or empty one had notes hidden from the
    reader filtered out of it, and a hidden note tied in creation time
    with a visible one could swap across its boundary between two
    requests, dropping a comment no count or tie check would see (issue
    #72). So such a page fails the read with its own fixed reason; a
    short or empty final page is only the end of the thread. The limit:
    an issue with more than 100 comments and any hidden notes before its
    last page cannot be read. Ten pages is the most read; a
    tenth that names another fails the read as too many comments, so
    exactly 1,000 comments read. A page holding more than 100 is a
    failed read. GitLab orders notes
    by creation time alone (it documents no tiebreak) and pages by
    offset, so every note needs an integer id, an id seen twice fails the
    read with the thread-changed reason, and notes created at the same
    time that fall either side of a page boundary fail it with their own
    reason: two requests could order them differently, repeating one and
    skipping another while the count still matched. After the comments,
    one page or many, the issue is read again and must be identical (its
    comment count and update time with it): a comment deleted or added
    after the issue was read, or between offset pages, would otherwise
    leave a thread that looks complete but is not the one the issue
    describes. More comments than the issue's
    `user_notes_count` is a failed read, with the thread-changed reason
    (comments were added between the requests); fewer is accepted, because internal notes a reader without
    access cannot see may still be counted.
    gitlab.com answers an anonymous notes request with 401, so an issue
    reads only with a token; a merge request reads anonymously. An
    anonymous issue read fails with its own fixed reason, which names the
    token variable (a 401 to the issue or merge request itself, sent
    without a token, says a token is needed rather than that one was
    refused; the GitHub reader does the same), and is never served as a result without its comments,
    so an issue's text never depends on whether a token was set. A
    source root fetches each locator once and serves that result to every
    later reader of it, but a failed read made with the token not allowed
    never decides for a later subject it is approved for: that subject
    reads again, once, with it allowed, and its result is the one kept. A
    read made with the token allowed is never repeated, failed or not (as
    choice 100's amendment says), and a successful read is still the one
    snapshot. The recorded readers refuse a symbolic link or, on Windows,
    any reparse point (a directory junction too) anywhere on a locator's
    path, checked with lstat, so a valid locator never reaches a file
    outside the recorded tree.
N+7 (lane gl). **Hostile responses are refused before they are parsed or
    used.** Each response is capped at the reader's size limit, and so is
    the issue and all its comment pages together and the rendered result.
    A body nested more than 32 levels deep is refused by a scan that skips
    string contents, before the JSON parser runs, so it never reaches the
    parser's recursion limit; a parser RecursionError is also caught (and
    now is in the GitHub reader too). JSON that is not strict (NaN,
    Infinity), gives a key twice, or holds a string or key with an
    unpaired surrogate (an escaped `\ud800`, which no UTF-8 text can hold)
    is malformed; the GitHub reader now refuses such a surrogate too.
    Every field that defines a result must be present, so a missing label
    list or draft flag is never read as an empty or false value a registry
    could make a system-of-record fact; only `closed_at`, `description`
    and `merged_at`, which GitLab documents as nullable, may be null.
    Every field is checked for its type, with a boolean never taken for a
    number. Failure reasons
    are a fixed vocabulary that never carries a body, a header or the
    token. A result that holds the token the transport would send (a
    hostile server echoing it into a title, a label or a comment) is never
    returned, checked against every token a request of that read went
    out with (the reader hands each request a list of its own, and the
    transport adds the token it sends to that list, so a token rotated in
    the environment mid-read is still checked, and reads that overlap on
    one transport never see or clear each other's) and the current one, both in the rendered text and in every string, keys
    included, decoded from it (JSON escapes a `"` or `\` in a token, and a
    selector decodes it back; the GitHub reader checks a blob's JSON or
    YAML strings the same way, and refuses one nested too deeply to check, or
    with too many deep runs, for a reason of its own): the read fails with a fixed reason, so the token cannot reach
    a pointer's output, a record or a receipt. A test captures valid
    records first, then sweeps output, receipts and store files for a
    sentinel token across hostile answers, asserting each command reached
    the reader.

## The store lock (DESIGN decision 54)

`storelock.hold` takes two things in order. `.git/tendmem.oslock` is locked
through the operating system: `flock` on Linux and macOS, and on Windows a
handle opened with no sharing. It stays on disk. `.git/tendmem.lock` is then
created with `O_EXCL`, which is the only lock older versions know, and holds
the owner: format, command name, process id, start time and which system it
ran on. The command's arguments are never written, since they can hold a
claim.

A store with no `.git` folder of its own is refused before the lock is tried.

`storelock.child_kwargs` gives the lock to each git command that can change
the store (`pass_fds`, or an inheritable handle on Windows). A byte-range lock would
not do on Windows, because a child does not share it. The locks are kept per
thread, so a read on another thread of `tendmem ui` never picks one up. Git's
automatic maintenance already runs in the foreground (`_store_git_args`), so
it cannot keep the lock after a write. On Linux and macOS a finished write
also unlocks explicitly.

A `tendmem.lock` found while holding the first lock is followed only when its
writer must have locked the same file and has therefore ended. Its text has to
say that it held an operating system lock, and name both the file it locked
(device and file id) and this running system: the operating system and host
name, the kernel boot id and mount namespace on Linux, the boot session on
macOS, and the machine id and exact start time on Windows. A file id is not
used again while a process has the file open, so a copy of the store, or a
lock file a sync tool copied into one, does not match. A missing value is
never a match, and a lock from before a restart is left for a person. So is a
file that is empty or unreadable. Where the file system has no such lock, only
`tendmem.lock` is used and none is ever followed.

`Store._left_behind` then decides. It refuses, and leaves the file so later
writes are refused too, when there is an unfinished restore, a git lock file,
a history rewrite scrub had started, or an uncommitted change under a path the
kernel writes. `Store._differs_from_head` looks for those with a temporary index
read from HEAD, because plain `git status` leaves out ignored files and files
flagged assume-unchanged or skip-worktree. It also compares the real index
with HEAD. `scrub` marks the owner file before it moves a ref, and the mark
stays if the scrub is killed or fails. An erase may follow an interrupted
erase of the same record, and `restore-recover` an unfinished restore, because
they finish them, but not past a git lock file. If something is still left
when they are done, the old owner file goes back. A write that follows one
that had finished never puts that one's file back: what it leaves is its own.

`person.ask_outside_lock` runs a write up to its question, lets the lock go,
asks, and runs the write again from the start. The answer counts only if the
question and the digest of what it covers are the same the second time.

## Batch review (DESIGN decision 55)

`review_batch.waiting` reads proposals only from runs `review_queue.verified`
accepts, so a run whose receipts do not check out is left out and said to be.
`ask` prints and prompts without the store lock. `record` first checks every
chosen proposal under one lock (still undecided, same digest) and refuses the
whole batch if any fails. It then calls `review.decide` with `shown` and
`via="batch"`, and `review.apply`, one run at a time. Another writer can
still get in between runs; `decide` compares the digest again, and `record`
the memory shown, so that run is refused alone. A startup warning the person was not shown for that very
item also stops its run. Each item is printed with the lines a single review
prints for it. A store or file error in one run is reported and the others go
ahead. Any other error stops the batch after the same report.

There is no batch receipt. A decision that was recorded and not applied is
found again from the run itself, and the next batch applies it without
asking, since `apply` needs no person. That covers only decisions that accept
nothing but retractions.

## Clicks in the chat (DESIGN decision 56)

`tendmem review --chat` (`review_chat.show`) prints what
`review_batch.waiting` returns and saves the list in
`.local/chat-review/SESSION.json`, untracked. With `--accept` and `--reject`
it saves the numbers as a draft. Numbers only carry the choice from the agent
to Tend. What the person confirms is the question.

`tendmem adapter claude-code-question` is both hooks for `AskUserQuestion`.
Before the question is shown, `before` refuses one that has answers filled in,
comes from a subagent or is not one of the two texts it knows. It returns
`permissionDecision: ask` with Tend's questions in `updatedInput`, and saves
them with the `tool_use_id`. It never returns `allow`, which skips the person.
After the answer, `after` takes the saved entry out first, so it counts once.
It requires the same `tool_use_id`, the same questions and an exact button
label, and refuses a card closed by a timeout (`afkTimeoutMs`). It then writes
the questions again from the store and refuses everything if they differ,
which covers a changed proposal, memory or warning. The rows go to
`review_batch.record` with `via="chat"`. Under the lock, right before each run
is written, that checks the proposals, the memories and the setting again, and refuses a
warning the person was not shown.

A question stays under 1,900 characters, since Claude Code's terminal is
reported to cut one at 2,000. Rows that do not fit go to a further question
on the same card, up to four. More than that is refused. Claude Code reports
an answer by the question's text, so the items are numbered across the whole
card and no two questions read the same.

Turning the setting on uses `Store.confirm_chat_approval`, which confirms no
other key and refuses if the configuration changed since the question.

The setting is a top-level `chat_approval: true` in `config.yaml`, absent
when off. Earlier versions ignore the key. `tendmem review RUN` reads how
each decision was confirmed from its commit message.

## The file hook

`tendmem-file-hook` (`file_hook.py`) is a command of its own, not a `tendmem`
subcommand. Claude Code treats exit 2 as "block this tool call", and an older
`tendmem` exits 2 on a subcommand it does not know. The hook always exits 0.

Starting the kernel costs more than a search, and most opened files are cited
by nothing. So it first looks for the file's name in the raw bytes of the
record files, using the standard library only. A name YAML might escape or
quote skips that check. Recall then decides what cites the file, so the check
can cost time but cannot hide a memory recall would find, except one whose
source is sealed in a sidecar, which this hook never shows.

What a context was shown is kept as digests in `.local/shown/`, one file per
session or subagent, apart from read receipts because that module can be off.
A compaction adds a reset line. If the log cannot be written, nothing is shown,
since the same text would repeat at every open. Two calls can overlap, so each
logs its digests with a tag of its own and shows only those it logged first. No
call waits on a lock. The last 1 MiB of the log counts. Because the log comes
first, a hook killed before it prints loses that showing until a compaction. A
read receipt is written only after the text is handed over.

## Sources that moved and claims that return

A frame names the sources that did not match (`unmatched_sources`: locator,
selector and reason, at most three in text). It never shows their text, which
would put unlabelled source content inside a record's own frame.

`review.amend_sources` lets an `amend` replace a source instead of adding one.
It needs all of these: the old file is missing from the working tree, the new
span has the old source's stored digest, exactly one source fits, and it is not
the file a pointer reads. A source root that cannot be read counts as nothing
missing. The gate decides this when the amend is proposed and keeps it in the
item as `moves`, which the item's digest covers and a runtime cannot supply.
The review shows it, and apply replaces those files and no others. If one of
them came back after review, apply refuses the item.

The `rot` curator proposes that amend itself (`relocate.py`). Only the stored
digest says what the text was, so it compares digests: each heading's section
for a `heading` selector, each run of as many lines for a `lines` selector, and
the same selector for any kind in a renamed file. A rename is a file added with
the missing file's blob in the staged changes or in the newest commit that
deleted it, followed for up to five renames. A rename made only inside a merge
commit is not seen. Files opened for this count
against `curation.source_reads`. One place becomes an amend, several become a
flag that names up to five, and a missing file with none becomes a flag. An
amend still waiting for a decision is not proposed again. When a record cites
one file twice, an amend replaces the source whose digest matches. The
curator first works out the amend as apply will, and flags a move that would
not replace the source it was found for, as when two sources hold one text. A pass with no source reads left says
so, and does not say the text was not found.

`review.moved_text` shows what surrounds a moved source, before and now: the
headings above it and two lines on each side. The old text comes from the
newest of the file's last 20 commits where the old selector still finds the
stored digest. It is read each time an open item is shown and stored nowhere,
because no digest covers it. A file holding a credential shape shows none of
its lines, and a sensitive memory shows nothing.

`Store.superseded_claim_note` warns when a new capture repeats the claim of a
superseded record, under any subject. It uses the comparison that refuses a
retracted claim, so reworded text is not caught. It never refuses, because a
fact can change back. A sensitive capture gets no note. An inbox draft shows
it in the review plan, inside the digest the person confirms.

`recall --path` filters on the locator a record stores, before scoring, over
the same eligible records as any other search. It opens no extra file.

## What a session saved after it saw a memory

A capture's `created_by.run_id` is caller input, so it cannot be matched to a
read receipt's session. `Store.capture` instead appends `{"id", "saved": true}`
to the same `.local/reads/<session>.jsonl` once its commit succeeds. A session
id therefore never enters Git. The position in the file is the only order, so
receipts still carry no time. `read_receipts.rows` skips these lines: load
counts and cost estimates do not change. An earlier version reads them as
damaged lines and ignores them.

`why` lists the ids saved after a load or save of the record in question, with
each record's current status. Inbox apply keeps a draft's id, so the line stays
good after approval and apply does not add one for the person's session. The
list marks nothing and has no authority.
