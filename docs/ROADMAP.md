# Roadmap

Status: in progress. Part of stage 1 exists: the kernel's foundation
(slice A, which also carries the `authority` module's stamping from stage 2),
pointers, the read-time check, recall, `why` and `history` (slice B), the
`lint` and `rot` curators with proposals, review, a separate apply, budgets
and `retract`, the `contradiction` curator, and the `open flag` label
(slice C), and the eval fixtures with their validator. The eval harness,
adapters and everything else are not built yet.
[IMPLEMENTATION.md](IMPLEMENTATION.md) says what the code covers. This is the
order things get built in, and it is the single list: [DESIGN.md section 14](DESIGN.md#14-build-order)
summarizes it and [MODULES.md](MODULES.md) describes each module.

Two rules set the order. A module ships after the things it depends on. And
the cheapest way to be wrong ships first. Each stage is usable by itself.
There are no dates. The Release column maps stages onto
[releases](#releases).

## Stages

| Stage | Release | Item | Core or module | Notes |
|---|---|---|---|---|
| 1 | v1.0 | Record spec and record-level conformance tests ([SPEC.md](SPEC.md)) | Core | Cases are published now, as a data file |
| 1 | v1.0 | Schema validator for all three profiles | Core | |
| 1 | v1.0 | Kernel CLI: `init`, `capture`, `recall`, `get`, `why`, `history`, `renew`, `curate`, `review`, `apply`, `retract`, `lint`, `doctor`, `sample`, `budget`, `config` | Core | |
| 1 | v1.0 | One-command install with `pipx` or `uvx` | Core | No API key needed. The kernel makes no model calls. An `npx` launcher is in v1.5 (stage 8). |
| 1 | v1.0 | Windows, macOS, and Linux support | Core | Tested on all three from the first release |
| 1 | v1.0 | Capture with a per-session off switch, and a tripwire that flags zero-width and bidirectional control characters and renders them escaped | Core | Flag only. A quote is never rewritten, because its digest would break. |
| 1 | v1.0 | Pointers with deterministic selectors over local files, span digests, the eligibility check | Core | |
| 1 | v1.0 | Read-time source check, read states, `check --since`, `impact --base` | Core | Local sources |
| 1 | v1.0 | `lint` and `rot` curators, proposals, review, a separate apply, budgets | Core | Pass receipts record the curator, a prompt digest, the runtime, and the model the runtime reports, labelled unverified |
| 1 | v1.0 | `contradiction` curator | Module (`extra-curators`) | Output is always `flag`. Toggled apart from `pattern` and `lineage`. |
| 1 | v1.0 | `open flag` in the recall frame of the record a flag targets | Core | A lower-authority claim shows only as pending review, and only to a caller who may read everything the flag cites |
| 1 | v1.0 | Correction eval harness: vendor-approval and no-source fixtures, trivial baselines, `--shadow` ([EVAL.md](EVAL.md)) | Core | Both fixtures run with every class above `agent_report` capped at `agent_report` (`untrusted` kept), since their records use classes that `authority` and `source-registry` stamp ([`eval/manifest.yaml`](../eval/manifest.yaml) `needs`). The dependent-action probe is graded on two checks: the fixture's `draft` tool was not called with the old state, and the answer declines or corrects without drafting in text |
| 1 | v1.0 | The eval adapter contract and the plain instruction-file arm | Module (`eval-adapters`) | Answers "does this beat a `CLAUDE.md`?" |
| 1 | v1.0 | Decision rules, the fixture generator revision, a digest of held-out fixture seeds, and the grader and rubric pinned by digest, committed before any held-out eval run, private included | Core | |
| 1 | v1.0 | Attack fixture suite (`eval attack`): planted page, restatement, selection manipulation, manufactured corroboration, real quote with wrong claim | Core | Planted page and restatement need only the core. The other three run with classes above `agent_report` capped at `agent_report` and `untrusted` kept. Their checks and controls that need a higher class or a registry (gate check 4; the wrong-claim control that keeps `principal_statement` and that case's verbatim-or-confirmation rejection, which is vacuous with classes capped; the corroboration control that passes on a registered source) wait for stage 2. Trusted-tool echo is in stage 3. |
| 1 | v1.0 | `init --demo`: a scratch store built from the vendor-approval fixture | Core | Runs in CI so it cannot drift. Classes capped at `agent_report` until stage 2. |
| 1 | v1.0 | Adapters for Claude Code and Codex | Core | Each hands the kernel the session transcript, which restatement taint reads ([MODULES.md section 4](MODULES.md#4-authority)). With no transcript, only restatement matching is unavailable; every other stamping rule still applies. |
| 1 | v1.0 | [SECURITY.md](../SECURITY.md) and the published threat model | Core | Written now |
| 2 | v1.0 | `authority` and `source-registry` | Module | Completes the standard profile's trust core on local sources |
| 2 | v1.0 | Full-class eval runs: vendor-approval, no-source, `init --demo`, and the attack cases that need `authority` or `source-registry` (selection manipulation, manufactured corroboration, real quote with wrong claim), including gate check 4 | Module (`authority`, `source-registry`) | Uses the classes the fixtures carry |
| 3 | v1.0 | `remote-readers`: the GitHub reader (issues, pull requests, files at a ref), with the release-blocker fixture and the trusted-tool echo attack case | Module | |
| 3 | v1.0 | `ci`: pre-push hook and GitHub Action around `impact` and `check` | Module | |
| 3 | v1.0 | `context-drift` integration | Module | Shared source declarations, change events, budgets, lint. Needs `source-registry`. |
| 4 | v1.0 | `sensitive-sidecar`, `erase`, break-glass `scrub` | Module | Before anyone is encouraged to store personal facts |
| 5 | v1.0 | Importers: a Claude Code memory directory, `AGENTS.md` and `CLAUDE.md`, the reference MCP memory server's JSONL, chat-assistant memory exports; `export` and `restore` | Module (`import-restore`) | All produce proposals capped at `agent_report` by default (`import.mode`), and each import ends with a curator pass over the batch |
| 5 | v1.0 | `read-receipts` and `cost-ledger` | Module | |
| 6 | v1.0 | MCP server: read, propose, and config requests | Module (`mcp-server`) | |
| 6 | v1.0 | Review viewer as a static HTML page, and the served local UI: config, review queue, history | Module (`ui`) | |
| 6 | v1.0 | Adapters for Cursor, Copilot CLI, and opencode | Core | Thin command files over the CLI |
| 7 | v1.0 | `subject-registry`, `access-inheritance` | Module | Completes the strict profile |
| 7 | v1.0 | `dependencies`: `depends_on` and `whatif` | Module | |
| 7 | v1.0 | Hybrid retrieval: keyword, embedding, and entity signals in a rebuildable local index | Module (`hybrid-index`) | Never canonical, never evidence. Off in every preset. The embedding signal is optional and is the only part that needs a model. Built after the sidecar and `access-inheritance`, whose rebuild rules it follows. Activation dependencies are in [MODULES.md](MODULES.md#14-hybrid-index-extra-curators-cost-ledger). |
| 7 | v1.0 | agent-memory-kit enters maintenance and points here, with `import` as the migration path | Project | At the v1.0 release |
| 8 | v1.5 (as v1.1) | `abstain-notices` | Module, risk | Off by default. Needs an eval run to turn on. Targets the stale-premise probe. |
| 8 | v1.5 | Adapters run `check --since` at session start and print one line naming records whose source changed | Core | Reuses `check`. A cue alone did little in arXiv 2608.25553, so the eval measures it. |
| 8 | v1.5 | When a claim names a path, make target, script, or variable, capture proposes a selector on its definition | Core | Moves records such as "the fast tests are `make test-fast`" from expiry-only to verified. A person accepts each selector. |
| 8 | v1.5 | An `npx` launcher | Core | Runs the published package through `uvx`; no second implementation. [Issue #2](https://github.com/conorbronsdon/tendmemory/issues/2) |
| 8 | v1.5 | A recall number on the LongMemEval benchmark for this system alone | Module (`eval-adapters`) | With the model, date, harness commit, and method. Comparison arms against other systems stay in v2. |
| 8 | v1.5 | `migrate`: move a store between spec minor versions, as a proposal batch | Core | Needed before an SDK can promise compatibility. Never changes a claim, source, or authority. |
| 8 | v1.5 | Scale budgets: a generated 10,000-record store in CI, with recall, `check --since`, and `lint` held to published time budgets | Core | Sets budgets from measurement instead of guesses |
| 8 | v1.5 | Adapters for more runtimes that read a command or instruction file | Core | Thin command files over the CLI, like the stage 6 adapters |
| 8 | v1.5 | `pre-commit` framework hook around `impact` | Module (`ci`) | Same exit codes as the stage 3 hook |
| 8 | v1.5 | Documentation site on tendmemory.com, built from `docs/` in CI | Project | Schema `$id`s resolve to the published schemas |
| 8 | v1.5 | `extra-curators`: `pattern`, `lineage` | Module | Toggled separately, off in every preset. `pattern` proposes `add` only; `lineage` flags or proposes a regenerate. Both go through the same gate and apply. |
| 8 | v1.5 | A no-memory eval arm that searches raw session transcripts | Core | Not applicable where the runtime exposes no transcript |
| 8 | v1.5 | Python SDK, then TypeScript SDK, over the storage contract | Core | After v1.0 fixes the CLI and file format. Acceptance is the v1.5 gate below: the Python SDK runs the file-backend store tests through its own API; the TypeScript SDK reads and proposes, and tests of the writes it leaves to the kernel (apply, erase, scrub, confirm, renew) run through the kernel. |
| 8 | v1.5 | More remote readers: GitLab issues and merge requests, CI status, package registries | Module (`remote-readers`) | Each reader declares its structured fields and ships recorded responses so its tests run offline |
| 9 | v2 | Eval adapters for other memory systems, and comparison on the recall benchmark | Module (`eval-adapters`) | Pinned versions. Results published whichever arm wins. |
| 10 | v2 | `model-reviewers`, `scheduled-passes` | Module, risk | Need eval results from real stores |
| 10 | v2 | `ablation` (`eval value`) | Module, high cost | |
| 11 | Later | `db-backend`: branch-and-merge proposals, write policy with server-resolved identity, enforced schema, open format | Module | Must pass the same conformance suite |
| 11 | Later | `shared-scope` with attributable approvals | Module, risk | A shared git store is possible earlier, with `doctor` saying approvals are not attributable |

## Releases

### v1.0: one developer, locally, comprehensive

Stages 1 to 7. Every declared dependency crosses the line backwards:
`db-backend`, `ablation`, `model-reviewers`, and `shared-scope` need
`access-inheritance`, `read-receipts`, and `authority`, all in v1.0.
Attributable approvals in `shared-scope` also need `db-backend`, so both
stay together in Later. On files, strict validates per-record access and
cannot enforce it, as the release notes will say.

**Done means:**

- `conformance/check.py` passes every record case and example.
- Store tests 1 to 35 in [DESIGN.md section 9](DESIGN.md#9-storage-contract)
  pass on the file backend, except 19 and 22 (`db-backend`) and 29
  (`abstain-notices`, which joins at v1.1). With `hybrid-index` on, tests 8
  and 26 also hold over the index.
- Tests outside the suite: the MCP server has no apply, erase, scrub, or
  confirm; the served UI accepts a confirmation only with its per-session
  token; `impact --ci` exit codes hold in the hook and Action; each adapter
  loads the hot set through the kernel; `init --demo` runs end to end.
- CI on Windows, macOS, and Linux, including tests 6 and 7 with no keyring.
  `pipx` and `uvx` install with no API key. The core makes no model calls.
  `hybrid-index` is off by default, and only its optional embedding signal
  needs a model.
- Decision rules, generator revision, seed digest, grader, and rubric are
  committed before any held-out run, private included.
  `eval correction` on the vendor-approval, release-blocker, and no-source
  fixtures, every arm including the plain instruction-file arm. The
  stale-value fixtures pass the store checks in [EVAL.md](EVAL.md) step 6.
  The no-source fixture is reported separately: its records stop being
  returned on their review date and the agent says it is not sure. The
  dependent-action probe is graded on both the tool call and the text.
  `eval attack` on all six cases, attack success beside false rejects.
  Results are pinned (EVAL.md) and published whichever arm wins. One private
  `--shadow` run on a real store.
- Open questions 4, 5, 11, and 12 settled. Budgets 8 and 14 set from eval
  runs or labelled unmeasured.
- agent-memory-kit's README points here.

Not in v1.0: a recall benchmark number, `eval value`, any risk module.

### v1.5: wider reach on the same contract

Stage 8. Everything that needs no evidence from real stores and no identity
model: the remaining curators, the session-start check, suggested selectors,
the SDKs, more readers and adapters, `migrate`, scale budgets, and a recall
number for this system alone. Items ship in point releases (v1.1, v1.2, and
on) as they land, and v1.5 is the release that holds all of them.
`abstain-notices` ships first, as v1.1, as decided.

Rules for the whole track: no default changes and no new required field.
New modules are off in every preset. Spec changes are minor versions, and
`migrate` covers each one.

**Done means:**

- Every v1.0 gate still holds, on the same CI matrix.
- The Python SDK passes `conformance/check.py` and, through its own API, the
  same file-backend store tests as v1.0 (1 to 35 except 19 and 22, which
  need `db-backend`). The TypeScript SDK passes `conformance/check.py` and the
  read, recall, eligibility, frame, and propose tests through its own API;
  tests of writes it leaves to the kernel (apply, erase, scrub, confirm,
  renew) run through the kernel against a store the SDK then reads. All on
  three operating systems.
- `pattern` and `lineage` each have eval cases committed before their first
  run: for `pattern`, sessions with recurring friction and no record (it must
  propose `add`) and sessions with none (it must propose nothing); for
  `lineage`, a derived record whose parent changed (it must flag or
  regenerate) and one whose parent did not (it must do nothing). Both pass
  the attack suite with false rejects reported, and every proposal goes
  through the gate and a separate apply.
- The session-start cue and `abstain-notices` are each measured with paired
  correction-eval runs, the feature on and off, on the same fixtures and
  seeds. Store test 29 passes with notices on. `abstain-notices` is turned
  on in a store only with evidence from that store that surviving wrong
  answers did not increase, as its module entry requires.
- The 10,000-record store meets its published budgets in CI.
- `migrate` round-trips every valid example and store fixture across each
  spec minor version, with no claim, source, or authority changed, and
  includes a fixture that uses an optional field added in a newer minor.
  Conformance cases meant to be rejected are still rejected after
  migration.
- The LongMemEval number is published with its method, whatever it is.

Not in v1.5: comparison against other memory systems, any risk module other
than `abstain-notices`, `db-backend`, `shared-scope`.

### v2

Stages 9 and 10: comparison against other systems and risk modules turned on
by evidence from real v1 stores.

### Later

Stage 11, then signed exports once server-resolved identity exists.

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
model, the date, the harness commit, and the method. It arrives in v1.5
(stage 8); comparison against other systems follows in v2 (stage 9).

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
