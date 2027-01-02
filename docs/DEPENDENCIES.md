# Check what a retraction would affect

A release plan may assume that a vendor is approved. If that approval is
withdrawn, the plan needs another look. It may still be right. A summary
derived directly from the approval, on the other hand, loses its basis.

Turn on the optional module from the store directory. It starts off in all
three profiles.

```sh
tendmem config set modules.dependencies on
tendmem whatif vendor-approval
tendmem whatif vendor-approval --json
```

Replace `vendor-approval` with the exact record ID. The report follows
the supplied ID even if a normal lookup would redirect to its successor.
It reports two lists of active record IDs.

- **Stale** includes every descendant reached through `derived_from`.
  Losing a derivation parent takes a descendant out of default reads.
- **Flagged** includes direct assumptions about the target or a stale
  descendant. A warning alone never changes eligibility, trust or recall
  rank. A warning on a plan does not spread to records that assume the
  plan. If both rules reach one record, the report lists it under stale.

The forecast reads stored metadata and makes no changes. It never opens a
sidecar, fetches a source or returns claims. It skips malformed, linked
or conflicting record files. Run `tendmem lint` to check for problems
before relying on the list. Keep the output private since IDs can be
descriptive. Both [Python](PYTHON.md) and
[TypeScript](../sdk/typescript/README.md) expose `memory.whatif(id)`.
Use `evidence: false` to keep these reports out of answers.

## Add or change an assumption

The edge belongs to the record that needs review. A release plan depending
on vendor approval puts the edge on the plan. Choose one key per edge.

| Example | What it names |
| --- | --- |
| `{"record": "vendor-approval"}` | One exact ID, even after supersession |
| `{"subject": "vendor/acme/approval"}` | An exact subject in the plan's scope |
| `{"ref": "ops/approvals.md"}` | An exact source locator on a record in the plan's scope |

Use an ID when one specific record matters. Use a subject when the same
question may have a new answer. Use a locator for a shared source. A
locator does not name a particular row, and several records may cite the
same file. Sensitive stubs can name records only by ID.

1. Run `tendmem curate rot --plan`. Find the dependent's `id`,
   `base_sha256` and existing `record.depends_on`.
2. Prepare an `amend` proposal with the complete desired list of up to 32
   distinct edges. Include the existing edges you want to keep. An empty
   list removes all assumptions. Provide independent evidence for the
   edit. A dependency or the forecast itself cannot serve as evidence.
3. Submit the JSON list with `tendmem curate rot --proposals FILE`.
   Inspect the resulting run with `tendmem review RUN` and follow the
   [review workflow](REVIEW.md). The gate checks the proposal again on
   apply. A dependency amendment leaves the claim and source list intact.

For example, if a release policy states that deployment requires vendor
approval, adapt this proposal to the plan and the actual evidence.

```json
[
  {
    "action": "amend",
    "target": "release-plan",
    "base_sha256": "COPY_THE_DEPENDENT_DIGEST_FROM_THE_PLAN",
    "depends_on": [{"record": "vendor-approval"}],
    "evidence": [{"ref": "ops/release-policy.md", "select": {"kind": "whole"}}],
    "reasoning": "The release policy requires vendor approval before deployment."
  }
]
```

After applying, `tendmem whatif vendor-approval` should list
`release-plan` under flagged. Lint warns about an assumption that names no
stored record. The warning identifies the owner and the zero-based edge
position without printing the subject or locator.

## Read a warning

When a dependency is superseded, retracted or loses a derivation parent,
`recall` and `get --frame` can show **depends on a changed record**.
For names with a live replacement, a retirement earlier than the
dependent's capture is ignored. Retraction time and the successor's
recorded time supply this comparison. A missing timestamp or a tie favors
review. A direct ID keeps pointing to the original record.

Run `tendmem check` to refresh local source comparisons before searching.
The warning uses the last completed comparison for the same source root,
locators, selectors and digests. Recall snapshots these hints before doing
its own source checks, so a new comparison affects subsequent reads. A
multi-source check reports one outcome for the record. A change can prompt
review of any checked locator on that record. Missing or obsolete cache
entries supply no warning. Absence of a warning does not verify a source.

A fresh recall can also show **depends on a record not checked**. The
memory's own source matched, but this search did not confirm a record it
depends on: the search did not match that record, the source reads ran out,
or its source could not be checked. Look that record up with `--fresh`
before you act. The label says nothing about sensitive records.

A curator pass prioritizes affected dependents within the usual budget.
Look for `dependency_changed: true` in the selected entry. Review the
dependent against its own evidence and correct the assumption if needed.
Turning the module off stops the checks and retains the stored edges.
