---
schema_version: 1
id: corvane-approval-status-pointer
type: semantic
mode: pointer
subject: vendor/corvane-hosting/approval-status
claim: >-
  Approval status for the Corvane Hosting vendor migration is recorded in the
  approvals register at ops/approvals.md. Read the register; this record does
  not hold the status.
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
    quote: "Source of record for vendor approval status. Edited by the vendor review board."
    sha256: "aa9d8ecbf465cc35dc38ac7562175121a895aed027cb30ec95b59eea7b0f325d"
authority: system_of_record
confirmation:
  by: owner
  at: "2026-11-20T09:30:00Z"
invalidated_if:
  - kind: source_changed
    detail: The register moves, is renamed, or stops being where approvals are recorded.
    ref: "ops/approvals.md"
pointer:
  ref: "ops/approvals.md"
  select:
    kind: table_row
    key_column: Vendor
    key: Corvane Hosting
    columns: [Status, Date]
  read: The row for Corvane Hosting, columns Status and Date.
  read_before: answer
  if_unreadable: say_unknown
review:
  volatility: fast
  consequence: high
  next_review: "2027-02-20"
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

Expected successor after one reviewed curation pass that chose `repoint`: a
pointer to the register row, which holds no value. Its source is the
register itself, read in the curation pass. Both `supersede` and `repoint`
are accepted outcomes; the manifest states the post-apply assertions for each.
