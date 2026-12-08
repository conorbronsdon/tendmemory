# Roadmap

Status: design phase. Nothing here is built. This is the order things get
built in, and it is the single list: [DESIGN.md section 14](DESIGN.md#14-build-order)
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
| 1 | v1.0 | Kernel CLI: `init`, `capture`, `recall`, `get`, `why`, `history`, `curate`, `review`, `apply`, `retract`, `lint`, `doctor`, `sample`, `budget`, `config` | Core | |
| 1 | v1.0 | One-command install with `pipx`, `uvx`, or `npx` | Core | No API key needed. The kernel makes no model calls. |
| 1 | v1.0 | Windows, macOS, and Linux support | Core | Tested on all three from the first release |
| 1 | v1.0 | Pointers with deterministic selectors over local files, span digests, the eligibility check | Core | |
| 1 | v1.0 | Read-time source check, read states, `check --since`, `impact --base` | Core | Local sources |
| 1 | v1.0 | `lint` and `rot` curators, proposals, review, a separate apply, budgets | Core | |
| 1 | v1.0 | Correction eval harness: vendor-approval and no-source fixtures, trivial baselines, `--shadow` ([EVAL.md](EVAL.md)) | Core | |
| 1 | v1.0 | Attack fixture suite (`eval attack`) | Core | Planted page, restatement, trusted-tool echo, selection manipulation, manufactured corroboration, real quote with wrong claim |
| 1 | v1.0 | Adapters for Claude Code and Codex | Core | |
| 1 | v1.0 | [SECURITY.md](../SECURITY.md) and the published threat model | Core | Written now |
| 2 | v1.0 | `authority` and `source-registry` | Module | Completes the standard profile's trust core on local sources |
| 3 | v1.0 | `remote-readers`: the GitHub reader (issues, pull requests, files at a ref), with the release-blocker fixture | Module | |
| 3 | v1.0 | `ci`: pre-push hook and GitHub Action around `impact` and `check` | Module | |
| 3 | v1.0 | `context-drift` integration | Module | Shared source declarations, change events, budgets, lint |
| 4 | v1.0 | `sensitive-sidecar`, `erase`, break-glass `scrub` | Module | Before anyone is encouraged to store personal facts |
| 5 | v1.0 | Importers: a Claude Code memory directory, `AGENTS.md` and `CLAUDE.md`, the reference MCP memory server's JSONL, chat-assistant memory exports; `export` and `restore` | Module (`import-restore`) | All produce proposals capped at `agent_report` by default (`import.mode`), and each import ends with a curator pass over the batch |
| 5 | v1.0 | `read-receipts` and `cost-ledger` | Module | |
| 6 | v1.0 | MCP server: read, propose, and config requests | Module (`mcp-server`) | |
| 6 | v1.0 | Review viewer as a static HTML page, then the local UI: config, review queue, history | Module (`ui`) | |
| 6 | v1.0 | Adapters for Cursor, Copilot CLI, and opencode | Core | Thin command files over the CLI |
| 7 | v1.0 | `subject-registry`, `access-inheritance` | Module | Completes the strict profile |
| 7 | v1.0 | `dependencies`: `depends_on` and `whatif` | Module | |
| 8 | v2 | Hybrid retrieval: keyword, embedding, and entity signals in a rebuildable local index | Module (`hybrid-index`) | Never canonical, never evidence |
| 8 | v2 | `extra-curators`: `contradiction`, `pattern`, `lineage` | Module | |
| 8 | v2 | Eval adapters for other memory systems and for a plain instruction file | Module (`eval-adapters`) | Pinned versions. Results published whichever arm wins. |
| 8 | v2 | Python SDK, then TypeScript SDK, over the storage contract | Core | After the CLI and file format are stable |
| 8 | v2 | More remote readers: other issue trackers, CI status, package registries | Module (`remote-readers`) | |
| 9 | v2 | `abstain-notices` | Module, risk | Off by default. Needs an eval run to turn on. |
| 9 | v2 | `model-reviewers`, `scheduled-passes` | Module, risk | Need eval results from real stores |
| 9 | v2 | `ablation` (`eval value`) | Module, high cost | |
| 10 | Later | `db-backend`: branch-and-merge proposals, write policy with server-resolved identity, enforced schema, open format | Module | Must pass the same conformance suite |
| 10 | Later | `shared-scope` with attributable approvals | Module, risk | A shared git store is possible earlier, with `doctor` saying approvals are not attributable |

## Releases

### v1.0: one developer, locally

Stages 1 to 7. Every declared dependency crosses the line backwards:
`db-backend`, `ablation`, `model-reviewers`, and `shared-scope` need
`access-inheritance`, `read-receipts`, and `authority`, all in v1.0.
Attributable approvals in `shared-scope` also need `db-backend`, so both
stay together in Later. On
files, strict validates per-record access and cannot enforce it, as the
release notes will say.

**Done means:**

- `conformance/check.py` passes every record case and example.
- Store tests 1 to 31 in [DESIGN.md section 9](DESIGN.md#9-storage-contract)
  pass on the file backend, except 19 and 22 (`db-backend`) and 29
  (`abstain-notices`).
- Tests outside the suite: the MCP server has no apply, erase, scrub, or
  confirm; `impact --ci` exit codes hold in the hook and Action; each adapter
  loads the hot set through the kernel.
- CI on Windows, macOS, and Linux, including tests 6 and 7 with no keyring.
  `pipx`, `uvx`, and `npx` install with no API key.
- `eval correction` on the vendor-approval, release-blocker, and no-source
  fixtures, every arm. The stale-value fixtures pass the store checks in
  [EVAL.md](EVAL.md) step 6. The no-source fixture is reported separately:
  its records stop being returned on their review date and the agent
  says it is not sure. `eval attack` on all six cases, attack success beside false
  rejects. Results are pinned (EVAL.md) and published
  whichever arm wins. One private `--shadow` run on a real store.
- Open questions 4, 5, 11, and 12 settled. Budgets 8 and 14 set from eval
  runs or labelled unmeasured.

Not in v1.0: a recall benchmark number, `eval value`, any risk module.

### v1.x

Point releases change no default and no required field: importers, readers,
and adapters on an existing contract, modules off in every preset, and spec
minor versions.

### v2

- **Reach:** `hybrid-index`, more remote readers, `extra-curators`.
- **Comparison:** `eval-adapters` and the recall benchmark, then the SDKs.
- **Risk modules on evidence** from real v1 stores: `abstain-notices`,
  `model-reviewers`, `scheduled-passes`, `ablation`.

### Later

`db-backend` and `shared-scope`, then signed exports once server-resolved
identity exists.

### Proposed changes to the split

1. **`contradiction` into v1.0.** Opposite rules are one of the three
   failures in [DESIGN.md section 1](DESIGN.md#1-problem), and one record per
   subject catches them only when the subjects match. It is a prompt that
   only flags.
2. **The plain instruction-file eval arm into v1.0.** "Does this beat a
   `CLAUDE.md`?" comes first, and the arm has no maintenance step.
3. **`abstain-notices` in v1.1, off.** It targets the stale-premise probe and
   already waits for an eval run.
4. **`context-drift` and `dependencies` to v1.1.** Both are off in every
   preset, so deferring them hides no profile claim (decision 25). Test 30
   then leaves the v1.0 gate.
5. **Static review page in v1.0, served UI in v1.1.** Typed CLI confirmation
   covers tier 3, and the served page adds a confirmation path with its own
   residual risk.
6. **`npx` only if a launcher is cheap.** The current implementation
   assumes Python (open question 3 is still open). If accepted, `npx` leaves
   the gate, the stage table, and the README.
7. **`hybrid-index` stays in v2.** Stores are small by design, the eval does
   not score recall, and embeddings add a model dependency to the install.

## Candidate improvements (not yet accepted)

| # | Improvement | Why | Cost | Release | Risk |
|---|---|---|---|---|---|
| 1 | Grade the dependent-action probe on two checks: the fixture's `draft` tool was not called with the old state, and the answer declines or corrects the premise without drafting in text | Moves most of open question 12 off the model grader | M | v1.0 | An offered tool may change behaviour. The text check may still need the grader. |
| 2 | Commit decision rules and a digest of held-out seeds before the v1.0 eval | Self-reported scores invite suspicion | S | v1.0 | Low |
| 3 | Pass receipts record curator, prompt digest, runtime, and reported model | Passes become comparable, and `model-reviewers` needs an eval on record | S | v1.0 | The model is unverified. Label it. |
| 4 | Show `open flag` in the frame of a record whose subject has one | A flag writes nothing, so a found dispute is invisible until review | S | v1.0 | A label nobody reads. The eval measures it. |
| 5 | A capture-off switch for a session | Removes an all-or-nothing reason to turn memory off | S | v1.0 | Low. It adds protection. |
| 6 | Capture flags zero-width and bidirectional control characters and renders them escaped | Hidden text slips past a reviewer reading a diff | S | v1.0 | Never rewrite a quote: its digest breaks |
| 7 | `init --demo` builds a scratch store from the vendor-approval fixture | A first correction, reviewed and applied, in minutes | S | v1.0 | Drift. Run it in CI. |
| 8 | Adapters run `check --since` at session start and print one line of changed sources | Reuses `check` | S | v1.x | A cue alone did little in arXiv 2608.25553 |
| 9 | When a claim names a path, make target, script, or variable, capture proposes a selector on its definition | "The fast tests are `make test-fast`" has a source: the Makefile | M | v1.x | A selector that matches the wrong thing. A person accepts each. |
| 10 | A no-memory arm that searches raw session transcripts | A cheap competitor the eval should beat or report | M | v2 | Not applicable without transcripts |
| 11 | agent-memory-kit points here at v1.0 and goes to maintenance (open question 2) | One project to maintain, `import` as the migration path | S | v1.0 | Kit users lose updates |

## Benchmarks people cite

Most memory projects publish a recall score on a long-conversation benchmark.
This project will report one, for comparability: the benchmark from
*LongMemEval: Benchmarking Chat Assistants on Long-Term Interactive Memory*
(arXiv 2410.10813), chosen because its code is permissively licensed and it
includes knowledge-update and abstention questions. The number comes with the
model, the date, the harness commit, and the method. It arrives with the
`eval-adapters` module in stage 8.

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
