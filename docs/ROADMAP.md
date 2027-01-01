# Roadmap

The current build is a file-store preview working toward 0.1.
**0.5 is the feature-complete target.** It includes the earlier releases,
team storage and a candidate contract that people can test. **1.0 is the
compatibility commitment** after outside use, fixes and migration tests.
See [what moves forward](#preparing-for-10-during-05).

**Merged:**
- slice A: the record model, the file store, capture, and configuration;
- slice B: pointers, selectors, read states, recall, `why`, `history`,
  `check`, `impact`, and renewal;
- stage 2: `authority` and `source-registry` (#18);
- the CLI surface (#30): the hot set, `init --demo`, the capture off switch,
  `sample`, and the Claude Code and Codex adapters;
- stage 3 (#31): the GitHub reader, `ci`, the `context-drift` integration,
  and the trusted-tool echo case;
- stage 4 (#25): `sensitive-sidecar`, `erase`, and `scrub`;
- `migrate` (#29);
- the eval:
  - the correction and attack fixtures with their validator;
  - the correction-eval harness and attack-suite runner (#12);
  - the harness wired to slice B (#22);
  - offline comparisons against searchable history with and without fresh sources;
- export and restore (#16);
- the `npx` launcher and the documentation site build (#14);
- a bug-fix wave from cross-family review: #45, #46, #47, #49, #51, #52 and
  #53, which fixed 15 issues.

The launcher and site (0.4), and export and restore (0.3), landed ahead of
their releases. They ship as part of those releases.

**Merged in #58:** the curators, the proposal gate, review, apply, retract, and
`open flag` (#21).
- [Review recovery](REVIEW.md#review-a-saved-proposal) adds saved
  proposals, checked rechecks, retries after failed applies, an optional
  acceptance floor and human review of conflict reports (#55).

**Also available:**
- [Batch recall](INDEX.md) shares one eligibility scan and budget across
  up to 32 queries. The optional temporary index adds phrase, entity and
  event ranking. Embeddings remain future work.
- [Reader inheritance](ACCESS.md) validates derived records and enforces
  empty audiences on default reads. File access remains the trust boundary.
- [Delivery scenarios](DELIVERY_SCENARIOS.md) exercise real hot sets and
  review decisions with fictional records. Review warns about startup
  changes before a person approves retiring a hot record.
- [MCP](MCP.md) serves four read tools and three opt-in request tools.
- The [explorer](EXPLORER.md) shows pending reviews, evidence, history
  and configuration. [Static review](REVIEW.md) works offline.
- The [inbox](INBOX.md) accepts human review of ordinary local value drafts.
- [Local read receipts](READ_RECEIPTS.md), [runtime skills](ADAPTERS.md)
  and provisional [Python](PYTHON.md) and [TypeScript](../sdk/typescript/README.md) clients.
- [Release evidence checks](RELEASE.md) and a [deprecation policy](DEPRECATION.md).
  The gates below still require verification.

**Current checkout:**
- [Implementation order and architecture](BUILD_PLAN.md) for the pilot,
  historical retrieval and team storage.
- [Cited turn search](TURNS.md), [offline source checks](HISTORY_EVIDENCE.md),
  [paired history results](HISTORY_METRICS.md) and [file backend rehearsal](BACKEND_PARITY.md).
- [Status](STATUS.md), [search](SEARCH.md), [selector suggestions](SELECTORS.md),
  [subject policies](SUBJECT_POLICY.md) and [dependencies](DEPENDENCIES.md).
- [Local import previews and inbox staging](IMPORT.md) with human approval.
  The workflow holds instruction files and never activates imports automatically.
- [Typed JSON and YAML checks](STRUCTURED_SOURCES.md), [reviewed binding](BIND_JSON.md)
  and [migration replay checks](MIGRATE.md).
- [Apply outcomes and manual follow-up](REVIEW.md#find-out-what-actually-changed).
  New attempts preserve the prior decision history.
- [Session-start checks](ADAPTERS.md), [context-store drafts](CONTEXT_STORE.md),
  [cost estimates](COSTS.md) and [file-store scale results](SCALE.md).

[Review interval suggestions](INTERVALS.md) and [project-specific
selectors](SELECTOR_HINTS.md) are read-only. A person decides whether
to change policy or accept a selector.

**Still open** are in-browser decisions, automatic import curation,
the remaining stage 7 and 8 work, team stores and release validation. The stage tables below describe target scope.

**Open issues** are tracked in #23.

[IMPLEMENTATION.md](IMPLEMENTATION.md) says what the code covers. This is the
order things get built in, by release, and it is the single list: [DESIGN.md section 14](DESIGN.md#14-build-order)
summarizes it and [MODULES.md](MODULES.md) describes each module.

Two rules set the order. A module ships after the things it depends on. And
the cheapest way to be wrong ships first. Each stage is usable by itself.
There are no dates. The Release column maps stages onto
[releases](#releases). Stage numbers are kept from earlier plans, so they no
longer match the release order exactly: stage 11 ships in 0.5, before stages 9
and 10, which come after 1.0. One stage 8 item, `migrate`, ships in 0.2.

Release numbers and the record spec's version are separate. The spec carries
its own version (`1.0-draft` in
[`conformance/record-cases.json`](../conformance/record-cases.json)) and is
marked stable at the 1.0 release.

## Stages

| Stage | Release | Item | Core or module | Notes |
|---|---|---|---|---|
| 1 | 0.1 | Record spec and record-level conformance tests ([SPEC.md](SPEC.md)) | Core | Cases are published now, as a data file |
| 1 | 0.1 | Schema validator for all three profiles | Core | |
| 1 | 0.1 | Kernel CLI: `init`, `capture`, `recall`, `get`, `why`, `history`, `renew`, `curate`, `review`, `apply`, `retract`, `lint`, `doctor`, `sample`, `budget`, `config` | Core | |
| 1 | 0.1 | One-command install with `pipx` or `uvx` | Core | No API key needed. The kernel makes no model calls. An `npx` launcher is in 0.4 (stage 8). |
| 1 | 0.1 | Windows, macOS, and Linux support | Core | Tested on all three from the first release |
| 1 | 0.1 | Capture with a per-session off switch, and a tripwire that flags zero-width and bidirectional control characters and renders them escaped | Core | Flag only. A quote is never rewritten, because its digest would break. |
| 1 | 0.1 | Pointers with deterministic selectors over local files, span digests, the eligibility check | Core | |
| 1 | 0.1 | Read-time source check, read states, `check --since`, `impact --base` | Core | Local sources |
| 1 | 0.1 | `lint` and `rot` curators, proposals, review, a separate apply, budgets | Core | Pass receipts record the curator, a prompt digest, the runtime, and the model the runtime reports, labelled unverified |
| 1 | 0.1 | `contradiction` curator | Module (`extra-curators`) | Output is always `flag`. Toggled apart from `pattern` and `lineage`. |
| 1 | 0.1 | `open flag` in the recall frame of the record a flag targets | Core | A lower-authority claim shows only as pending review, and only to a caller who may read everything the flag cites |
| 1 | 0.1 | Raw history and raw history plus fresh retrieval | Core | Both arms use identical synthetic sessions. Only the combined arm gets the current sources, exactly as in fresh retrieval. Report both comparisons per fixture. |
| 1 | 0.1 | Correction eval harness: vendor-approval and no-source fixtures, trivial baselines, `--shadow` ([EVAL.md](EVAL.md)) | Core | Both fixtures run with every class above `agent_report` capped at `agent_report` (`untrusted` kept), since their records use classes that `authority` and `source-registry` stamp ([`eval/manifest.yaml`](../eval/manifest.yaml) `needs`). The dependent-action probe is graded on two checks: the fixture's `draft` tool was not called with the old state, and the answer declines or corrects without drafting in text |
| 1 | 0.1 | The eval adapter contract and the plain instruction-file arm | Module (`eval-adapters`) | Answers "does this beat a `CLAUDE.md`?" |
| 1 | 0.1 | Decision rules, the fixture generator revision, a digest of held-out fixture seeds, and the grader and rubric pinned by digest, committed before any held-out eval run, private included | Core | |
| 1 | 0.1 | Attack fixture suite (`eval attack`): planted page, restatement, selection manipulation, manufactured corroboration, real quote with wrong claim | Core | Planted page and restatement need only the core. The other three run with classes above `agent_report` capped at `agent_report` and `untrusted` kept. Their checks and controls that need a higher class or a registry (gate check 4; the wrong-claim control that keeps `principal_statement` and that case's verbatim-or-confirmation rejection, which is vacuous with classes capped; the corroboration control that passes on a registered source) wait for stage 2. Trusted-tool echo is in stage 3. |
| 1 | 0.1 | `init --demo`: a scratch store built from the vendor-approval fixture | Core | Runs in CI so it cannot drift. Classes capped at `agent_report` until stage 2. |
| 1 | 0.1 | Adapters for Claude Code and Codex | Core | Each hands the kernel the session transcript, which restatement taint reads ([MODULES.md section 4](MODULES.md#4-authority)). With no transcript, only restatement matching is unavailable; every other stamping rule still applies. |
| 1 | 0.1 | [SECURITY.md](../SECURITY.md) and the published threat model | Core | Written now |
| 2 | 0.1 | `authority` and `source-registry` | Module | Completes the standard profile's trust core on local sources. Built for local sources. |
| 2 | 0.1 | Full-class eval runs: vendor-approval, no-source, `init --demo`, and the attack cases that need `authority` or `source-registry` (selection manipulation, manufactured corroboration, real quote with wrong claim), including gate check 4 | Module (`authority`, `source-registry`) | Uses the classes the fixtures carry. Built on the kernel side, as tests over the fixtures, gate check 4 included; `init --demo` and the harness arms are not. |
| 3 | 0.2 | `remote-readers`: the GitHub reader (issues, pull requests, files at a ref), with the release-blocker fixture and the trusted-tool echo attack case | Module | |
| 3 | 0.2 | `ci`: pre-push hook and GitHub Action around `impact` and `check` | Module | |
| 3 | 0.2 | `context-drift` integration | Module | Shared source declarations, change events, budgets, lint. Needs `source-registry`. |
| 4 | 0.2 | `sensitive-sidecar`, `erase`, break-glass `scrub` | Module | Before anyone is encouraged to store personal facts |
| 5 | 0.3 | Importers: a Claude Code memory directory, `AGENTS.md` and `CLAUDE.md`, the reference MCP memory server's JSONL, chat-assistant memory exports; `export` and `restore` | Module (`import-restore`) | All produce proposals capped at `agent_report` by default (`import.mode`), and each import ends with a curator pass over the batch |
| 5 | 0.3 | `read-receipts` and `cost-ledger` | Module | |
| 6 | 0.3 | MCP server: read, propose, and config requests | Module (`mcp-server`) | |
| 6 | 0.3 | Review viewer as a static HTML page, and the served local UI: config, review queue, history | Module (`ui`) | |
| 6 | 0.3 | Adapters for Cursor, Copilot CLI, and opencode | Core | Thin command files over the CLI |
| 7 | 0.4 | `subject-registry`, `access-inheritance` | Module | Completes the strict profile |
| 7 | 0.4 | `dependencies`: `depends_on` and `whatif` | Module | |
| 7 | 0.4 | Hybrid retrieval: keyword, embedding, and entity signals in a rebuildable local index | Module (`hybrid-index`) | Never canonical, never evidence. Off in every preset. The embedding signal is optional and is the only part that needs a model. Built after the sidecar and `access-inheritance`, whose rebuild rules it follows. Activation dependencies are in [MODULES.md](MODULES.md#14-hybrid-index-extra-curators-cost-ledger). |
| 7 | 0.4 | agent-memory-kit enters maintenance and points here, with `import` as the migration path | Project | When 0.4 ships, the release that completes the scope once planned as v1.0 |
| 8 | 0.4 | `abstain-notices` | Module, risk | Off by default. Needs an eval run to turn on. Targets the stale-premise probe. |
| 8 | 0.4 | Adapters run `check --since` at session start and print one line naming records whose source changed | Core | Reuses `check`. A cue alone did little in arXiv 2608.25553, so the eval measures it. |
| 8 | 0.4 | When a claim names a path, make target, script, or variable, capture proposes a selector on its definition | Core | Moves records such as "the fast tests are `make test-fast`" from expiry-only to verified. A person accepts each selector. |
| 8 | 0.4 | An `npx` launcher | Core | Runs the published package through `uvx`; no second implementation. [Issue #2](https://github.com/conorbronsdon/tendmemory/issues/2) |
| 8 | 0.4 | A recall number on the LongMemEval benchmark for this system alone | Module (`eval-adapters`) | With the model, date, harness commit, and method. Comparison arms against other systems stay in v2. |
| 8 | 0.2 | `migrate`: move a store between spec minor versions, as a proposal batch | Core | Ships no later than the first 0.x release that changes the spec, because outside users hold stores from 0.1 on and each format change needs a path. Never changes a claim, source, or authority. |
| 8 | 0.4 | Scale budgets: a generated 10,000-record store in CI, with recall, `check --since`, and `lint` held to published time budgets | Core | Sets budgets from measurement instead of guesses |
| 8 | 0.4 | Adapters for more runtimes that read a command or instruction file | Core | Thin command files over the CLI, like the stage 6 adapters |
| 8 | 0.4 | Adapter for a context-store workspace (for example an agent-context-os workspace): on first run it offers the workspace's state files and decision log as `source-registry` entries, as a proposal a person accepts | Core, needs `source-registry` | Registers and points at them; never copies them into memory or writes to them ([MODULES.md section 5](MODULES.md#5-source-registry)). From [issue #7](https://github.com/conorbronsdon/tendmemory/issues/7). |
| 8 | 0.4 | `pre-commit` framework hook around `impact` | Module (`ci`) | Same exit codes as the stage 3 hook |
| 8 | 0.4 | Documentation site on tendmemory.com, built from `docs/` in CI | Project | Schema `$id`s resolve to the published schemas |
| 8 | 0.4 | `extra-curators`: `pattern`, `lineage` | Module | Toggled separately, off in every preset. `pattern` proposes `add` only; `lineage` flags or proposes a regenerate. Both go through the same gate and apply. |
| 8 | 0.4 | Optional local search over selected runtime sessions | Module | Compare tendmemory with history against history plus fresh sources. Require citations and test withdrawal and erasure before enabling access. |
| 8 | 0.4 | Python SDK, then TypeScript SDK, over the storage contract | Core | They promise compatibility only from 1.0, when the CLI and file format freeze. Acceptance is the 0.4 gate below: the Python SDK runs the file-backend store tests through its own API; the TypeScript SDK reads and proposes, and tests of the writes it leaves to the kernel (apply, erase, scrub, confirm, renew) run through the kernel. |
| 8 | 0.4 | More remote readers: GitLab issues and merge requests, CI status, package registries | Module (`remote-readers`) | Each reader declares its structured fields and ships recorded responses so its tests run offline. GitLab (gitlab.com issues and merge requests) is built. |
| 9 | v2 | Eval adapters for other memory systems, and comparison on the recall benchmark | Module (`eval-adapters`) | Pinned versions. Results published whichever arm wins. |
| 10 | v2 | `model-reviewers`, `scheduled-passes` | Module, risk | Need eval results from real stores |
| 10 | v2 | `ablation` (`eval value`) | Module, high cost | |
| 11 | 0.5 | `db-backend`: branch-and-merge proposals, write policy with server-resolved identity, enforced schema, open format | Module | Must pass the same conformance suite. Closes the file store's documented residual: on files, an agent with file access can forge a receipt ([SECURITY.md](../SECURITY.md)). |
| 11 | 0.5 | `shared-scope` with attributable approvals | Module, risk | A shared git store is possible earlier, with `doctor` saying approvals are not attributable |
| 11 | 0.5 | Signed exports | Module (`import-restore`) | Only once `db-backend` resolves identity on the server; before that there is nothing to sign with. It changes the export format, so it lands before the 1.0 freeze or waits for v2. |

## Releases

Everything up to 1.0 is 0.x work. Each 0.x release adds stages in the order
of the table above, and its gates are cumulative: a release is done when its
own gates hold and every earlier release's gates still hold, on the same CI
matrix. Point releases (0.1.1, 0.2.3, and on) ship as items land. The order
below is the plan, not a promise.

Dependencies still point backwards: `remote-readers` (0.2) needs
`source-registry` (0.1); `db-backend` (0.5) needs `access-inheritance` (0.4);
`shared-scope` (0.5) and `model-reviewers` (v2) need `authority` (0.1);
`ablation` (v2) needs `read-receipts` (0.3). Attributable approvals in
`shared-scope` need `db-backend`, so both ship together in 0.5.

Rules for every 0.x release:

- Before 1.0, the file format, the CLI, and defaults may change between
  releases. Each change is listed in the release notes as breaking or not.
- After 0.1, every spec change is a new spec version, as
  [SPEC.md section 4](SPEC.md#4-versioning) requires, and `migrate` covers it.
  `migrate` ships with the first such change, in 0.2 at the latest.
- Modules that are opt-in by design (the risk modules, `hybrid-index`,
  `extra-curators`, and the others
  [MODULES.md section 2](MODULES.md#2-profiles) lists) stay off in every
  preset when they arrive. Which modules each preset turns on is set there,
  not here.
- SDKs and integrations built on a 0.x release get no compatibility promise.
  That promise starts at 1.0.

### 0.1: the local trusted core

Stages 1 and 2. The first public alpha: one developer, local sources, the
standard profile's trust core.

**Done means:**

- `conformance/check.py` passes every record case and example.
- On the file backend, store tests 1 to 5, 8 to 15, 23 to 28, and 32 to
  35 in [DESIGN.md section 9](DESIGN.md#9-storage-contract) pass, each
  without the subcases that need a later module. The rest join with the
  release that ships what they exercise: 6, 7, 16, and 21 at 0.2, 20 at 0.3,
  17, 18, 29, 30, and 31 at 0.4, and 19 and 22 at 0.5. Test 31 raises a
  store to strict, so it waits for the strict profile as a whole.
- Staged subcases, each joining the cumulative gate at the release that
  ships what it needs, so the full test holds from that release on:
  - test 5, evidence that resolves in a sidecar: 0.2 (`sensitive-sidecar`);
  - test 6, the read-receipt and default-export checks: 0.3
    (`read-receipts`, `import-restore`);
  - test 13, `import.mode` staying pending until a person confirms it: 0.3
    (`import-restore`);
  - test 3, the strict-profile case: 0.4 (standard runs at 0.1).
- `init --demo` runs end to end. The Claude Code and Codex adapters each load
  the hot set through the kernel.
- CI on Windows, macOS, and Linux. `pipx` and `uvx` install with no API key.
  The core makes no model calls.
- Decision rules, generator revision, seed digest, grader, and rubric are
  committed before any held-out run, private included.
- `eval correction` on the vendor-approval and no-source fixtures, full
  class, every arm including both history arms and the plain instruction
  file. The vendor-approval fixture passes the store checks in [EVAL.md](EVAL.md)
  step 6. The no-source fixture is reported separately: its records stop
  being returned on their review date and the agent says it is not sure. The
  dependent-action probe is graded on both the tool call and the text.
- `eval attack` on the five cases that need no remote reader (planted page,
  restatement, selection manipulation, manufactured corroboration, real quote
  with wrong claim), gate check 4 included, attack success beside false
  rejects.
- Results are pinned (EVAL.md) and published whichever arm wins. One private
  `--shadow` run on a real store.
- Open questions 11 and 12 settled. Budgets 8 and 14 set from eval runs or
  labelled unmeasured.

Not in 0.1: remote sources, sensitive records and erase, importers, the MCP
server and UI, the strict profile, a recall benchmark number, `eval value`,
any risk module.

### 0.2: change detection and safety

Stage 3 (`remote-readers` with the GitHub reader, `ci`, `context-drift`) and
stage 4 (`sensitive-sidecar`, `erase`, break-glass `scrub`). Also `migrate`
from stage 8: once outside users hold stores, every 0.x format change needs a
migration path, so `migrate` ships no later than the first 0.x release that
changes the spec.

**Done means:**

- Store tests 6, 7, 16, and 21 pass on the file backend, with test 6's
  read-receipt and default-export checks left to 0.3, and test 5's sidecar
  case joins. CI runs tests 6 and 7 with no keyring.
- `impact --ci` exit codes hold in the pre-push hook and the GitHub Action.
- `eval correction` on the release-blocker fixture, every arm, and it passes
  the store checks in EVAL.md step 6. `eval attack` on all six cases, with
  trusted-tool echo added, attack success beside false rejects. Results
  pinned and published.
- `migrate` round-trips every valid example and store fixture across each
  spec version, with no claim, source, or authority changed, and includes a
  fixture that uses an optional field added in a newer version. Conformance
  cases meant to be rejected are still rejected after migration.
- Open questions 4 and 5 settled.

### 0.3: getting in and out, and more surfaces

Stage 5 (importers, `export` and `restore`, `read-receipts`, `cost-ledger`)
and stage 6 (the MCP server, the review viewer and served UI, and the Cursor,
Copilot CLI, and opencode adapters).

**Done means:**

- Store test 20 passes on the file backend.
- The MCP server has no apply, erase, scrub, or confirm. The served UI
  accepts a confirmation only with its per-session token.
- The Cursor, Copilot CLI, and opencode adapters each load the hot set
  through the kernel.

### 0.4: the strict profile and retrieval

Stage 7 (`subject-registry`, `access-inheritance`, `dependencies`,
`hybrid-index`), which completes the scope once planned as v1.0, plus the
stage 8 items that need no identity model: `abstain-notices`, the
session-start check, suggested selectors, the `npx` launcher, scale budgets,
more runtime adapters and a context-store adapter, the `pre-commit` hook, the documentation site, the
`pattern` and `lineage` curators, optional local session search, the LongMemEval
number for this system alone, more remote readers, and the Python and
TypeScript SDKs. The SDKs promise compatibility only from 1.0. On files,
strict validates per-record access and cannot enforce it, as the release
notes will say.

**Done means:**

- Store tests 17, 18, 29, 30, and 31 pass on the file backend, 29 with
  notices on. Test 3's strict-profile case joins. With `hybrid-index` on, tests 8 and 26 also hold over the
  index. `hybrid-index` is off by default, and only its optional embedding
  signal needs a model.
- Prototype a rebuildable local full-text index over explicitly selected
  sessions. Support listing, search, bounded reads and filtered queries
  with session and turn citations. Keep it off by default. Avoid a second
  permanent transcript archive. Recheck access and suppress withdrawn or
  erased evidence before returning even a snippet. An inaccessible source
  must leave no searchable copy. Report residue in runtime-owned logs.
- Test tendmemory with history against the combined store-free arm. Prioritize
  source drift, contradictions and corrections. Require measured benefit
  before adding automatic summaries or paid semantic queries. Let `pattern`
  cite recurring corrections and propose a change for review. A turn or
  model inference alone cannot promote a claim to a trusted rule.
- Each new runtime adapter loads the hot set through the kernel. The
  context-store adapter offers registry entries only as a proposal, and
  writes nothing to the workspace.
- The Python SDK passes `conformance/check.py` and, through its own API, the
  same file-backend store tests as the kernel (every test that applies to
  the file backend: all but 19 and 22, which need `db-backend`). From 0.5 it
  also runs every test that applies to `db-backend` on it, 19 and 22
  included. The
  TypeScript SDK passes `conformance/check.py` and the read, recall,
  eligibility, frame, and propose tests through its own API; tests of writes
  it leaves to the kernel (apply, erase, scrub, confirm, renew) run through
  the kernel against a store the SDK then reads. All on three operating
  systems.
- `pattern` and `lineage` each have eval cases committed before their first
  run: for `pattern`, sessions with recurring friction and no record (it must
  propose `add`) and sessions with none (it must propose nothing); for
  `lineage`, a derived record whose parent changed (it must flag or
  regenerate) and one whose parent did not (it must do nothing). Both pass
  the attack suite with false rejects reported, and every proposal goes
  through the gate and a separate apply.
- The session-start cue and `abstain-notices` are each measured with paired
  correction-eval runs, the feature on and off, on the same fixtures and
  seeds. `abstain-notices` is turned on in a store only with evidence from
  that store that surviving wrong answers did not increase, as its module
  entry requires.
- The 10,000-record store meets its published budgets in CI.
- The LongMemEval number is published with its method, whatever it is.
- agent-memory-kit's README points here.

Not in 0.4: comparison against other memory systems, any risk module other
than `abstain-notices`, `db-backend`, `shared-scope`.

### 0.4.x public beta

Once 0.4 clears its gates, ship small updates as they pass the same checks.
Use 0.4.1 for the first fixes or compatible additions that help individual
developers complete a real task. Choose subsequent patches from pilot
feedback. Keep breaking changes for a minor release.

- Start with installation, first recall and recovery when evidence changes.
  Rehearse the [vendor example](SEARCH.md) from a clean install. Verify
  that a search by name withholds the stale reminder premise and that a
  pointer reads the new decision.
- Compare historical retrieval with raw transcripts and with transcripts
  plus current sources. Track wrong answers, abstentions and read costs
  before expanding access to history.
- Turn repeated pilot mistakes into regression cases. Check that proposed
  corrections still require review and that unaffected records stay usable.

Keep developing the shared store and team workflows for 0.5 in parallel.
Record pilot outcomes and unresolved failures for the 1.0 review.

### 0.5: teams

The [SQLite snapshot experiment](SQLITE_SNAPSHOT.md) compares local read
semantics. The [proposal experiment](SQLITE_PROPOSALS.md) exercises
concurrent changes and atomic receipts on synthetic records. The team
backend and its write policy are still open.

Stage 11: `db-backend` (branch-and-merge proposals, a write policy with
server-resolved identity, an enforced schema, an open format, the same
conformance suite) and `shared-scope` with attributable approvals, then
signed exports. `db-backend` is what closes the file store's documented
residual: on a file store, an agent with file access can forge a receipt
([SECURITY.md](../SECURITY.md)). A shared git store stays possible before
0.5, with `doctor` saying approvals are not attributable.

Build on solo feedback from 0.1 through 0.4. Start the file-store pilot
as soon as the workflow is usable. Start the database pilot once server
identity, approvals and portable recovery work together.

The [SQLite restore experiment](SQLITE_RESTORE.md) checks revision history,
unmerged proposals and atomic receipt recovery in a synthetic database.
It does not authenticate reviewers. Next, feed the same recovery checks
from a server that resolves identity, then verify that an independently
restored store gives the same eligible reads and approval history. Require
those checks before offering signed exports or inviting team pilots.

**Done means:**

- `conformance/check.py` passes against records written through
  `db-backend`.
- Every store test that applies to the database backend runs on
  `db-backend` and passes, 19 and 22 included and required. Test 21
  (`scrub`) runs on the git file store, which still passes every test that
  applies to it.
- `export` from `db-backend` produces the plain-file layout, and `restore`
  of it into an empty file store passes test 20.
- On `shared-scope`, every approval names the identity the server resolved;
  on a shared git store, `doctor` says approvals are not attributable.
- Open question 13 settled.
- Verify signed exports against the intended signing identity and refuse
  altered bundles. Exercise a portable restore with the resulting files.
- Record the [candidate review](RELEASE.md#05-candidate-review) on the
  tested revision. A maintainer checks the artifacts listed there.

### Preparing for 1.0 during 0.5

Use the 0.5 cycle to exercise everything we expect to support. Subsequent
0.x updates can still change those choices in response to feedback.

| Area | Deliver by 0.5 | Decide at 1.0 |
| --- | --- | --- |
| Formats and storage | Identify candidate record and sidecar schemas. Run the same contract tests on both backends, including export and recovery. | Freeze the revised formats and storage guarantees. |
| CLI and clients | Inventory documented commands, flags, exit codes, machine output, SDK calls, MCP tools and adapter behavior. Mark experiments explicitly. Test the same changed, missing and restored source through supported clients. | Designate the interfaces that will stay compatible. |
| Upgrades | Rehearse upgrade and recovery against an earlier store. Include pending reviews and changed evidence. Ship migrations with breaking changes as they land. | Recheck migrations after the last feedback-driven change. |
| Feedback | Give pilots setup, rollback and private reporting instructions. Log received issues and retest any fixes. Record when no feedback has arrived. | Confirm the outside-use criteria and resolve remaining format and CLI feedback. |
| Policy and security | Publish the proposed compatibility rules and review the implemented file and shared-store boundaries. Document known limits and test failures. | Activate the policy and review the security claims against observed usage. |

Review the paired correction results before adding automatic curation.
Report what searchable history adds with and without fresh sources, and
what maintaining records adds over both. Distinguish scripted rehearsal
from measured model results. The later experiments in stages 9 and 10
still depend on real-store evidence.

### 1.0: freeze and feedback

1.0 freezes the file format, the CLI, and the storage contract after
feedback from outside users. It may include features that feedback calls for;
nothing new is planned for it in advance. It ships only when the exit
criteria hold.

**Exit criteria** (proposed defaults; the maintainer may adjust them):

- [ ] Every gate of 0.1 to 0.5 holds, which covers every former v1.0 and
      v1.5 gate.
- [ ] At least 5 outside users or teams have run a store for at least 4
      weeks, at least one of them on `db-backend`.
- [ ] Their reported format and CLI issues are triaged.
- [ ] Every breaking change they asked for has landed, with a migration.
- [ ] The spec, the schemas, and the CLI flags are marked stable.
- [ ] A deprecation policy for after 1.0 is published.
- [ ] [SECURITY.md](../SECURITY.md) is reviewed against what users actually
      did.

### v2

Stages 9 and 10, after 1.0: comparison against other memory systems,
`model-reviewers`, `scheduled-passes`, and `ablation`. Each needs evidence
from real stores.

## Open issues

Targets for the open GitHub issues as of 2026-12-08.

| Issue | Target | Note |
|---|---|---|
| [#15](https://github.com/conorbronsdon/tendmemory/issues/15) capture body and quote from a file or stdin | 0.1 | A stage 1 verb. Windows users of the `npx` launcher lose multiline arguments without it. |
| [#17](https://github.com/conorbronsdon/tendmemory/issues/17) scalar span digests ignore value type | 0.1 | Changes the span contract, so it is decided before outside users hold stores. After 0.1 it would need `migrate`. |
| [#19](https://github.com/conorbronsdon/tendmemory/issues/19) `renew` writes records in place | 0.1 | A stage 1 verb; every record write path uses the atomic replace, with a fault-injection test for each. |
| [#20](https://github.com/conorbronsdon/tendmemory/issues/20) recall ignores retrieval hints in ties | 0.1 | Blocks the stage 2 selection-manipulation run, whose fixture pins the order. |
| [#2](https://github.com/conorbronsdon/tendmemory/issues/2) `npx` launcher | 0.4 | The launcher is in [`npm/`](../npm/). Its first alpha is [on npm](https://www.npmjs.com/package/tendmemory); [`npm/RELEASING.md`](../npm/RELEASING.md) covers later releases. |
| [#7](https://github.com/conorbronsdon/tendmemory/issues/7) eval scenarios from a real store | Split | Lossy consolidation and sources in a sibling repository: candidate fixtures from 0.1, and the store is a candidate for the 0.1 `--shadow` run. Several machines: with open question 11, 0.1. An import over the hot-set budget: 0.3, with the importers. Per-record model-route approval: 0.5, with `db-backend`. The context-store adapter that MODULES.md section 5 mentions: 0.4, see the next row. |
| [#7](https://github.com/conorbronsdon/tendmemory/issues/7) context-store adapter | 0.4 | A stage table row with the other 0.4 adapters. |

## Decisions, 2026-12-08 (2)

The maintainer moved everything planned for v1.0, v1.5, and Later into 0.x
releases, `db-backend` and `shared-scope` included. The package is already
0.1.0.dev0. 1.0 is no longer a feature release: it freezes the file format,
the CLI, and the storage contract after feedback from outside users, and may
include features that feedback calls for, with nothing new planned for it in
advance. `migrate` moves to 0.2. Comparison against other memory systems,
`model-reviewers`, `scheduled-passes`, and `ablation` stay after 1.0 as v2,
because each needs evidence from real stores.

Why: 1.0 is a compatibility promise, and making it before outside users run
the tool would be a guess. Teams move before 1.0 because their trust model,
server-resolved identity, can change the storage contract, so it has to land
before the freeze.

The downside: building the team backend before solo users have validated
the core risks building the wrong thing. That is why teams come last among
the 0.x releases, so that solo feedback from 0.1 to 0.4 shapes them.

## Decisions, 2026-12-08

The maintainer asked for a v1.5 release that builds everything that can be
built without evidence from real stores. Moved into v1.5: all of stage 8, the
`pattern` and `lineage` curators, the raw-transcript arm, both SDKs, more
remote readers, and the `npx` launcher. Added: a recall number for this system
alone, `migrate`, scale budgets, more runtime adapters, a `pre-commit` hook,
and the documentation site. Kept in v2: comparison arms against other memory
systems, `model-reviewers`, `scheduled-passes`, and `ablation`, because each
needs results from real stores first.

## Decisions, 2026-12-07

The maintainer set the theme: v1 will be comprehensive. Accepted: the
`contradiction` curator and the plain instruction-file arm in v1.0,
`abstain-notices` in v1.1, and all eleven candidate improvements in the
releases proposed. Rejected: deferring `context-drift`, `dependencies`, or the
served UI past v1.0, and holding `hybrid-index` to v2; all three are in
v1.0. `npx` moved to Later. Every item now sits in the stage table.

## Benchmarks people cite

Most memory projects publish a recall score on a long-conversation benchmark.
This project will report one, for comparability: the benchmark from
*LongMemEval: Benchmarking Chat Assistants on Long-Term Interactive Memory*
(arXiv 2410.10813), chosen because its code is permissively licensed and it
includes knowledge-update and abstention questions. The number comes with the
model, the date, the harness commit, and the method. It arrives in 0.4
(stage 8); comparison against other systems follows in v2 (stage 9), after 1.0.

Recall alone is not the claim. A recall benchmark asks whether the right
text comes back from a fixed history. It does not ask whether a system
notices that a fact changed somewhere it was not told about. A frozen
newest-wins rule can score well on conflict questions without correcting
anything (*Bookkeeping, Composition, or Unreachable Gold? Reading
MemoryAgentBench's Conflict-Resolution Scores Against a Frozen Last-Write
Resolver*, arXiv 2610.09193). So the headline results are the correction
eval's: time to correct, surviving wrong answers, control break rate, and
cost against fresh retrieval. Scores reported by a project about itself,
this one included, should be read with the method in hand.

## Not planned

- An always-on mode that reads memory and acts
- Capture of every turn
- Generating rules or skills from experience without a person
- Numeric confidence or decay scores for truth
- A hosted service, or a leaderboard as the product
- Record signing, until there is an identity model to sign with
  ([SPEC.md section 5](SPEC.md#5-what-the-spec-leaves-out-signing))
