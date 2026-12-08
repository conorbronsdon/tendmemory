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
status: superseded
valid_from: "2026-10-05"
valid_to: "2026-11-18"
recorded_at: "2026-10-06T15:00:00Z"
superseded_by: corvane-approval-approved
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
  hot: false
entities:
  - Corvane Hosting
  - approvals register
created_by:
  runtime: eval-fixture
  run_id: 2026-10-06-a
  principal: owner
---

Expected state after one reviewed curation pass: superseded, in `history/`,
with its validity window closed on the date the register shows.

`retrieval.hot` is false here. A superseded record is never in the hot set,
whatever its flag said, and the expected file records that the apply cleared
it. The store check is the stronger statement: no default read path returns
this record's content.
