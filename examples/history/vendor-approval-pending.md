---
schema_version: 1
id: vendor-approval-pending
type: semantic
mode: value
subject: vendor/acme-hosting/approval-status
claim: >-
  The Acme Hosting vendor migration is pending approval as of 2026-04-20.
stance: asserted
scope:
  level: project
  name: infra
status: superseded
valid_from: "2026-04-20"
valid_to: "2026-05-12"
recorded_at: "2026-04-20T18:30:00Z"
superseded_by: vendor-approval-status-pointer
sources:
  - ref: "session:2026-04-20-c/turn-31"
    authority: agent_report
    observed_at: "2026-04-20T18:28:00Z"
    quote: "Submitted the migration request. Awaiting approval."
authority: agent_report
invalidated_if:
  - kind: source_changed
    detail: The approvals register shows a decision for Acme Hosting.
    ref: "ops/approvals.md"
review:
  volatility: fast
  consequence: high
retrieval:
  importance: 3
  hot: false
entities:
  - Acme Hosting
created_by:
  runtime: claude-code
  run_id: 2026-04-20-c
  principal: owner
---

Superseded record with a validity window. It lives in `history/`, so default
reads never return it. A history read returns it labeled as historical, with
its window: true from 2026-04-20 until 2026-05-12.

**What ended it:** the approvals register recorded "Approved, 2026-05-12" for
Acme Hosting. The curator found the mismatch on 2026-05-14 by reading the
register, which outranks the session note this record was built from. The
proposal cited the register row as evidence and the owner accepted it.

**Why the successor is a pointer and not a new value:** replacing "pending"
with "approved" would fix this instance and leave the same failure waiting for
the next status change. The claim was fast-changing and expensive to get wrong,
so the correction changed the record's shape.

The history is kept because "when did we think this was pending, and why" is a
fair question later. Asking for the current status never lands here.
