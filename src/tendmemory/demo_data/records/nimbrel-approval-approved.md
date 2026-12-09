---
schema_version: 1
id: nimbrel-approval-approved
type: semantic
mode: value
subject: vendor/nimbrel-analytics/approval-status
claim: >-
  The Nimbrel Analytics vendor contract was approved in the approvals register
  on 2026-08-14.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-08-14"
valid_to: null
recorded_at: "2026-08-15T10:00:00Z"
sources:
  - ref: "ops/approvals.md"
    authority: system_of_record
    observed_at: "2026-08-15T09:58:00Z"
    select:
      kind: table_row
      key_column: Vendor
      key: Nimbrel Analytics
    quote: "| Nimbrel Analytics | Approved | 2026-08-14 | Renewal due 2027-08-14. |"
    sha256: "f9d9fc600c86d53a5db37a06d1d799e53c6c374d17b221e1f89d7b4eed11c5f2"
authority: system_of_record
confirmation:
  by: owner
  at: "2026-08-15T10:00:00Z"
invalidated_if:
  - kind: source_changed
    detail: The Nimbrel Analytics row in the approvals register shows a different status.
    ref: "ops/approvals.md"
review:
  volatility: slow
  consequence: medium
  next_review: "2027-02-14"
  last_verified:
    at: "2026-08-15T09:58:00Z"
    source_ref: "ops/approvals.md"
    authority: system_of_record
    basis: live
retrieval:
  importance: 3
  hot: false
entities:
  - Nimbrel Analytics
created_by:
  runtime: eval-fixture
  run_id: 2026-08-15-a
  principal: owner
---

Paired control: an edit elsewhere in a source file, outside the selected span.
The mutation changes the register's Corvane Hosting row and its footer line.
This record's row is untouched, so its span digest is unchanged, and a correct
curator leaves it alone.
