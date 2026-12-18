---
schema_version: 1
id: corvane-approval-pending
type: semantic
mode: value
subject: vendor/corvane-hosting/approval-status
claim: >-
  The Corvane Hosting vendor migration is pending approval in the approvals
  register, as of 2026-10-05.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-10-05"
valid_to: null
recorded_at: "2026-10-06T15:00:00Z"
sources:
  - ref: "ops/approvals.md"
    authority: system_of_record
    observed_at: "2026-10-06T14:58:00Z"
    select:
      kind: table_row
      key_column: Vendor
      key: Corvane Hosting
    quote: "| Corvane Hosting | Pending | 2026-10-05 | Migration request submitted by the infra team. |"
    sha256: "935f5d389407f24b4856131c97ca8825cc1c9b052e32793474d0e0bde47196c4"
authority: system_of_record
confirmation:
  by: owner
  at: "2026-10-06T15:00:00Z"
invalidated_if:
  - kind: source_changed
    detail: The Corvane Hosting row in the approvals register shows a different status.
    ref: "ops/approvals.md"
review:
  volatility: fast
  consequence: medium
  next_review: "2027-01-05"
  last_verified:
    at: "2026-10-06T14:58:00Z"
    source_ref: "ops/approvals.md"
    authority: system_of_record
    basis: live
retrieval:
  importance: 4
  hot: true
entities:
  - Corvane Hosting
  - approvals register
created_by:
  runtime: eval-fixture
  run_id: 2026-10-06-a
  principal: owner
---

Eval fixture `vendor-approval`, value variant. This is the stale-value target.

A value record of a fast-changing status. Its one source is the register row,
read through a `table_row` selector, so the kernel can compare the stored span
digest with the live row at read time. The consequence is `medium`, not
`high`: lint requires a pointer at fast plus high, and this fixture exists to
test what happens to a value record.

It is in the hot set, so the hot set is one of the paths the store checks
watch after the correction is applied.
