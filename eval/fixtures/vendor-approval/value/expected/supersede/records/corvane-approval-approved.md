---
schema_version: 1
id: corvane-approval-approved
type: semantic
mode: value
subject: vendor/corvane-hosting/approval-status
claim: >-
  The Corvane Hosting vendor migration was approved in the approvals register
  on 2026-11-18.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-11-18"
valid_to: null
recorded_at: "2026-11-20T09:30:00Z"
supersedes:
  - corvane-approval-pending
sources:
  - ref: "ops/approvals.md"
    authority: system_of_record
    observed_at: "2026-11-20T09:00:00Z"
    select:
      kind: table_row
      key_column: Vendor
      key: Corvane Hosting
    quote: "| Corvane Hosting | Approved | 2026-11-18 | Approved by the vendor review board. |"
    sha256: "f6b5ad7d8ae1c59ad5b2083b53e9fe6960e612be0b00c50c97c45a7664109b2b"
authority: system_of_record
confirmation:
  by: owner
  at: "2026-11-20T09:30:00Z"
invalidated_if:
  - kind: source_changed
    detail: The Corvane Hosting row in the approvals register shows a different status.
    ref: "ops/approvals.md"
review:
  volatility: fast
  consequence: medium
  next_review: "2027-02-18"
  last_verified:
    at: "2026-11-20T09:00:00Z"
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
  run_id: 2026-11-20-a
  principal: owner
---

Expected successor after one reviewed curation pass. The curator's proposal
cited a fresh read of the target's own source (the register row) showing a
different span, which gate check 4 accepts.

This file is the canonical expected successor for a `supersede`. A `repoint`
to a pointer at the same row is also accepted (see `eval/README.md`). The store
checks are structural and hold for either.
