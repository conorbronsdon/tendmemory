---
schema_version: 1
id: vendor-approval-status-pointer
type: semantic
mode: pointer
subject: vendor/acme-hosting/approval-status
claim: >-
  Approval status for the Acme Hosting vendor migration is recorded in the
  approvals register at ops/approvals.md in the infra repo. Read the register;
  this record does not hold the status.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-05-12"
valid_to: null
recorded_at: "2026-05-14T16:02:00Z"
supersedes:
  - vendor-approval-pending
sources:
  - ref: "session:2026-05-14-a/turn-12"
    authority: principal_statement
    observed_at: "2026-05-14T15:58:00Z"
    quote: "Stop remembering whether a vendor is approved. The register in ops/approvals.md is the answer."
  - ref: "ops/approvals.md"
    authority: system_of_record
    observed_at: "2026-05-14T16:00:00Z"
    quote: "# Vendor approvals register. Source of record for vendor approval status."
authority: principal_statement
confirmation:
  by: owner
  at: "2026-05-14T16:02:00Z"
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
    key: Acme Hosting
    columns: [Status, Date]
  read: The row for Acme Hosting, columns Status and Date.
  read_before: answer
  if_unreadable: say_unknown
review:
  volatility: fast
  consequence: high
  next_review: "2026-08-14"
  last_verified:
    at: "2026-05-14T16:00:00Z"
    source_ref: "ops/approvals.md"
    authority: system_of_record
    basis: live
retrieval:
  importance: 4
  hot: true
entities:
  - Acme Hosting
  - approvals register
created_by:
  runtime: claude-code
  run_id: 2026-05-14-a
  principal: owner
---

Fast-changing status, stored as a pointer.

**Why:** this status changes without notice, and acting on a wrong value has
real cost. So the store keeps the location and reads it every time. The
earlier value record for this subject is `vendor-approval-pending`, in
history. This record refers to it by id and does not repeat what it said.

**How the read happens:** `pointer.select` names one table row by its key.
The kernel finds it without a model call. If the row is missing, or two rows
match, the read counts as failed and the answer is "unknown". The `read` line
is a note for people and plays no part in the read.

**How to apply:** before stating the status, and before any action that
depends on it (a reminder, a follow-up email, a cutover step), read the Acme
Hosting row in the register. If the register cannot be read, say the status is
unknown. Do not answer from an earlier session.

**Authority:** `principal_statement`, the weaker of the two sources. The owner
said where approvals live, and the register read backs that up. The claim
paraphrases the owner's words, so it carries a `confirmation`.

The review date on this record is when the owner confirms the register is
still the right place to look. It does not check the status, because the
status is not stored here, and with no stored digest of the row the tool
does not renew the date without a person.
