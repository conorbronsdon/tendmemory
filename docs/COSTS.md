# What does your memory cost?

Use the cost ledger to see how much material a curator selected, how
often that work led to a correction, and how much of the hot set you can
account for from existing local receipts.

```sh
tendmem budget --usage
tendmem budget --usage --json
```

Both commands read existing evidence. They create no new receipts,
regenerate no hot set and make no model calls. The report includes only
aggregate numbers and status labels. It omits names, IDs, source paths,
statements and memory text.

## Reading the report

**Weekly maintenance.** Each UTC ISO week shows passes, records selected,
source reads, proposals kept by the gate and proposals rejected by the
gate. The selected input estimate rounds each entry up at four characters
per token. It includes separate totals for values, pointers and other
entries. Lint contributes zero estimated model tokens.

**Applied corrections.** The ledger divides total estimated selection
tokens across measured passes by the number of corrections actually
applied from those passes. For example, if three passes selected 900
tokens between them and two corrections were applied, the report shows
about 450 selected tokens per correction. The work from a pass that
produced no change still counts. A later apply can change this average.

Only a supersession, repoint or retraction counts as a correction. A
flag counts only if a person resolved it into one of those changes and
the kernel applied that resolution. Confirmations, amendments, merges,
weight changes, direct requests, stale items and refusals do not count.
Kept proposals and pending reviews have no effect on the denominator.
The average measures effort. Correctness still needs separate evaluation.

The ledger uses counted pass and apply receipts. It checks the proposal
and review files against their receipt digests and validates the reviewed
action and its outcome. An edited receipt, missing decision file or
ambiguous outcome makes the ratio unknown. Older passes without a token
estimate and their applies are outside the measured population.

**Matched hot-set lines.** The ledger matches each local read receipt's
record ID and full digest against intact memory lines in the last local
`.derived/INDEX.md`. It counts repeated matches, estimates each matched line
at four characters per token rounded up and divides by the number of
distinct local sessions with a match. Two sessions with three matched
lines costing 20 tokens each would average 30 matched tokens per session.

The [read logs](READ_RECEIPTS.md) contain no load type, time or full
prefix. An unmatched digest could be an ordinary recall or a hot line
that has since changed. Those rows are reported separately. Sensitive
entries have no digest and are excluded entirely. Empty loads, headers,
session-start source cues, sessions without receipts and previous versions
of changed lines cannot be priced. An index refresh can change which
historical lines still match. These editable local files carry no authority.

The scan considers at most 1,024 eligible local logs and 8 MiB of log
data. A skipped oversized file, unreadable log or malformed row marks the
result partial. A missing index, disabled read receipts or no matches
leaves the average unknown. Capture-off sessions add no measurements.

## Using the JSON

- `weeks` lists measured pass totals, newest week first.
  `unmeasured_passes` and `uncounted_receipts` describe gaps.
- `corrections.estimated_tokens_per_correction` is null when there are
  no applied corrections or no reliable denominator. Check
  `corrections.status` and `corrections.applied_corrections` together.
- `sessions.estimated_tokens_per_matched_session` covers matched lines
  only. Check `sessions.status`, `sessions.partial` and
  `sessions.unmatched_rows` before comparing reports.

Keep null values distinct from zero. The estimates omit model outputs,
prompt overhead, caching, model-specific tokenization and provider pricing.
They cannot establish a complete session total or a bill.

The `cost-ledger` module is required for usage reporting. With it off,
new passes omit the token breakdown. Plain `tendmem budget` always shows
configured limits. Session estimates also require `read-receipts`, which
you can leave off while using the weekly report.
