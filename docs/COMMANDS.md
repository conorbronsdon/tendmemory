# Tend command guide

After [installation](INSTALL.md), run `tendmem --help` for the command list.
Ask for details at any level, for example `tendmem inbox show --help`.
Run commands in the store directory or put `--store PATH` before the verb.

## Try a changed source offline

Use a new directory outside any Git checkout. These commands create a
local demo with two stores and leave it there for inspection.

```sh
tendmem init demo --demo
tendmem --store demo/store status
tendmem --store demo/store recall Corvane
tendmem --store demo/pointer-store recall Corvane --resolve
```

The saved value still says Pending and carries a **source changed** warning.
The pointer reads the current register and returns Approved.

## Before running a command

**Read** leaves memories unchanged. Reads can update local caches or
[read receipts](READ_RECEIPTS.md). Configured remote readers can contact
external services. Keep terminal output private. **Write** can save data
immediately, including drafts in Git history. **Person** means someone
must review and confirm in an interactive terminal. A proposal or decision
can be saved before the memory changes.

## Get started

| Command | Use it to | Effect |
| --- | --- | --- |
| `init` | Create a separate Git store beside your project. | Write |
| `ui` | Compare saved claims and current sources in the [local explorer](EXPLORER.md). Add `--approve` to accept or reject review items in the page. | Read via a local server. With `--approve`, a person started at a terminal records decisions. |
| `status` | Find [deadlines and pending work](STATUS.md) without fetching sources. | Read |
| `doctor` | Diagnose setup, Git and configuration problems. | Read |

## Add memories

| Command | Use it to | Effect |
| --- | --- | --- |
| `suggest` | Find supporting text in [one project](SELECTOR_HINTS.md) or start a [guided capture](SELECTORS.md). | Read by default. Guided save writes. |
| `capture` | Save a claim or a pointer to a fact that changes often. | Write a record or inbox draft |
| `import` | Preview [local notes](IMPORT.md) and select items to keep. `--by-note` only sorts a memory folder by note type. | Staging commits drafts |
| `inbox` | Inspect [proposed captures](INBOX.md) before they enter recall. | Read. A person applies or declines. |

## Find and inspect

| Command | Use it to | Effect |
| --- | --- | --- |
| `recall` | [Search](SEARCH.md) by phrase or subject. Check each result’s source state. | Read |
| `get` | Open one record by ID. Use `--resolve` to read a pointer’s target. | Read |
| `why` | Explain eligibility, authority, sources and review dates. | Read |
| `history` | Trace replacements or reconstruct what the store held on a date. | Historical read |
| `turns` | Inspect [eligible cited turns](TURNS.md) in one explicitly selected local transcript. | Historical read |
| `hot` | Measure the [session startup budget](HOT.md) or preview dropping a reminder. | Read or write a proposal |
| `sample` | Spot-check memories, favoring recent and lower-authority records. | Read |

## Check sources

| Command | Use it to | Effect |
| --- | --- | --- |
| `check` | Compare evidence again. Use `--json` for reasons per source. | Read and update check results |
| `impact` | Find selected passages affected by a Git change. | Read |
| `renew` | Extend review dates after checking unchanged evidence. | Write. A person can set a date. |
| `recite` | Narrow a pointer record's source span to a smaller part of the place it points to, such as a row's label instead of a row that gains a cell every month. | Write, after the kernel re-reads the source and finds the span in its git history. Value records, rules, hot, shared and high-consequence records, sources with a stored quote, and sources above `agent_report` go through review. |
| `context` | Draft [workspace source entries](CONTEXT_STORE.md) for review. | Print suggestions |
| `registry` | Inspect or request approval of [trusted sources](MODULES.md#5-source-registry). | Read or write a request. A person confirms. |
| `attest` | Stand behind a claim or session quotation. | Person |
| `bind-json` | Inspect an [ambiguous legacy value type](BIND_JSON.md). | Read or write a proposal |

## Review changes

Use the [review queue](REVIEW.md) for corrections to existing memories and
for new records the optional `pattern` curator proposes. Use the inbox for
new captures.

| Command | Use it to | Effect |
| --- | --- | --- |
| `curate` | Find stale evidence, conflicting claims or recurring corrections. | Writes proposals by default |
| `review` | Inspect proposals, decisions and outcomes. | Read. A person records decisions. |
| `apply` | Recheck and carry out accepted changes. | Write using the reviewed decision digest |
| `whatif` | Forecast [which memories a retraction affects](DEPENDENCIES.md). | Read |
| `retract` | Propose withdrawing a claim or marking it never true. | Write a proposal |
| `budget` | Inspect limits, [usage](COSTS.md) and [review intervals](INTERVALS.md). | Read by default. A [confirmed reset](REVIEW.md#slow-down-an-overactive-curator) writes. |

## Connect tools

| Command | Use it to | Effect |
| --- | --- | --- |
| `connect` | [Set up a project for Claude Code](../adapters/claude-code/README.md#set-up-one-project-with-a-command), check the setup or undo it. | Writes to the project after asking. `--dry-run` and `--status` only read. |
| `mcp` | Connect an [agent over standard input and output](MCP.md). | Read by default. Optional requests write. |
| `adapter` | Load startup context for [supported runtimes](ADAPTERS.md). | Can write local state and hook exports |
| `session` | Check capture status or switch capture off. | Switching off writes a local marker |
| `ci` | Produce a [change report or install a Git hook](CI.md). | Can write reports, caches and hooks |
| `drift` | Check [workspace drift](MODULES.md#18-context-drift) or flag affected records. | Events write local marks |

## Manage the store

| Command | Use it to | Effect |
| --- | --- | --- |
| `config` | Inspect or change [profiles and modules](MODULES.md). | Some changes write immediately. A person confirms weaker protections. |
| `subjects` | Draft, test or request [subject rules](SUBJECT_POLICY.md). | Read or write a request. A person confirms. |
| `lint` | Find invalid records and [overlapping subjects](SUBJECTS.md). | Read |
| `remote` | List or change Git remotes for the store. | Adding or removing writes configuration and history |
| `migrate` | Check [spec compatibility](MIGRATE.md). | Planning commits a batch. A person applies it. |
| `erase` | Destroy sensitive local text and keys. | Person. Destructive. |
| `scrub` | Remove record paths from local Git history. | Person. Rewrites commits. |

Read the [security limits](../SECURITY.md) before erasing or scrubbing.
Other machines, remotes and backups may retain copies.

## Export and restore

Keep bundles private. Read the [restore guide](RESTORE.md) before moving
data. An export omits private keys and pending work.

| Command | Use it to | Effect |
| --- | --- | --- |
| `export` | Package ordinary memories and history. | Print a bundle or write a new file |
| `restore` | Preview a bundle before loading it into an empty store. | Preview reads. A person confirms the restore. |
| `restore-confirm` | Accept a restored confirmation locally after checking the claim. | Person |
| `restore-recover` | Clean up an interrupted restore. | Person. Removes files the restore created. |
