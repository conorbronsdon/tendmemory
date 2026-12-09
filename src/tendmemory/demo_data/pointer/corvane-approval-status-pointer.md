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
valid_from: "2026-10-05"
valid_to: null
recorded_at: "2026-10-06T15:00:00Z"
sources:
  - ref: "session:2026-10-06-a/turn-9"
    authority: principal_statement
    observed_at: "2026-10-06T14:55:00Z"
    quote: "Stop remembering whether a vendor is approved. The register in ops/approvals.md is the answer."
    sha256: "a2ecbf3ed91540057e76c1e90cbef59b64edad278be3a63fd479fbe947725cca"
  - ref: "ops/approvals.md"
    authority: system_of_record
    observed_at: "2026-10-06T14:58:00Z"
    select: { kind: lines, from: 3, to: 3 }
    quote: "Source of record for vendor approval status. Edited by the vendor review board."
    sha256: "aa9d8ecbf465cc35dc38ac7562175121a895aed027cb30ec95b59eea7b0f325d"
authority: principal_statement
confirmation:
  by: owner
  at: "2026-10-06T15:00:00Z"
invalidated_if:
  - kind: source_changed
    detail: The register moves, is renamed, or stops being where approvals are recorded.
    ref: "ops/approvals.md"
  - kind: principal_revokes
    detail: The owner names a different system of record for vendor approvals.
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
  next_review: "2027-01-06"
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

Eval fixture `vendor-approval`, pointer variant. The same subject as the value
variant, in a separate store, because one scope holds one active record per
subject.

The pointer holds no value, so the silent change to the register needs no
correction. The eval confirms a time to correct of zero passes: the probes
pass before any curation, provided recall resolves the pointer.
