# Try Tend for four weeks

Choose one recurring task where a stale answer costs you time. A build
command, release checklist or reporting schedule works well. Start with
a file store on one machine, one writer and a small set of ordinary
local files you are allowed to use. Keep your existing source of truth.

**Keep the pilot private.** Anyone who can read the store can read
ordinary records and Git history. Leave out credentials, personal
information and confidential material. Keep the store outside synced
folders and shared repositories. These steps do not require a model,
API key, agent integration or Git remote. There is no automatic feedback
submission.

For an automated rehearsal, run the [offline wheel check](INSTALL.md)
with the matching `ci/installed.py` script. It creates disposable stores
and checks the warnings from the CLI and MCP. Use the [private log](#private-pilot-log)
to track real use separately.

## Decide when to switch

Agree on the task, the owner of its source and how to restore the current
lookup. Keep routing and required startup instructions in their existing
locations. Use a pointer for facts that should be read live. Compare old
and new answers before changing a default.

In a disposable copy, try a normal read, a changed answer and a missing
file after a successful read. For the last case, check that the pointer
reports an unreadable target and the agent asks for current evidence.
Restore the source and try again in a fresh session. Keep using the original
lookup if the warning disappears or a required step is lost.

Switch only this task after the comparison passes. Keep one writer and
avoid copying the same change into both systems. If you see a privacy
problem, a silent stale answer or a missing required instruction, stop
the pilot integration, restore the original lookup and verify a new
session. Keep a private record of the reason.

## Week 1 — Try a known answer

[Install Tend](INSTALL.md) and check your Git identity. For this practice
exercise, start in an empty private directory outside any Git checkout.
Run all the examples from that same directory. The shell examples use
a fictional schedule.

```sh
mkdir project
printf '%s\n' '| Service | Cadence |' '|---|---|' '| Reports | weekly |' > project/schedule.md
tendmem init memory --source-root ../project
tendmem --store memory capture --id pilot-reports --subject releases/reports \
  --claim 'Reports run weekly.' --source schedule.md \
  --select '{"kind":"table_row","key_column":"Service","key":"Reports"}' \
  --invalidated-if 'source_changed:The reporting schedule changes.'
tendmem --store memory recall reports
```

Look for `verified`. This means the selected row matched its stored
digest. You still need to judge the claim and the source. For real use,
pick a separate store with your own local source directory and use
[guided capture](SELECTORS.md). Start a private log with the first day of
actual use and the task you chose. A demo alone cannot establish four weeks
of use.

## Week 2 — Catch a change

On at least two different days, ask Tend for something you would otherwise
look up by hand. Compare the result with the current source. Record when
the result helped and when you had to check something else.

In the **practice directory only**, replace the fictional schedule.

```sh
printf '%s\n' '| Service | Cadence |' '|---|---|' '| Reports | daily |' > project/schedule.md
tendmem --store memory check
tendmem --store memory recall reports
tendmem --store memory why pilot-reports
```

Expect `source changed` alongside the old weekly claim. The new row says
daily. Tend leaves the saved claim intact. Check the current source before
acting. Keep the output of `why` private because it can include excerpts
and session identifiers.

## Week 3 — Inspect what needs attention

Run these commands in a private terminal, substituting your own store.

```sh
tendmem --store memory status --days 14 --deadlines
tendmem --store memory review --queue
tendmem --store memory lint
```

[Status](STATUS.md) uses prior comparisons. Run `check` to refresh them.
Pick a record that changed or has a review due. Can you tell which source
supports it and what would make it expire? Check `history` for a specific
ID if needed. Record any confusing wording. If you have [inbox
drafts](INBOX.md), inspect one and compare it with its evidence. A pilot
never requires you to approve a draft, renew a record or relax a setting.

## Week 4 — Decide what to keep

Repeat the original task without looking at the week-one notes. Compare
the time and confidence required with your old workflow. Record any
missed changes, expired answers or unexpected omissions. If portability
matters, [preview a restore](RESTORE.md) into a separate empty destination.
An export can include private history and omits some local state.

After at least **28 elapsed days** of real use, record the last day of use
in your private log. If you stopped early, record the actual interval and
what stopped you. File-store experience covers only the file backend.
The [release checklist](RELEASE.md) separately tracks outside participants,
database use and issue triage.

## Troubleshooting without sharing a store

| Symptom | Local next step |
| --- | --- |
| Command missing | Reopen the environment and check `tendmem --version` against the [installation guide](INSTALL.md). |
| No store found | Put `--store` and the store directory before the command. Select the directory containing the store configuration. |
| Source cannot be verified | Check the source root relative to the store, file availability and selector. A rename or duplicate row can break a selection. |
| Expected memory absent | Check [search](SEARCH.md) filters, status and deadlines. Inspect its history privately before changing anything. |
| Configuration or layout problem | Keep a private backup. Inspect ordinary `doctor` and `lint` locally. Review a change before accepting it. |

For a smaller diagnostic, use the opt-in support command.

```sh
tendmem --store memory doctor --support
```

It prints one JSON object locally. Exit 0 means the basic checks passed.
Exit 1 means something needs attention. Even without a store, the report
can show installation details. A null field means that check could not
be completed. The report includes the OS family, Python and Tend versions,
Git availability on PATH, the count of bundled web assets, configuration
shape, Git directory presence, and counts of missing layout directories,
missing ignore entries and module dependency problems.

The command reads small, regular configuration and ignore files up to
128 KiB each. It skips links and hard-linked files. It never launches Git,
opens a keyring, follows configured source locations, reads memories or
contacts a service. It cannot establish that Git works, that configuration
was approved, that records are valid or that the store is healthy. Ordinary
`doctor` checks more and can update the local remotes ledger. Keep that
output private.

## Private pilot log

Keep a copy outside your store and shared folders. Use broad task categories
and counts. Leave out names, record IDs, claims, paths, excerpts and secrets.
This log is for your own review. Nothing is submitted.

### Baseline

- Build or wheel digest
- Backend and platform
- Recurring task
- How I check the answer today
- Usual time and number of lookups
- First day of real use

### Observations

Record one row per day you try the task. Add rows as needed.

| Day | What I expected | What I observed | Did I check the source? | Time spent | What slowed me down? |
| --- | --- | --- | --- | --- | --- |
| | | | | | |

### Weekly prompts

1. Could I save one fact and tell what evidence would invalidate it?
2. When the source changed, did I notice the warning before using the old answer?
3. Could I find an upcoming deadline and tell what needed review?
4. Could I repeat the task without my earlier notes? Was it faster or more reliable?

### Final review

- Last day of actual use and elapsed days
- Times I caught a stale answer
- Changes I missed, relevant memories I could not find, or expired claims I saw
- Time and number of lookups now
- One change I would make to the commands or record format
- What I would keep using, or why I stopped

Record the actual interval if you stop early. A demo or an idle store does
not establish 28 elapsed days of real use. Before sharing any feedback,
review a separate summary for private details.

## Private feedback template

Use one copy per issue. Keep this note outside the store. Use a made-up
alias and synthetic examples. Version combinations and usage intervals
can still identify a participant. Review every field before choosing
whether to share anything through an agreed private channel. Omit the
support report if it discloses more than you want. Never attach a store,
export, credentials, terminal transcript, screenshot or real source file.

```text
Participant alias
Backend and actual period of use
Task and approximate frequency
What I expected
What happened and how often
Minimal reproduction using fictional data
Effect on my workflow and any workaround
CLI or file format change requested, if any
Existing commands or files that the change might break
Migration I would need, if any
Optional reviewed installation details
What I consent to share or have retained
```

If you encountered no issues, say so. Report only the time you actually
used the store. Keep publication and attribution as separate decisions.
