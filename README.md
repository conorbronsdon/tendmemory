<div align="center">

# tendmemory

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg?style=flat-square)](LICENSE)
[![Podcast](https://img.shields.io/badge/Podcast-Chain_of_Thought-purple?style=flat-square)](https://chainofthought.show/?utm_source=github&utm_medium=referral&utm_campaign=repo-readme&utm_content=tendmemory)
[![X](https://img.shields.io/badge/X-@ConorBronsdon-black?style=flat-square&logo=x)](https://x.com/ConorBronsdon)

</div>

Agent memory that reads the source before it answers, and expires what it
cannot check.

[tendmemory.com](https://tendmemory.com/) has the overview, a playground and
these docs.

**Pre-release.** The local file store, CLI, review tools and explorer
work today and install from GitHub. Nothing is on PyPI or npm yet, and the
Python and TypeScript clients are provisional. CI runs the suite on Linux,
macOS and Windows. See the [release checklist](docs/RELEASE.md) for the
remaining 1.0 gates. Already have a store?
[Check compatibility before upgrading](docs/UPGRADE.md).

## Try it in a minute

You'll need Python 3.10 or newer and Git. With
[uv](https://docs.astral.sh/uv/) installed, you can skip the clone:

```sh
uvx --from git+https://github.com/conorbronsdon/tendmemory tendmem ui --demo
```

That runs the browser demo once without putting `tendmem` on your PATH
(uv keeps a download cache). The guides and the commands below expect
`tendmem` on your PATH. To keep it without a clone, run
`pipx install git+https://github.com/conorbronsdon/tendmemory` or
`uv tool install git+https://github.com/conorbronsdon/tendmemory`. These
URLs follow `main`; [the install guide](docs/INSTALL.md#quick-start-without-a-checkout)
shows how to pin a commit and what to do if the command is not found.
Or clone the repository and install it into a virtual environment:

```sh
git clone https://github.com/conorbronsdon/tendmemory.git
cd tendmemory
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
python -m tendmemory.demo
```

On Windows, in PowerShell:

```powershell
git clone https://github.com/conorbronsdon/tendmemory.git
cd tendmemory
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install .
python -m tendmemory.demo
```

### Have your agent set this up

Paste this into a coding agent, from the project you want it to remember:

```text
Set up tendmemory for this project by following https://tendmemory.com/docs/AGENT_SETUP. Ask me before you install anything, create the store, save a memory or change your own settings.
```

It follows [a short guide](docs/AGENT_SETUP.md), saves only the facts you
pick and leaves every confirmation to you.

### What the demo shows

None of the demo steps needs a model or an API key.
[The install guide](docs/INSTALL.md) has more detail for each platform.

Should the agent send an approval reminder? The short demo checks a
saved claim and reads the updated vendor register through a pointer.
It uses synthetic data and removes the temporary stores on exit.
See [how to check a value before acting](docs/SEARCH.md#check-a-value-just-before-acting).

To inspect the same scenario in a browser, run

```sh
tendmem ui --demo
```

Open the address printed in your terminal. Select **Source changed** to see
why Corvane Hosting still says Pending even though the register now says
Approved. Open **Pending review** to inspect the flagged memory.
The demo uses a temporary store and cleans up when you press Ctrl-C.
It uses a sample Git identity and runs locally without a model or API key.

[Install and save a first memory](docs/INSTALL.md) ·
[Explore your store](docs/EXPLORER.md) ·
[Connect an agent over MCP](docs/MCP.md) ·
[Read the design](docs/DESIGN.md)

Prefer a demo you can keep? Configure your [Git identity](docs/INSTALL.md)
and use a new directory name outside any Git checkout. If you just cloned
this repository, run `cd ..` first and keep the virtual environment active.
A store is its own Git repository and refuses to live inside another. The first
query finds the original approval claim and compares it with the changed
register. The second reads a live value through a pointer. Inspect the
source and its trust label before using either answer.

```sh
tendmem init --demo search-demo
tendmem --store search-demo/store recall --subject vendor corvane
tendmem --store search-demo/pointer-store recall corvane --resolve
tendmem --store search-demo/store status
```

Before drafting a reminder, try `tendmem --store search-demo/store recall --fresh corvane`.
Tend withholds the outdated claim. Run the same search against
`search-demo/pointer-store` to read the updated row. See the
[search guide](docs/SEARCH.md) for partial results and source checks.

[Status](docs/STATUS.md) is a local inventory. Run `tendmem check` from
the store directory when you need a fresh comparison.

## What's available

The `tendmem` command can:
- create a store, including `init --demo`, a scratch store built from an eval
  fixture;
- capture and validate records, with a per-session off switch;
- point records at local files with deterministic selectors, at GitHub
  issues, pull requests, and files, and at GitLab issues and merge requests
  through the remote readers;
- recall records with a read-time source check, its read states, and a hot
  set for session start;
- explain and trace records with `why`, `history`, `check`, and `impact`, and
  renew their review dates;
- search and inspect local evidence, history and store settings with
  `tendmem --store PATH ui`;
- serve read-only `recall`, `get`, `why` and `history` tools over stdio
  with `tendmem --store PATH mcp`.

## Pick your workflow

| I want to… | Start here |
| --- | --- |
| Find the right command | [Command guide and write behavior](docs/COMMANDS.md) |
| Check a backup or move a store | [Preview a restore](docs/RESTORE.md) |
| Bring in existing notes safely | [Preview and stage an import](docs/IMPORT.md) |
| Move over an old agent memory | [Triage, then capture](docs/EXISTING_MEMORY.md) |
| Find a memory by words or subject | [Search](docs/SEARCH.md) |
| Ask several questions in one scan | [Batch recall and ranking](docs/INDEX.md) |
| Keep a summary within its parents’ readership | [Inherited readers on files](docs/ACCESS.md) |
| Save a first memory with `tendmem suggest --capture` | [Guided capture](docs/SELECTORS.md) or [workspace sources](docs/CONTEXT_STORE.md) |
| Check a JSON or YAML value | [Typed evidence](docs/STRUCTURED_SOURCES.md) and [legacy review](docs/BIND_JSON.md) |
| See which decisions rely on a fact | [Dependencies and what-if reports](docs/DEPENDENCIES.md) |
| Clean up duplicate names | [Lint warnings](docs/SUBJECTS.md) and [subject rules](docs/SUBJECT_REGISTRY.md) |
| Choose what loads at session start | [Inspect startup limits](docs/HOT.md) |
| Check deadlines, pending work or costs | [Status](docs/STATUS.md) and [cost estimates](docs/COSTS.md) |
| Review a correction or print evidence | [Offline review](docs/REVIEW.md) |
| Approve a new memory from an agent | [Capture inbox](docs/INBOX.md) |
| See which sessions loaded a claim | [Local read receipts](docs/READ_RECEIPTS.md) |
| Use Claude Code or Codex | [Claude Code adapter](adapters/claude-code/README.md) or [Codex adapter](adapters/codex/README.md) |
| Use Cursor, Copilot CLI or OpenCode | [Runtime skills](docs/ADAPTERS.md) |
| Read a store from OpenClaw or Hermes | [OpenClaw MCP entry](adapters/openclaw/README.md) or [Hermes memory provider](adapters/hermes/README.md) |
| Build an integration | [Python](docs/PYTHON.md) or [TypeScript](sdk/typescript/README.md) |
| Try it privately for a month | [Four-week pilot and support report](docs/PILOT.md) |
| Verify a release candidate | [Release evidence](docs/RELEASE.md) and [deprecation policy](docs/DEPRECATION.md) |

## Other features
- source authority and the source registry;
- the CI check and the context-drift integration;
- sensitive records with erase and break-glass scrub;
- store migration between spec versions;
- one-file export and restore;
- adapters for Claude Code and Codex, and read-only access from OpenClaw and
  Hermes;
- the correction-eval harness and the attack-suite runner;
- an `npx` launcher, built and tested but not yet published to npm.

[The curator loop](docs/REVIEW.md) separates proposing, deciding and applying.
Run `curate` to prepare corrections, `review` to inspect them and `apply`
to integrate accepted changes. A person decides what to accept.

MCP can also [submit requests](docs/MCP.md#let-an-agent-submit-requests)
when explicitly enabled. Only a person can approve a proposed memory.

Local imports create untrusted drafts for review. Decisions happen in
the terminal. File access is the read boundary, including for strict
stores. Keep audiences in separate stores and keep permanent operating
rules in your runtime instructions. A memory can expire or become
ineligible. Nothing is published to a package registry yet.

[ROADMAP.md](docs/ROADMAP.md) has the build list and
[IMPLEMENTATION.md](docs/IMPLEMENTATION.md) says what the code covers. Read
the [design doc](docs/DESIGN.md) and open an issue where you think it is
wrong. [CONTRIBUTING.md](CONTRIBUTING.md) covers bug reports, running the
tests and sending a change.

## The problem

Give a coding agent persistent memory and it works on day one. The trouble
comes later. Two weeks in, the agent says a vendor approval is still pending.
It cleared a week ago. Nothing was lost or corrupted. A note that was true when
written kept loading after the world changed, and the agent repeated it with
full confidence.

Saving and loading memories is well covered by existing tools. Checking them
is the part that tends to be missing. An agent with no memory asks. An agent
with a stale memory acts on it.

The long version of this argument is in
[Your AI Agent Remembers Everything. That's the Problem.](https://newsletter.chainofthought.show/p/the-state-of-agent-memory-how-it).

## What it is

A memory tool for coding agents (Claude Code, Codex, anything that can call a
CLI or an MCP server). It runs on plain files and git for one developer, with
a database backend planned for teams. It stores memory only. State files and
decision logs stay where they are, and memory points at them. A workspace
that keeps those files, such as an
[agent-context-os](https://github.com/conorbronsdon/agent-context-os)
workspace, is a context store: the tool registers its files as systems of
record and points at them
([decision 29](docs/DESIGN.md#15-decisions-and-rejected-alternatives),
[MODULES.md section 5](docs/MODULES.md#5-source-registry)).

It keeps memory true in three ways, strongest first:

1. **Pointers.** For a fact that lives somewhere readable, the record stores
   the location and a selector, such as a table row, a heading, or a field of
   a GitHub issue. The tool reads it at the moment the fact is needed. There
   is no cached value to go stale.
2. **Expiry.** Every record has a review date after which it stops being
   returned, unless the tool has re-read its source unchanged or someone has
   looked at it. A record can also state a condition that ends it sooner.
3. **Verification.** Recall compares a record with its live source and labels
   it: verified, source changed, unverifiable, or never checked. A curator
   re-reads the source and proposes a correction, and a separate step applies
   it after review. The curator cannot write to memory and cannot cite its own
   summaries.

## What is different about it

No single part of this is new. Other tools link memories to files and flag
them when the file changes, and several research systems track when a fact
was valid. What this project is betting on is four parts working together:

- **Authority stamped by the tool.** Each source gets a class (a system of
  record, a person's statement, an agent's report, untrusted content) from
  what the tool can verify. The model writing the record never picks it, and
  a record is only as strong as its weakest source.
- **A reviewed curator.** The pass that finds problems is read-only. Its
  proposals must cite evidence the tool read itself. With source authority
  on, that evidence also has to qualify: a source that outranks the record,
  a fresh read of the record's own source that shows a changed span, or a
  successor from whoever holds authority over it. With it off, the tool
  cannot rank evidence and a person judges every proposal. Either way a
  separate step applies what a person reviewed.
- **Pointers.** Fast-changing facts are read from where they live, by a
  deterministic selector, at the moment they are needed.
- **An eval of the maintenance loop.** It measures whether a changed fact
  gets corrected, how many passes that takes, and whether memory beats
  reading the source fresh.

It also says what it leaves out on purpose: numeric confidence scores,
invalidation decided by a model, newest-wins, rules generated from chat, and
keeping a record alive because it was used a lot.

## What it does not do

A lot of what a coding agent remembers has no source to check against: how
someone likes their commits, which service is flaky. Nothing can verify those.
They get expiry and review. Some claims only look unsourced: which command
runs the fast tests is defined in the Makefile, and a record that cites it
with a selector is verified like any other. Verification
covers the part of memory that points at a file in the repository or, with the
remote-readers module, at something like a GitHub issue or a GitLab merge request.

**Keep mandatory instructions in the project’s instruction files.**
Even a confirmed rule in the startup set leaves default recall on its
review date. Use [the review schedule](docs/STATUS.md) to catch upcoming
deadlines. An agent may also miss or ignore a reminder it receives.

Some other limits, stated up front:

- On plain files, access control is the store boundary. Anyone who can read a
  store's repository can read every record in it.
- Erasing a record for good works only if it was marked sensitive when it was
  captured. Sensitive records keep their text outside git, encrypted, so they
  cannot be read in a plain `git diff`. Anything else you ask it to forget is
  retracted: gone from every read, still in history.
- A web page cannot become a rule, and stored content is treated as data.
  That is built into how records are typed and shown. It does not make a model
  immune to persuasive text.

## Modular, with profiles

A small core is always on: the record format, capture, recall, pointers,
curation with review and a separate apply, and an eval. Everything else is a
module you can switch on or off from the CLI. The local UI shows which
modules are enabled and available.

| Profile | For | A record needs |
|---|---|---|
| minimal | Trying it out | Six fields: `id`, `subject`, `claim`, `mode`, `sources`, `status`. The tool fills in the rest, including a review date. |
| standard | One developer's working memory | Those, plus a type, a stance, and what would make the claim stop being true. Adds source authority, a source registry, remote readers, the sensitive sidecar, an MCP server, and the UI. |
| strict | Stores where a wrong answer is expensive | Those, plus explicit readers and a named person. A person can approve a [subject policy](docs/SUBJECT_POLICY.md). |

Turning a protection off is allowed, and it is always visible: `lint` and
`doctor` list what is off. An agent can ask for a looser configuration. Only a
person can confirm one. A short list of rules cannot be switched off at all,
for example that untrusted content never becomes a rule and that the curator
never applies its own proposals.

[docs/MODULES.md](docs/MODULES.md) describes every module.

## It ships its own test

The eval is a regression test of the maintenance loop. It is not a new
staleness benchmark, and its probes and controls build on published work that
[docs/EVAL.md](docs/EVAL.md) credits.

Change a source fact without telling the agent. Then ask for the current
state, ask a question that assumes the old state, and ask for an action that
depends on it. Compare memory before and after a curation pass against memory
turned off, against reading the source fresh, and against a newest-wins
baseline. The harness reports how many passes a correction took, and when a
wrong answer survives, which file kept it alive. If memory does not win, the
tool says so, and the results get published either way. A second suite plants
attacks: a page with instructions, third-party text behind a trusted pointer,
and many copies of one false claim.

Adapters are planned so the same fixtures can run against other memory
systems and against a plain `AGENTS.md` or `CLAUDE.md`.

## The companion tool

[context-drift](https://github.com/conorbronsdon/context-drift) keeps the
instruction files agents read true: copied facts that drift from a declared
source, stale vendored skills, and files past a runtime's load limit. It is
deterministic and works today.

The two cover two layers. context-drift checks instructions, with exact
comparisons and no model. This project checks beliefs, with a curator and a
reviewer. The plan is for them to share source declarations and change
events, so a changed fact marks both the instruction file that copied it and
the memory that cites it.

## Roadmap

By release, and in full in [docs/ROADMAP.md](docs/ROADMAP.md). Everything
before 1.0 is 0.x work, and stage numbers are kept from earlier plans:

- **0.1, the local trusted core** (stages 1 and 2), the first public alpha:
  the core on local files, with one-command install (`pipx`, `uvx`) on
  Windows, macOS, and Linux, adapters for Claude Code and Codex, the
  published record spec, a contradiction curator, the correction eval with a
  plain instruction-file arm, the attack fixtures, source authority, and the
  source registry
- **0.2, change detection and safety** (stages 3 and 4): the GitHub reader, a
  CI check for pull requests, the context-drift integration, sensitive
  records and erase, and store migration
- **0.3, getting in and out, and more surfaces** (stages 5 and 6): importers
  for a Claude Code memory directory, `AGENTS.md` and `CLAUDE.md`, the
  reference MCP memory server's JSONL, and chat-assistant memory exports;
  export and restore; the MCP server, a static review page and the local UI,
  and adapters for Cursor, Copilot CLI, and opencode
- **0.4, the strict profile and retrieval** (stage 7 and most of stage 8):
  declared subjects, access inheritance, dependencies, hybrid retrieval as a
  rebuildable index, supersession notices (off by default), cheaper ways to
  give records a source, more curators, readers, and adapters, Python and
  TypeScript SDKs, scale budgets, and an `npx` launcher
- **0.5, teams** (stage 11): a database backend, then stores shared by a team
  with attributable approvals
- **1.0, freeze and feedback**: the file format, the CLI, and the storage
  contract are frozen after outside users have run the tool, with any
  features that feedback calls for
- **v2**, after 1.0 (stages 9 and 10): eval adapters for other systems, and
  off-by-default modules that need eval results from real stores first

On benchmarks: a recall score on a commonly cited benchmark will be reported
for comparability, with its method. Recall is not the claim. The correction
results are.

## What is in this repository

| Path | Contents |
|---|---|
| [`docs/DESIGN.md`](docs/DESIGN.md) | The argument and the architecture, a decision table with rejected alternatives, a threat model, and open questions |
| [`docs/MODULES.md`](docs/MODULES.md) | Every module and profile: what it adds, what it depends on, what you lose with it off |
| [`docs/SPEC.md`](docs/SPEC.md) | The record format as a versioned spec, with conformance levels |
| [`docs/EVAL.md`](docs/EVAL.md) | The correction eval and attack fixtures, with related work |
| [`docs/ROADMAP.md`](docs/ROADMAP.md) | The ordered build list, every item marked core or module |
| [`docs/IMPLEMENTATION.md`](docs/IMPLEMENTATION.md) | The code layout, how to run the tests, and the choices the code made |
| [`src/tendmemory/`](src/tendmemory/) and [`tests/`](tests/) | The kernel and its tests: the `tendmem` command and every merged module |
| [`AGENTS.md`](AGENTS.md) | Instructions for coding agents working in this repository |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | How to report a problem, run the tests and send a change |
| [`SECURITY.md`](SECURITY.md) | The security stance and how to report a problem |
| [`conformance/record-cases.json`](conformance/record-cases.json) | Accept and reject cases for the record format. Most need only a JSON Schema validator. [`conformance/check.py`](conformance/check.py) runs all of them and the examples. |
| [`docs/record-schema.json`](docs/record-schema.json) | JSON Schema for a memory record, per profile |
| [`docs/sidecar-schema.json`](docs/sidecar-schema.json) | JSON Schema for the text of a sensitive record |
| [`adapters/`](adapters/README.md) | Command and instruction files for Claude Code and Codex |
| [`examples/`](examples/) | Ten example records and one sidecar entry, listed in [`examples/README.md`](examples/README.md) |
| [`eval/`](eval/README.md) | The correction-eval fixtures, the attack cases, the decision rules, a validator, and the harness and attack-suite runner |

## Background

This builds on two earlier projects, alongside context-drift above:

- [agent-memory-kit](https://github.com/conorbronsdon/agent-memory-kit): the
  capture, recall, and curate loop on plain markdown, with a read-only curator
  and a reviewed apply step. If you want something that works today, start
  there.
- [agent-context-os](https://github.com/conorbronsdon/agent-context-os): the
  rules for shared state between agents from different model families. Shared
  content is data and never instructions, attribution grants no authority, and
  nothing unattended can change memory without a person approving it.

---

## Disclaimer

*This is an independent personal project, not affiliated with, sponsored by, or endorsed by any company. All views expressed are my own.*

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Contributions are accepted under the same license. Outside contributors, please sign off your commits with a Developer Certificate of Origin (`git commit -s`). Maintainer commits made with an agent's help carry a `Co-Authored-By` trailer.
