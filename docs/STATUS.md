# See what needs attention

From a store directory, start with `tendmem status`. From elsewhere,
put `--store PATH` before `status`. The scan reads local store metadata,
including outstanding decisions. It makes no source or model calls,
opens no private sidecars and writes no files.

```sh
tendmem --store PATH status
tendmem --store PATH status --days 14 --json
tendmem --store PATH status --days 0 --fail-on-attention
```

## Choose the next step

| If you see | What to do |
| --- | --- |
| A configuration warning or damaged files | Run `tendmem doctor` for the layout and configuration or `tendmem lint` for individual records. |
| Inbox drafts | List the [drafts](INBOX.md), then inspect the evidence before deciding. |
| Pending proposals | Inspect `tendmem review RUN`. The count covers undecided items across all runs. The suggestion opens the first run. |
| Accepted without an apply | Check `tendmem review --queue` and inspect the original decision. |
| Stale or refused at apply | Find the run in the queue and inspect `tendmem review RUN --outcomes`. Check for a reopened item before requesting a fresh flag. |
| Unknown outcomes or unverified evidence | Run `tendmem doctor`. Do not retry a write based on an incomplete history. |
| A configuration request | Inspect `tendmem config get`. A request stays pending until a person confirms it. |
| A source changed at the last comparison | Run `tendmem check` for fresh local results. Keep the source and capture dates in view. |
| A review, validity or invalidation deadline | Preview `tendmem curate rot --plan`. Inspect the evidence before proposing a change. |

Status uses the same verified decisions and receipts as the [review queue](REVIEW.md).
Only undecided items count toward `pending.reviews`. Accepted work without
an apply, unresolved outcome warnings and incomplete scans appear separately
in `attention` and trigger `--fail-on-attention`. A stale or refused outcome
can remain visible after a separate follow-up. Counts describe different
conditions and can overlap.

The inventory counts ordinary files marked active even after a deadline
has stopped them appearing in recall. It counts each memory once at its
first deadline. A review date and a `date_reached` condition take effect
on the day itself. A `valid_to` date includes that day. Use `--days 0`
to exclude upcoming deadlines. The default window is seven days, with
a maximum of 365.

**Last checks can be stale.** `evidence.verified` means that a previous
completed comparison matched. A newer check may find a change. A partial
or failed check leaves the last completed result intact. A different
source root, selector, locator or digest prevents reuse. The disposable
cache can be missing, which counts as no result. Records with no checkable
source have a separate count. Neither absence is a fresh verification.

The report includes a count of skipped sensitive stubs. It omits claims,
source locations, record IDs, draft names and personal statements. Treat
store activity, dates and review run names as private. Commands are
suggestions to read, never instructions for a script to execute.

## Find the memories about to leave recall

Use a private terminal to see IDs for individual records. For example,
the following command lists records missing a deadline, those that have
reached one and those that will reach one in the next 14 days.

```sh
tendmem --store PATH status --deadlines --days 14
```

Check the **hot** and **procedural** entries first. Hot marks the saved
setting. It cannot tell you whether that memory is eligible for the
next session. The report includes expired IDs so you can find them even
after recall has stopped returning their claims. Review the evidence
before deciding whether the record should be renewed or replaced.
A `valid_to` date is inclusive, so the days left count includes that day.

Add `--json` to read `deadline_details.items`. Each entry includes the ID,
two flags and the first boundary, or `null` if it is missing. Claims,
subjects, source paths and sidecar contents stay out of this report.
Sensitive stubs are skipped. The `withheld` count includes entries whose
ID cannot be shown, for example when the audience is empty. IDs can
reveal names and topics, so leave this option off in shared logs.

In Python use `memory.status(days=14, include_deadlines=True)`. In
TypeScript use `await memory.status(14, { includeDeadlines: true })`.

## Use in a script

`status --json` prints a report with `records`, `deadlines`, `evidence`,
`pending`, `unreadable`, and an `attention` list of next steps. With
`--fail-on-attention`, a nonempty list makes the command exit 1 after
printing the report. A refused scan also exits 1, with a diagnostic on
standard error. Require a valid report before reading counts. For direct
clients, use [Python](PYTHON.md) or [TypeScript](../sdk/typescript/README.md).
