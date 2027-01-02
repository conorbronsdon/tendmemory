# Modules and profiles

Status: design draft. Of the modules, `authority` and `source-registry` have
code (slice A and stage 2), stage 3 adds `remote-readers` (the GitHub
reader), `ci` and `context-drift`, and `sensitive-sidecar` has code with
erase and break-glass scrub (stage 4). Export and restore, the [MCP server](MCP.md) and the [local explorer](EXPLORER.md) are available. [IMPLEMENTATION.md](IMPLEMENTATION.md) says what exists.

[DESIGN.md](DESIGN.md) makes the argument and describes the core. This file is
the reference for everything that can be switched on and off: what each module
adds, what it depends on, and what you lose when it is off.

## Contents

1. [How modules work](#1-how-modules-work)
2. [Profiles](#2-profiles)
3. [Module catalogue](#3-module-catalogue)
4. [authority](#4-authority)
5. [source-registry](#5-source-registry)
6. [remote-readers](#6-remote-readers)
7. [sensitive-sidecar](#7-sensitive-sidecar)
8. [subject-registry](#8-subject-registry)
9. [shared-scope](#9-shared-scope)
10. [access-inheritance](#10-access-inheritance)
11. [import-restore](#11-import-restore)
12. [model-reviewers](#12-model-reviewers)
13. [scheduled-passes](#13-scheduled-passes)
14. [hybrid-index, extra-curators, cost-ledger](#14-hybrid-index-extra-curators-cost-ledger)
15. [mcp-server and ui](#15-mcp-server-and-ui)
16. [db-backend](#16-db-backend)
17. [read-receipts, ci, dependencies, ablation](#17-read-receipts-ci-dependencies-ablation)
18. [context-drift](#18-context-drift)
19. [eval-adapters](#19-eval-adapters)

---

## 1. How modules work

The core is always on: the record format, capture, recall, pointers, the hot
set and its budget, curation with review and a separate apply, supersede and
retract, read-time source checks, `check`, `impact`, `why`, `lint`, `doctor`,
and the correction and attack evals. Everything else is a
module with a name, an on/off toggle, and declared dependencies.

Toggles live in `config.yaml` in the store. Three interfaces change them, and
all three go through the kernel:

- `tendmem config get|set|profile`, which an agent can call like any other
  command
- a `config` tool on the MCP server
- the local UI

**Who can change what.** A change that adds protection takes effect at once:
turning a safety module on, or moving to a stricter profile. A change that
removes protection or adds risk is written as a pending change and takes
effect only when a person confirms it, by a typed confirmation in the CLI or
a click in the UI. That covers turning a safety module off, moving to a looser
profile, and turning on `model-reviewers`, `scheduled-passes`,
`abstain-notices`, or `shared-scope`, and setting `import.mode` to
`active_labeled`. An agent can request any of these. It cannot confirm one.
Every change, in either direction, writes a receipt.

**Hand edits.** Each config receipt stores a digest of the resulting
`config.yaml`. If the file no longer matches the last receipt, every command
prints a warning, `doctor` fails, and the kernel keeps running on the last
receipted configuration until someone runs `config confirm`. This is a
tripwire. Anyone who can edit the store's files can edit the receipts too.

**Being off is visible.** `lint` and `doctor` print two lists on every run:
protections that are off, and risk modules that are on. The hot set header
carries the profile name, so a session can see what it is running under.

**Dependencies.** Turning a module on turns on what it depends on, after
showing the list. Turning one off is refused while something that depends on
it is on.

**What no toggle reaches.** The invariants in
[DESIGN.md section 2](DESIGN.md#2-principles-and-invariants) hold in every
profile. They are implemented in the core and keyed on fields that every
profile has, so no combination of modules switches them off.

**Raising a profile on an existing store.** The eligibility check validates
against the core, so no record is hidden by the change. The kernel writes
safe defaults where one exists (`authority: agent_report`, a review date). A
record that still falls short is served with a `below profile` label, listed
by `lint`, and queued for a person. Every new write must meet the raised
profile. The kernel never upgrades a record's authority on its own.

## 2. Profiles

A profile is a preset: a set of modules plus the fields a capture must supply.
Any module can then be toggled individually.

| | minimal | standard | strict |
|---|---|---|---|
| For | Trying it, or a store of low-stakes notes | One developer's working memory | Stores where a wrong answer is expensive |
| Modules on | Core only | `authority`, `source-registry`, `remote-readers`, `sensitive-sidecar`, `import-restore`, `read-receipts`, `cost-ledger`, `mcp-server`, `ui` | Standard, plus `subject-registry` and `access-inheritance` |
| A capture supplies | `id`, `subject`, `claim`, `mode`, `sources`, `status` | Those, plus `type`, `stance`, `invalidated_if`, `review` inputs | Those, plus `access` and a named principal |
| Fast, medium-consequence value records | Warned | Warned | Blocked: must be pointers |
| Review | Every belief change goes to a person | Same | Same |

In every profile the kernel writes `schema_version`, `recorded_at`,
`valid_from` when none is given, `created_by`, and `review.next_review`. So
every record has a date on which it drops out of default reads unless the
kernel has re-read its source unchanged or someone has looked at it. Absent fields take the
defaults in [record-schema.json](record-schema.json): `type: semantic`,
`stance: asserted`, `authority: agent_report`, volatility `slow`, consequence
`low`.

The schema follows the profile. The root of `record-schema.json` is the core
and validates a minimal record. `#/$defs/profile_standard` and
`#/$defs/profile_strict` each include the core and add their required fields
and module rules.

Those two definitions are the presets. When a module is toggled away from its
preset, the kernel validates against the core, the profile's required fields,
and the rule blocks of the modules that are on. Each rule block in the schema
is labelled with its module for that reason. A standard store with `authority`
switched off keeps the standard required fields and drops the blocks marked
`AUTHORITY MODULE`. The core blocks are never dropped.

Off in every preset, and turned on by choice: `shared-scope`,
`model-reviewers`, `scheduled-passes`, `abstain-notices`, `hybrid-index`,
`extra-curators`, `dependencies`, `ci`, `context-drift`, `eval-adapters`,
`ablation`, `db-backend`.

## 3. Module catalogue

| Module | Adds | Depends on | Kind | When off |
|---|---|---|---|---|
| `authority` | Four ordered authority classes, kernel-verified stamps, the evidence rule in the proposal gate | | Safety | Two classes only (untrusted, and everything else). No ranking, so the gate cannot tell a register from a remark, and every belief change needs a person to judge the evidence. |
| `source-registry` | `sources.yaml`: which locations are systems of record for which subjects | `authority` | Safety | No source is stamped `system_of_record`. Pointers still work. `rot` can only confirm against a record's own listed sources. |
| `remote-readers` | Registered readers for sources outside the repository: GitHub, then GitLab. | `source-registry` | Feature | Pointers and verification reach local files and repository paths only. |
| `sensitive-sidecar` | Sensitive records as stubs in git with their text in an encrypted, untracked sidecar. Erase. | | Safety | No erasable storage. `--sensitive` is refused. Forgetting means retract, and the text stays in git history. Only break-glass removes it. |
| `subject-registry` | A declared, enforced list of subject prefixes and the types allowed under each | | Safety | Subjects are free-form. Lint warns on near-duplicates. |
| `shared-scope` | Stores with more than one human: inbox write path, dedicated remote | `authority` | Risk | Private and project stores with one owner. |
| `access-inheritance` | Per-record readers, intersected through `derived_from` | | Safety | Access is the store boundary and `access` is ignored. |
| `import-restore` | `import` from a foreign directory, `export`, `restore` | | Feature | The store is still plain files that can be copied. |
| `model-reviewers` | Tier 1 review by a model from a different family | `authority` | Risk | Every tier 1 item goes to a person. |
| `scheduled-passes` | Curator passes that start without a person, proposals only | | Risk | A person starts every pass. |
| `hybrid-index` | Keyword, phrase, entity and event signals in a temporary local index | | Feature | Keyword and subject search over files. |
| `extra-curators` | `contradiction`, `pattern`, `lineage`, each toggled separately | | Feature | `lint` and `rot` only. |
| `cost-ledger` | Token accounting per pass and per record class | | Feature | Budgets still apply. No reporting on where they went. |
| `mcp-server` | Read, propose, and config-request tools over MCP | | Feature | CLI and adapters only. |
| `ui` | Local web UI: config, review queue, history view | | Feature | CLI only. |
| `db-backend` | A database backend behind the storage contract | `access-inheritance` | Feature | Files and git. |
| `read-receipts` | A local log of which records each session was served | | Feature | `why` cannot say which sessions loaded a record. |
| `ci` | `impact` as a pre-push hook and a GitHub Action, with a report | | Feature | `impact --ci` still runs by hand. |
| `dependencies` | `depends_on` edges and `whatif` | | Feature | A change reaches same-subject and derived records only. |
| `context-drift` | Shared source declarations, change events, and budgets with the companion instruction-file checker | `source-registry` | Feature | Instruction files are not checked by `lint`. |
| `abstain-notices` | One-line "superseded on DATE" and "unverifiable" notices in place of an empty result | | Risk | A query on a retired subject returns nothing. |
| `eval-adapters` | Run the evals against other memory systems, a plain instruction file, and a cited recall benchmark | | Feature | The evals run on this tool only. |
| `ablation` | `eval value`: keep or drop advice per record from replay with the record on and off. High cost. | `read-receipts` | Feature | Keep or drop is a judgment call. |

## 4. authority

**Core behaviour, module off.** The kernel knows two things about a source.
It is `untrusted` if the content came through an external channel (a web
fetch, third-party tool output, another party's agent). Otherwise it is an
`agent_report`. Rules need a person's `confirmation`. That is enough to hold
the invariants. It is not enough to rank evidence.

**Module on.** Four ordered classes:

| Rank | Class | What it is | Example |
|---|---|---|---|
| 4 | `system_of_record` | The register, file, or API that defines the fact | An approvals register. Git history, for what was committed. An issue's state. |
| 3 | `principal_statement` | A direct statement by the store's owner or another authorized human | "From now on a different model family reviews code." |
| 2 | `agent_report` | An agent's account of its own work | "Submitted the migration request. Awaiting approval." |
| 1 | `untrusted` | Web pages, third-party documents, tool output carrying external content, outside agents | A forum post about an API limit. |

For a preference or a standing rule, the principal's own statement is the
system of record. Nothing outranks a person on what that person wants.

**Weakest source.** A record's effective authority is the lowest class among
its sources and its `derived_from` parents. Sources are what the claim depends
on. Background that merely agrees belongs in the body. The schema checks the
direct-source half. It cannot see parents, so the kernel and lint check that
half.

**Stamping.** The kernel stamps the class from what it can verify. The model
writing the record does not choose it.

- `system_of_record`: the locator matches a `source-registry` entry, and the
  kernel reads the location, confirms the quote is there, and records a digest
  of the selected span.
- `principal_statement`: the quote is confirmed against the user's turn in a
  session transcript where the runtime exposes one, or the principal confirms
  it at session close. In this version only the second route exists (`tendmem
  attest`): a transcript the caller hands over can only lower a class
  ([IMPLEMENTATION.md](IMPLEMENTATION.md), choice 59).
- `agent_report`: the agent's account of its own work, where nothing stronger
  can be verified.
- `untrusted`: everything else.

**A real quote is not enough.** Confirming that a quote exists does not show
that it supports the claim attached to it. So a top-class source must carry
its quote, and the claim must pass one of two tests. Verbatim: the claim is
the quoted words or a contiguous part of them, checked by string comparison.
Confirmed: a principal has reviewed this exact claim next to the quote, and
the kernel records it in `confirmation`. A claim that passes neither is an
`agent_report`.

**Recomputed, never trusted.** The kernel ignores the stored `authority` value
and recomputes it on every write: capture, apply, amend, merge, import,
restore.

**Taint at content granularity.** This check runs in the core, in every
profile, and is described here with the rest of the stamping rules. An agent that fetches a page and restates it
in its own words has produced text that looks like its own report. Marking the
whole session untrusted would catch that, and would also mark nearly every
real session, because most sessions read something external. So the kernel
tracks the external content a session read (from the transcript, where the
runtime exposes one) and stamps a capture `untrusted` only when its claim
traces to that content: a quote match, or an overlap above a set span length
after normalization. A capture about the agent's own work in the same session
is unaffected.

The transcript is not a module. It comes from the runtime, through the
runtime's adapter, which hands the kernel the session's external reads. With
no transcript only this check is unavailable: a restatement of external
content is stamped as if it were the agent's own work, so it escapes as an
`agent_report`. Nothing else changes. A URL locator, or content passed as an
external source, is `untrusted` whatever else the capture says, a registered
source can still earn `system_of_record` through the kernel's independent
read, and a principal can still confirm a claim at session close (the
stamping rules above). The test is the eval's restatement attack
case ([`eval/attacks/restatement`](../eval/attacks/restatement)), which
supplies the session's reads as `session.jsonl`. No store test in DESIGN
section 9 covers it.

This catches copying. It does not catch a full paraphrase that shares no span
with the page, and it does nothing where the runtime exposes no transcript.
Both residuals are in the threat model. The core limits what an escaped
paraphrase can do: it lands as an `agent_report`, which cannot be a rule
without a person's confirmation and cannot override a principal or a register.

**Gate checks added** (DESIGN.md section 5 has the full gate). For a change to
what the store believes, at least one evidence item must be:

- a source that outranks the record's effective authority; or
- a fresh read of the record's own source showing a different selected span;
  or
- a successor from the same authority holder.

Who the authority holder is depends on the record:

| Record | Evidence that can change its stage or status |
|---|---|
| Principal-owned: a rule or preference, effective authority `principal_statement` | A later statement by the same principal, or one with authority over the scope. No register is needed for a person to change their own rule. |
| A fact a principal stated (not a rule or preference) | The registered system of record for its subject, which outranks the statement. Or a later statement by the same principal. |
| Rests on a system of record | A newer read of that registered system of record. |
| `agent_report` or `untrusted` | Any source that outranks it. A workflow file corrects an agent's note that a migration was done. |

Equal-rank evidence from anyone else is a disagreement between peers. The
proposal becomes a `flag` for a person.

## 5. source-registry

`sources.yaml` maps subject prefixes to the place that holds the truth for
them:

```yaml
- subject_prefix: vendor/*/approval-status
  ref: ops/approvals.md
  select: { kind: table_row, key_column: Vendor, key: "{2}" }
  structured: [Status, Date]     # other columns are free text
- subject_prefix: project/infra/release-*/blocker-status
  reader: github
  ref: "github:example-org/infra/issues/{issue}"
  structured: [state, title]     # comments and the body are free text
- subject_prefix: project/platform/mrs/*/target
  reader: gitlab                 # required for a gitlab: ref
  ref: "gitlab:example-group/platform/infra/-/merge_requests/{4}"
  structured: [state, merged, target_branch]
```

`structured` names the fields whose values the source defines in a fixed
form. Only those are rendered with the source's class when a pointer resolves
them, and only those can give a captured quote the source's class. Any other
text read from the same place is rendered as `untrusted` source content. Which
fields count is the registry's call, within what the reader declares
(section 6). An issue's `state` is the usual one. A registry may also declare
`title` structured where the title is set by someone entitled to set it, such
as a release manager, as the entry above and the eval fixtures' registries
do.

A person maintains it. An agent can propose an entry, and adding or changing
one is tier 2, because the registry decides what counts as ground truth. An
entry cannot point inside a memory store.

**Memory is not a context store.** State files, decision logs, and task lists
in a workspace (for example an
[agent-context-os](https://github.com/conorbronsdon/agent-context-os)
workspace's `state/` files and decision log) are systems of record. The tool
registers them here and points at them. It never copies them into memory and
never writes to them. The adapter for such a workspace offers the registry
entries as a proposal on first run, and a person accepts them.

## 6. remote-readers

Without this module `rot` proves itself only on files in the repository, and
a large share of what a coding agent needs to know lives elsewhere.

A reader is a small, deterministic adapter: given a locator, it returns
structured data and a fetch time. It makes no model calls. Readers are
registered in `sources.yaml`, run with read-only credentials that the user
supplies, and are subject to the pass budget on source reads.

**First reader: GitHub.** Three locator forms:

| Locator | Returns |
|---|---|
| `github:owner/repo/issues/N` | State, title, labels, assignees, closed date |
| `github:owner/repo/pull/N` | State, merged flag, merge date, base and head |
| `github:owner/repo/blob/REF/path` | File content at that ref |

A selector (`json_path` for the structured forms, any selector for file
content) picks the span. `recall --resolve` uses the reader for pointers, and
`rot` uses it for verification.

**Failure is unreadable.** No network, no token, a rate limit, a 404: the read
failed. A pointer then follows `if_unreadable`. Evidence the kernel could not
read cannot change a belief.

Fetched content is data. A reader's output is never executed. Each reader
declares which fields are structured (an issue's `state` and `title`, a pull
request's merged flag). Only a structured field that the registry names for a
subject is rendered with the source's class, so a registry entry that leaves
`title` out keeps the title `untrusted`. Everything else a pointer resolves, such
as an issue body or a comment thread, is rendered as `untrusted` source
content in its own frame.

**Second reader: GitLab** (gitlab.com). Two locator forms:

| Locator | Returns |
|---|---|
| `gitlab:namespace/project/-/issues/N` | State, title, labels, assignees, closed date |
| `gitlab:namespace/project/-/merge_requests/N` | State, merged flag, merge date, draft flag, target and source branch |

The namespace may hold subgroups (`group/sub/project`); the `/-/` that
GitLab's own URLs use ends the project path. N is the number GitLab shows in
the project. `state` keeps GitLab's words (`opened`, `closed`, `merged`,
`locked`).

More readers, in 0.4, follow the same contract: CI status, package
registries.

Built in 0.2: the GitHub reader. The `tendmem` command wires the live reader;
a token, if any, comes from `TENDMEM_GITHUB_TOKEN`, `GITHUB_TOKEN` or
`GH_TOKEN` at each request and is sent only for locators an approved registry
entry names. Tests and the eval read recorded responses and never the
network. `check` reads remote sources only with `--remote`; `impact` and
`check --since` never fetch. IMPLEMENTATION.md choices 94 to 102 give the
details.

Built in 0.4: the GitLab reader, on the same terms. Its token, if any, comes
from `TENDMEM_GITLAB_TOKEN` or `GITLAB_TOKEN`, is sent only to gitlab.com, and
needs only the `read_api` scope; each reader reads only its own variables.
gitlab.com serves an issue's comments only to a token, so an issue reads
only with one; a merge request on a public project reads without. A token is
sent only for a locator an approved registry entry names, so an issue no
entry names never reads: it is unreadable with a fixed reason. A registry
that names the GitLab reader is approved together with the reader's name,
so an approval given before this version must be given again, and
`registry` status says so rather than calling the file edited.
Self-managed GitLab instances are not read in this version: the host is
fixed, as GitHub's is (choice 94). IMPLEMENTATION.md's GitLab reader choices
give the details.

## 7. sensitive-sidecar

Git cannot forget. A file removed in a commit is still in the previous commit
and in every clone. So text that may need erasing is kept out of git from the
start.

**Deciding.** Sensitivity is decided at capture: personal data, anything
credential-adjacent, or the user's call (`capture --sensitive`, or "mark that
sensitive" in a session). The capture tripwire for personal-data shapes
defaults a matching capture to sensitive and says so. Credential shapes are
still rejected outright. Memory is not a secret store.

**What goes where.**

| In git: the stub | In the sidecar entry |
|---|---|
| An opaque id (`s-` plus random characters) | `subject` |
| `type`, `mode`, `stance`, `status`, `scope` | `claim` and the markdown body |
| Dates and `confirmation` | `entities` |
| Each source's class and observed time | Each source's locator, selector, quote, and span digest |
| Each invalidation's kind and date | Each invalidation's detail and locator |
| A pointer's `read_before` and `if_unreadable` | A pointer's target and selector |
| A digest of the claim, keyed with the record's own key | Retraction reason and evidence text |
| `review` and `retrieval` values, with no free text | The down-weight reason and the locator of the last verification |

Nothing in the stub can carry the text. The id is opaque because a slug gives
content away. The only digest is keyed with the record's own key, because a
plain digest of a short claim can be guessed back. Its job is to tie a sidecar
entry to its stub. The schema
rejects a stub that carries any field from the right-hand column.
[sidecar-schema.json](sidecar-schema.json) defines the entry.

**Storage.** Both protections apply:

- **Untracked.** Entries live in `<store>/.sidecar/<id>.enc`. The directory is
  ignored by git, and `doctor` fails if it is ever tracked.
- **Encrypted per record.** Each entry is encrypted with a key used for that
  record only. Keys live in the operating system keyring, or in a key
  directory outside the store that the user keeps out of backups. A copy of
  `.sidecar/` in a backup or a sync folder is ciphertext. The keyring is used
  when one is available; on a machine without one (a CI runner, say) the key
  directory is the fallback. Neither location is written into the store's
  configuration, because that file is committed.

**One rule outside the sidecar.** A sensitive record appears only as its
opaque id and as digests keyed with its own key. That holds for proposal
files, inbox and rejection entries, receipts (the claim digest a
`confirmation` is bound to is keyed), read receipts, CI reports, and default
exports. Proposal text, the down-weight reason, and the locator of the last
verification live in the sidecar entry. The stub's body is empty, and the
kernel writes the names left on it from its configuration.

**Derived data.** The hot set
and the search index are uncommitted and rebuilt after any erase. A record
with a sensitive parent in `derived_from` is sensitive. The kernel sets it and
lint checks it.

**Erase.** `tendmem erase <id>` is tier 3: a person, one item at a time, typed
confirmation. It deletes the entry, destroys the key, cascades to descendants,
rebuilds derived data, sets the stub's `status` to `erased`, and writes a
receipt. There is no history rewrite. It works the same with a remote, and the
audit trail (that a record existed, its class, when it was erased, by whom)
survives.

The digest on the stub stays in git history, and it is harmless there: it was
keyed with the record's own key, and that key no longer exists, so nobody can
test a guess against it.

That also means an erased claim can be captured again from an old transcript.
`erase --block-recapture` is the opt-in for that case. It writes a second
digest under a store-wide key, so capture can refuse the same text. The cost
is stated on the receipt: whoever holds the store key can confirm a guess of a
short claim, such as a phone number. Off by default.

**What erase guarantees.** The text is unrecoverable from the store, from git
and every clone of it, and from any copy of `.sidecar/` that does not also
hold the key. What it does not reach is listed on the receipt: a backup that
captured the keyring, session transcripts and provider logs, content already
loaded into a running session, exports made with `--with-sensitive`, and the
source documents themselves.

**The costs.**

- Sensitivity has to be decided at capture. A record flagged later already has
  its text in git history, and only break-glass (DESIGN.md section 6) removes
  it.
- Sensitive records cannot be read in a plain `git diff` or a text editor.
  `tendmem get` and the UI show them.
- There is no text-level undo. Reverting a commit restores a stub's metadata.
  It cannot restore text that an amend replaced or an erase destroyed.
- The sidecar does not travel with `git clone`. On a machine without the entry
  or the key, a sensitive record renders as "sensitive record, content not
  available here". Moving the sidecar and keys between machines is the user's
  job.

## 8. subject-registry

[Draft and test subject rules](SUBJECT_REGISTRY.md) before
[activating them](SUBJECT_POLICY.md). The current file store needs the
module enabled and a person-approved digest. Enabling the strict preset
alone leaves subjects free-form until the first approval.

Free-form subjects are easy to adopt and easy to fragment:
`vendor/acme/approval` beside `vendors/acme-hosting/status`. Fragmentation
defeats the one-active-record-per-subject check, which is how duplicates and
contradictions are found without a model.

**Core, always on.** Lint warns when two active subjects are near-duplicates:
the same segments after singular and plural folding, a shared final segment
under sibling prefixes, or a small edit distance.

**Module on.** `subjects.yaml` declares the allowed prefixes and the record
types permitted under each:

```yaml
- prefix: vendor/*/approval-status
  types: [semantic]
  mode: pointer
- prefix: workflow/**
  types: [procedural]
```

Capture and apply reject a subject that matches no declared prefix, or a type
or mode the prefix does not allow. Adding a prefix is tier 2. This is a
declared, enforced schema for what the store may hold. In a database backend
it is enforced on every write path.

## 9. shared-scope

A store with more than one human. It is a risk module because approvals have
to be attributable, and on a git store the only identity available is the
commit author, which is forgeable.

| Backend | Who approved? |
|---|---|
| Git store with a dedicated remote | Whoever could push. `doctor` says approvals are not attributable. Suitable for a small team that trusts everyone with push access. |
| `db-backend` | The server resolves the writer's identity from its own authentication. No client sets it. Approvals are attributable. |

**Write path.** Several agents writing one store is where rules get silently
overwritten, so proposing is separated from integrating.

- Many writers append. An agent's capture is one new file in `inbox/`, named
  `<UTC-timestamp>-<random-suffix>-<runtime>.json`. Unique names mean
  concurrent writers do not collide at the file level.
- Publishing is fetch, rebase, push, retry, idempotent by id.
- One integrator at a time. `apply` is the only path into `records/`, under
  an exclusive lock with a digest check on every target.
- Receipts name the runtime and the approver.

A project store with one owner and several agents uses the same inbox without
this module.

**Conflicts.**

| Conflict | Handling |
|---|---|
| Two proposals change one record | The first to apply wins the digest check. The second is stale and is re-evaluated. |
| Two active records share a `subject` | Lint error. Merge, supersede, or narrow a subject. |
| Two records disagree and one outranks the other | The curator may propose superseding the lower one, citing the higher source. |
| Two records disagree at equal rank | `flag`. A person decides. Last write never wins by default. |
| Two rules cannot both be followed | `flag`, quoting both. |

The rules carried over from the coordination design are in
[DESIGN.md section 8](DESIGN.md#8-scopes-and-multiple-agents).

## 10. access-inheritance

[Capture with inherited readers](ACCESS.md) describes current file-store
behavior. The kernel validates the intersection at capture and checks it
again on reads. A newly incompatible declaration withholds a descendant
until repaired. Automatic rewrites, individual reader authentication and
cross-store promotion remain design goals.

**Target contract**

- **Inheritance.** A derived record's readers are the intersection of its
  parents' readers. Derivation can narrow an audience and never widen it.
- **An empty audience is a real value.** If the parents share no reader, the
  record is written with `readers: []`. No default read returns it to anyone,
  and only a tier 3 review can give it readers.
- **A missing `access` block means the store's readers**, and only a directly
  sourced record may omit it. A derived record always carries an explicit
  block computed by the kernel.
- **Revocation.** Removing a reader from a record removes them from every
  descendant. Per-reader derived data is rebuilt.
- **Crossing scopes.** A record in a wider store cannot be derived from one in
  a narrower store. Moving a private fact into a shared store is an explicit
  `promote`: a reviewed proposal that re-sources the claim against something
  the wider audience can read.
- **Widening is tier 3.**

**What files can and cannot do.** A git store has one access boundary: whoever
can read the repository can read every record and its whole history, and
revoking access does not reach a clone already made. On files this module
validates and inherits `access` and reports violations. Enforcement per record
needs `db-backend`.

## 11. import-restore

**Available now.** [Preview and stage local notes](IMPORT.md), or restore
an export. Staging always produces untrusted inbox drafts. Instruction
files are held for manual review. Neither automatic activation nor an
automatic curator pass runs, including with `import.mode=active_labeled`.

**Design target for foreign imports.** The remaining importer behavior
below describes the intended full module.

**`import <dir>`** reads a foreign or legacy memory directory, including
[agent-memory-kit](https://github.com/conorbronsdon/agent-memory-kit) stores.
Imported memory is semi-trusted: worth having, and it has earned nothing.
Every source is capped at `agent_report` (one already `untrusted` stays so),
`confirmation` and `last_verified` are dropped, and by default the result is
proposals that a person accepts singly or as a batch. A runtime's own native memory is
never read automatically.

Importers, each a small parser:

| Source | Notes |
|---|---|
| A Claude Code memory directory | Index and detail files. Entries fit the minimal profile once each has a source. |
| `AGENTS.md` and `CLAUDE.md` | Rules become `procedural` proposals that need a person's confirmation like any rule. See below. |
| The reference MCP memory server's JSONL | Entities and observations become records. Relations are kept in the body, not as edges. |
| Chat-assistant memory exports | A third party's summaries of a person's chats. Never `principal_statement` or `system_of_record`. |

**`import.mode`.** A setting in `config.yaml` with two values. `tendmem
init` asks which the person prefers and records the answer.

| Value | What import does |
|---|---|
| `propose` (default) | Everything arrives as a proposal that a person accepts singly or as a batch |
| `active_labeled` | An imported record that is not a rule, and whose subject no active record in its scope holds, goes active at once, labelled `imported, not yet reviewed` until the import pass has reviewed it. Everything else stays a proposal. |

Rules need a person in either mode, and so does an import that would
duplicate or displace an existing record. Moving to `active_labeled` lowers
protection, so an agent can request it and only a person confirms it. That
includes choosing it at `init`, by flag or by answer: the store starts in
`propose` until a person confirms.

**Imported rules.** With `authority` on, a rule cannot rest on an
`agent_report` source, so an imported rule cannot be applied as it arrives.
The proposal is held for a person. In the review step, before approval, the
kernel replaces the imported source with the reviewer's own statement: a
`principal_statement` source that quotes the wording and carries who and
when, beside the `confirmation` block. The reviewer approves that payload.
Apply binds it and re-runs the gate, which passes on the principal source.
That source's locator is the statement's entry for this item in the review
decision record, which the
kernel wrote and re-reads at apply like any other evidence.
The imported file is named in the body. The rule's standing comes from the
approval and never from the file.

**The import pass.** `import` ends by running a curator pass over the batch,
at once and under the ordinary pass budget. A person started the import, so
this needs no `scheduled-passes`. The pass reads each item's sources where
it can, finds duplicates of and conflicts with existing records, and
proposes `supersede`, `retract`, or `down_weight` through the normal review
flow. Imported text is never its evidence. An accepted import that the pass
has not yet covered is served with `imported, not yet reviewed` in its
provenance frame. The label is derived from the import receipt and the pass's run directory
(`proposals/<run>/`). It
is not a read state: most imports are `unverifiable` before and after.
`doctor` lists unfinished batches.

**`export <dir>`** writes the store in the plain-file layout with an evidence
bundle: for every record, its sources' quotes, selectors, and span digests;
its `confirmation` with the claim digest it was bound to; the receipts that
wrote it; and a manifest with the exporting store's profile and reader set.
Sidecar content is left out unless `--with-sensitive` is given, which is
tier 3. Without it, a sensitive record is exported as its stub alone: no
quote, selector, or span digest, and receipts that hold keyed digests only.
Restore has neither evidence nor key for such a stub, so it checks nothing,
marks it `last_verified.basis: unchecked` with no time, keeps its
`confirmation` unverified, and serves "content not available here" until the
entry and key arrive and a live check (a `confirm`) sets `basis: live`. DESIGN
section 4, review dates, lists every operation that writes that field.

**`restore <dir>`** loads this tool's own export into an empty store. It is
tier 3.

- **Verified against the export's own evidence.** The live sources may have
  changed or gone since the export. Restore does not read them. It checks that
  each quote and digest in the bundle is consistent, that each `confirmation`
  matches its claim digest, and that authority recomputes to the stored value.
  A record that fails is held for review.
- **Marked as such.** Restored records that were checked get
  `last_verified.basis: export` with the time of that check, and keep the
  `next_review` the export carried. They
  are served, labeled "checked at export", until the next curator pass reads
  the live source and sets `basis: live`.
- **No widening.** Restore compares the destination's effective audience with
  each record's readers, taking a record without an `access` block to have the
  exporting store's reader set from the manifest. A record that would become
  readable by anyone who could not read it before is held in `review/`, and
  restore lists the held records. Widening one is tier 3.

## 12. model-reviewers

Review time is the scarce resource. This module lets a model from a different
family than the curator review tier 1 items: `amend`, `down_weight`, `merge`,
and `supersede` on private-scope records with `consequence: low`,
system-of-record evidence, and high confidence.

It is a risk module and off in every preset. With it off, the tier is still
assigned and recorded, and every tier 1 item goes to a person. That record is
what lets the eval answer whether model review would have been safe on a given
store. The module refuses to turn on until the store has an eval run on
record. A model reviewer can accept or reject. It cannot edit, and its
decisions are reverted in bulk with one command.

## 13. scheduled-passes

Lets a curator pass start on a schedule. Its only output is a proposal
artifact, under the weekly token cap.

This goes one step past the coordination design this project builds on, which
allowed only deterministic work to run unattended. A scheduled curator pass
uses model judgment, even though it can only propose. That is why it is a risk
module, off in every preset. Deterministic maintenance needs no module:
rebuilding derived data, moving expired records to `review/`, computing which
reviews are due, detecting changed source digests.

No module allows unattended apply above tier 0. Nothing polls the store and
acts.

## 14. hybrid-index, extra-curators, cost-ledger

**hybrid-index.** The [temporary search index](INDEX.md) uses keywords,
phrases, entities and episodic tie breakers over eligible records. A batch
reuses one scan. No model or extra package is required. Sensitive words
stay out of the index and the next call starts from fresh eligibility.
Ranking cannot change record status or authority. Embedding search remains
a possible future signal.

**extra-curators.** Each is a prompt that asks one question.

| Curator | Question | Output |
|---|---|---|
| `contradiction` | Do two active records give guidance that cannot both be followed? | Always `flag`, citing the two records' ids and digests, which the gate accepts for flags only. A person decides which is right. |
| `pattern` | What recurring friction across sessions has no record yet? | `add` only, for human review. |
| `lineage` | Does a derived claim conflict with a current direct parent? | `flag` for human review. |

Enable each curator separately. To compare a [derived
memory](ACCESS.md) with its parents, start in the store directory.

```sh
tendmem config set curators.lineage on
tendmem curate lineage --plan
```

Read the plan locally or give it to an authorized runtime. It contains
claims, subjects, stance, dates, parent IDs and file digests. It omits
bodies, reader lists, source references and evidence quotes. Each comparison
requires the entire family to fit the pass budget. A shared ancestor counts
once. The plan omits ambiguous IDs, pointers, sensitive or ineligible
records, empty audiences and records outside the store scope. A changed
or unreadable checkable source also excludes that branch. A session claim
without a checkable source remains a stored claim.

The kernel does not run a model. Follow the prompt to prepare a JSON
array of flags, or `[]` when nothing conflicts. A wording change alone
does not justify a flag. Save it outside the store and submit it with
`tendmem curate lineage --proposals /path/to/flags.json`. Each flag targets
the child and cites exactly the child and one conflicting direct parent.
The gate rechecks selection and digests. The pass writes proposals and a
receipt. A person can inspect the run with `tendmem review RUN`. There is
no automatic regeneration.

To look for a correction that keeps coming back, turn on `pattern` on its
own and start in the store directory.

```sh
tendmem config set curators.pattern on
tendmem curate pattern --plan
```

The plan lists the id, subject, type and claim of each eligible record, so
a runtime can tell new friction from friction a record already covers. It
omits bodies, sources, quotes, reader lists, sensitive records and any
record with a reader list (restricted or empty), and it
reads no source. The runtime proposes a JSON array of `add` items, or `[]`.
Each add gives a `record` with `subject`, `claim` and optionally `type`
(only `semantic`), its `reasoning`, and `evidence`: at least two
spans with selectors, in at least two different files under the source
root, such as saved session notes. Submit it with
`tendmem curate pattern --proposals /path/to/adds.json`.

The gate reads every span itself and refuses an add that rests on anything
it cannot read and select now, on memory content, or on one file only. Two
items in one file count once, even under two names for it, such as a hard
link; the same text in two files counts as two places. The very same
span (one file, one selector) given twice is refused; the same text at two
places in one file is not, though that file still counts once. It refuses a subject
an active record already holds, a retracted claim, personal-data or
credential shapes anywhere in the proposal (reasoning and selectors
included), any `regex` selector or any backslash in a selector (a
pattern or a `json_path` escape can spell a value no shape check reads),
any type but `semantic`, and any other field: an add never sets authority, access, hot delivery,
lineage or its own id. The kernel assigns the id. One pass keeps one add
per subject, and a subject whose add is still undecided in an earlier run
gets no second one, including one a person accepted that has not been
applied yet. An add whose apply went stale or was refused is closed for
this rule, so a later pass may propose the subject again from fresh
spans while the stale item also stays in the review queue; apply's
subject check means at most one of them is ever written. Once an add is applied, the record governs its subject: if
the record is later retracted, a new add may propose the subject again. A
rejected add is not proposed again from the same spans, whatever its new
subject, wording or selector, nor padded with extra spans from the same
files (check 7): an add sharing a span with it must cite a file it did
not. An add sharing no span with it is judged on its own. A span is its text in its file: the same text at another place in the same file is the same passage, and reaching the same text through another selector is still a replay. A replay citing a narrower or wider span (different text) is a new suggestion that a person sees again; that is an accepted limit.
The same span rule keeps one recurring correction to one change whatever
its subject: an add that repeats an add kept earlier in the pass, one
still open in an earlier run, or one that applied and whose record is
still active is refused, under any subject. An applied add is compared in
both directions at curate, as at apply, so a wider add that apply would
refuse is never sent to review; an open one is compared in one direction,
so a person can still choose the wider add. Rejections are checked at
curate. At apply an add is refused if it and an add whose record is still
active repeat each other by that rule in either direction, so twins
accepted together write one record whatever the apply order. Two adds can
both be written only if they share no span, or each cites a file the other
does not and neither covers all of the other's spans. Adds are
compared by spans, not claims: two different corrections selected through
the same section count as one, so the runtime should select only the lines
of each correction.
Paths are compared as the file system spells them under the source root,
so another case spelling is the same path; a copy or hard link under
another path is new evidence and needs a new review. The kernel assigns
each add an id no record and no open add holds. The gate checks that two readable places
exist; the person reviewing judges whether the correction really recurs,
since copying a file can manufacture a second place. A person reviews each
add, and a separate apply rechecks every span, the subject and any twin's active record before it
writes the record, stamped by the kernel from its sources. An add sets no
reader list, so on a strict store, which requires one, `curate pattern`
and its `--plan` are refused up front and show the runtime nothing;
capture the record yourself there.

**cost-ledger.** Run `tendmem budget --usage` to see weekly selection
estimates, estimated input tokens per applied correction and an estimate
for hot-set lines matched in existing local read receipts. Add `--json`
for aggregate data. The report counts only applied corrections whose
reviewed actions can be verified. It adds no tracking. Missing estimates
stay unknown and the figures cannot establish provider charges. See
[Cost estimates](COSTS.md) for the calculations and coverage limits.

With the cost ledger enabled, [`tendmem budget --intervals`](INTERVALS.md)
checks current local evidence. It suggests shorter review schedules and
flags groups where a pointer may help. It never changes a record.

With this module off, new passes omit the token breakdown and neither
report is available. `tendmem budget` still shows limits.

## 15. mcp-server and ui

By default MCP offers `recall`, `get`, `why` and `history`. The optional
request mode adds `capture`, `propose` and `config`. The read-only explorer
checks sources and displays pending reviews, history and settings.
The following describes the planned full interfaces.

**mcp-server.** Tools: `recall`, `get`, `why`, `history`, `capture`,
`propose`, and `config`. Capture and propose write proposals. `config` reads the
configuration and requests changes under the rule in section 1: a change that
adds protection applies, and one that removes it waits for a person. There is
no `apply` tool and no `erase` tool. An agent connected over MCP can suggest
and cannot integrate.

**ui.** It starts as a static page: `review --format html` writes one HTML
file from a proposal run, with each record before and after and its evidence
inline, and the person still accepts through the CLI. `tendmem ui --approve`
adds review decisions to the served page (DESIGN decision 53): accept,
reject or acknowledge one item, then apply the recorded decision. Configuration changes,
erase, scrub, restore, flag resolutions and JSON value types stay at the
terminal. The served version is a
local web page on the loopback interface with three views:
configuration (toggles, protections off, pending changes), the review queue
(record, evidence quote, and selected span side by side), and history.

The UI is a person's interface. Confirmations made in it count as the person's
because the page is served locally to the user's browser. It exposes no
endpoint an agent is meant to call, and the design does not claim a local
agent could not reach it. The threat model lists that.

## 16. db-backend

A database behind the storage contract in DESIGN.md section 9, for teams. It
must pass the same conformance suite as the file backend. Four properties are
required of it, and each closes a gap the file backend states openly.

1. **Proposals as branches.** A proposal is a branch of the store that a
   person merges. Review sees the exact difference, and merge is atomic. The
   backend's time travel maps onto `history --believed-at`: what the store held on a
   date is a query.
2. **A write policy on every write path, with server-resolved identity.**
   Every write is checked against a policy (who may propose, who may merge,
   which subjects), whichever client or interface made it. The writer's
   identity comes from the server's own authentication. No client supplies it.
   This is what makes approvals attributable in shared scope.
3. **A declared, enforced schema.** The subject registry and the record schema
   are enforced by the backend on write. A client that skips the kernel cannot
   insert a record that breaks them.
4. **An open storage format with plain-file export.** The stored form is
   documented and readable without the tool, and `export` always produces the
   plain-file layout. Portability does not depend on the backend continuing to
   exist.

It depends on `access-inheritance`, which cannot be switched off while this
backend is on, so no toggle widens who can read an existing record. It also
provides what files cannot: per-record access control that is enforced, revocation that takes effect at the next query, and erasure that can
be attested to, with rows, index entries, and derived rows deleted in one
transaction and the backup retention horizon stated on the receipt.

**Merge is integrity, not truth.** A merged branch tells you who approved a
change and that the store is consistent. It does not tell you the change is
still right next month. The curator runs on top of this backend exactly as it
does on files.

## 17. read-receipts, ci, dependencies, ablation

**read-receipts.** Each session appends the ids and digests the kernel served
it to `.local/reads/<session>.jsonl`. The log is local and untracked. It is
not derived data, because it cannot be rebuilt, and it is lost with the
machine. `why <id>` reads it to answer "which sessions loaded this", and an
adapter can add a `Memory-Read: id@digest` trailer to a commit so the
question can be asked of a change later. Sensitive records appear by opaque
id only. A capture appends its id to the same file, so `why` can also list what
a session saved after it loaded a record. That order is not evidence of use.

**ci.** A pre-push hook and a GitHub Action around `impact --ci` and
`check --since`. The report is markdown for a pull request comment: each
affected record's id, its read state, and whether a proposal is open. It
holds no claim text and no evidence quotes by default, because the people who
can read a pull request are not always the people who can read the store.
`--with-text` adds the proposal diff for teams where the two audiences match.
The job reads a project store checked out beside the code. It never applies
anything. A hosted runner is optional. The hook does the same
work locally. Built in 0.2: `tendmem ci report`, `ci install-hook` and the
composite action in `ci/github-action/` ([CI.md](CI.md)).

**dependencies.** `depends_on` names assumptions: another record, a subject,
or a source locator ([schema](record-schema.json)). When one changes, the
dependent is labelled "depends on a changed record" at recall and queued for
the curator. It stays eligible. `tendmem whatif <id>` walks `derived_from` and
`depends_on` in reverse and lists what would be stale (derived) and what
would be flagged (dependent) if that record were retracted. There are no
environments, labels, or solver. Three rules keep the edge from becoming an
attack surface or a second source of truth:

- The edge lives on the dependent, so a record can flag only itself.
- Adding or removing an edge is an `amend` proposal, reviewed like any other.
- Lint reports edges that point at nothing. An unmaintained edge is noise,
  which is why the module is optional.

**ablation.** `eval value` replays recorded tasks with one record on and off
and reports the change in correctness, tool calls, and tokens, then suggests
keep, make a pointer, or drop as a `down_weight` or `retract` proposal. It
needs replayable tasks and many runs per record, so it is expensive and
noisy. Every result states its sample size and says "too few runs to
conclude" when that is the case. Usage counts are never used as a stand-in.

## 18. context-drift

[context-drift](https://github.com/conorbronsdon/context-drift) is a
deterministic checker for the files agents read: copied facts that drift from
a canonical value declared in `.ssot.yaml`, vendored skills that fall behind
their upstream, and instruction files past a runtime's load limit. It makes
no model calls.

The two tools cover two layers:

| | Instructions layer | Beliefs layer |
|---|---|---|
| Tool | context-drift | this one |
| Holds | `AGENTS.md`, `CLAUDE.md`, skills, docs | Memory records |
| Check | Exact comparison against a declared canonical | Span digests, then a curator and a reviewer |
| Fix | A proposed value, applied by a person | A proposal, applied after review |

What the module does, using what that tool has today:

- **Source declarations.** A fact's `canonical` entry in `.ssot.yaml` (a file
  plus a one-group regex or a JSON path) is the same shape as a source with a
  selector. The module reads the manifest and offers each canonical as a
  `sources.yaml` entry, which is why the module depends on
  `source-registry`. Accepting one is tier 2, like any registry change.
- **Change events.** Its pre-commit hook runs `check` on every commit, and
  its GitHub Action runs the same check with a JSON option. The module adds
  `check --since` beside it in the same hook, and reads the `check --json`
  report so a drifted or moved canonical marks the records that cite it.
- **Budgets.** That tool's `budget` command and the manifest's `budgets:`
  entries report when an instruction file passes a runtime's load limit and
  which sections fall off the end. The module runs it for instruction files.
- **Lint.** The `lint` curator runs its `check` and reports the result beside
  the store's own findings.

Built in 0.2 as `tendmem drift sources | events | budget` and `lint` with the
module on (IMPLEMENTATION.md choice 104). The module prints registry
candidates and never edits `sources.yaml`; the checker's report is read as
untrusted input.

Proposed, and not built on either side: a shared source-declaration format so
one file serves both tools, and one limits table that covers the hot set as
well as instruction files.

## 19. eval-adapters

An adapter lets the evals in [EVAL.md](EVAL.md) run against something other
than this tool. The contract is three calls: load a fixture's history, run
whatever maintenance the system has, and answer probes into a JSONL file.
Planned adapters: other memory systems at pinned versions, and a plain
`AGENTS.md` or `CLAUDE.md` with no memory tool. An arm a system cannot run is
marked not applicable and is not scored as a failure.

**Recall benchmarks.** People will ask for a recall score. The module can run
the benchmark from *LongMemEval: Benchmarking Chat Assistants on Long-Term
Interactive Memory* (arXiv 2410.10813), because it is permissively licensed
and includes knowledge-update and abstention questions. Any number is
published with the model, the date, and the method. Recall is not this
project's claim: a newest-wins rule can score well on conflict questions
without correcting anything, which is why the correction results come first.
