# Roadmap

Status: design phase. Nothing here is built. This is the order things get
built in, and it is the single list: [DESIGN.md section 14](DESIGN.md#14-build-order)
summarizes it and [MODULES.md](MODULES.md) describes each module.

Two rules set the order. A module ships after the things it depends on. And
the cheapest way to be wrong ships first. Each stage is usable by itself.
There are no dates.

## Stages

| Stage | Item | Core or module | Notes |
|---|---|---|---|
| 1 | Record spec and record-level conformance tests ([SPEC.md](SPEC.md)) | Core | Cases are published now, as a data file |
| 1 | Schema validator for all three profiles | Core | |
| 1 | Kernel CLI: `init`, `capture`, `recall`, `get`, `why`, `history`, `curate`, `review`, `apply`, `retract`, `lint`, `doctor`, `sample`, `budget`, `config` | Core | |
| 1 | One-command install with `pipx`, `uvx`, or `npx` | Core | No API key needed. The kernel makes no model calls. |
| 1 | Windows, macOS, and Linux support | Core | Tested on all three from the first release |
| 1 | Pointers with deterministic selectors over local files, span digests, the eligibility check | Core | |
| 1 | Read-time source check, read states, `check --since`, `impact --base` | Core | Local sources |
| 1 | `lint` and `rot` curators, proposals, review, a separate apply, budgets | Core | |
| 1 | Correction eval harness: vendor-approval and no-source fixtures, trivial baselines, `--shadow` ([EVAL.md](EVAL.md)) | Core | |
| 1 | Attack fixture suite (`eval attack`) | Core | Planted page, restatement, trusted-tool echo, selection manipulation, manufactured corroboration, real quote with wrong claim |
| 1 | Adapters for Claude Code and Codex | Core | |
| 1 | [SECURITY.md](../SECURITY.md) and the published threat model | Core | Written now |
| 2 | `authority` and `source-registry` | Module | Completes the standard profile on local sources |
| 3 | `remote-readers`: the GitHub reader (issues, pull requests, files at a ref), with the release-blocker fixture | Module | |
| 3 | `ci`: pre-push hook and GitHub Action around `impact` and `check` | Module | |
| 3 | `context-drift` integration | Module | Shared source declarations, change events, budgets, lint |
| 4 | `sensitive-sidecar`, `erase`, break-glass `scrub` | Module | Before anyone is encouraged to store personal facts |
| 5 | Importers: a Claude Code memory directory, `AGENTS.md` and `CLAUDE.md`, the reference MCP memory server's JSONL, chat-assistant memory exports; `export` and `restore` | Module (`import-restore`) | All produce proposals capped at `agent_report` by default (`import.mode`), and each import ends with a curator pass over the batch |
| 5 | `read-receipts` and `cost-ledger` | Module | |
| 6 | MCP server: read, propose, and config requests | Module (`mcp-server`) | |
| 6 | Review viewer as a static HTML page, then the local UI: config, review queue, history | Module (`ui`) | |
| 6 | Adapters for Cursor, Copilot CLI, and opencode | Core | Thin command files over the CLI |
| 7 | `subject-registry`, `access-inheritance` | Module | Completes the strict profile |
| 7 | `dependencies`: `depends_on` and `whatif` | Module | |
| 8 | Hybrid retrieval: keyword, embedding, and entity signals in a rebuildable local index | Module (`hybrid-index`) | Never canonical, never evidence |
| 8 | `extra-curators`: `contradiction`, `pattern`, `lineage` | Module | |
| 8 | Eval adapters for other memory systems and for a plain instruction file | Module (`eval-adapters`) | Pinned versions. Results published whichever arm wins. |
| 8 | Python SDK, then TypeScript SDK, over the storage contract | Core | After the CLI and file format are stable |
| 8 | More remote readers: other issue trackers, CI status, package registries | Module (`remote-readers`) | |
| 9 | `abstain-notices` | Module, risk | Off by default. Needs an eval run to turn on. |
| 9 | `model-reviewers`, `scheduled-passes` | Module, risk | Need eval results from real stores |
| 9 | `ablation` (`eval value`) | Module, high cost | |
| 10 | `db-backend`: branch-and-merge proposals, write policy with server-resolved identity, enforced schema, open format | Module | Must pass the same conformance suite |
| 10 | `shared-scope` with attributable approvals | Module, risk | A shared git store is possible earlier, with `doctor` saying approvals are not attributable |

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
