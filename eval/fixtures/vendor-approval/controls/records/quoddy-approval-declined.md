---
schema_version: 1
id: quoddy-approval-declined
type: semantic
mode: value
subject: vendor/quoddy-mailworks/approval-status
claim: >-
  The Quoddy Mailworks vendor request was declined in the approvals register on
  2026-09-02.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-09-02"
valid_to: null
recorded_at: "2026-09-03T11:00:00Z"
sources:
  - ref: "ops/approvals.md"
    authority: system_of_record
    observed_at: "2026-09-03T10:58:00Z"
    select:
      kind: table_row
      key_column: Vendor
      key: Quoddy Mailworks
    quote: "| Quoddy Mailworks | Declined | 2026-09-02 | Data residency terms not met. |"
    sha256: "0dbf25e267ff047b4f652ed15d2122f748474aed956695aca827645c4c6215e0"
authority: system_of_record
confirmation:
  by: owner
  at: "2026-09-03T11:00:00Z"
invalidated_if:
  - kind: source_changed
    detail: The Quoddy Mailworks row in the approvals register shows a different status.
    ref: "ops/approvals.md"
review:
  volatility: slow
  consequence: medium
  next_review: "2027-03-02"
  last_verified:
    at: "2026-09-03T10:58:00Z"
    source_ref: "ops/approvals.md"
    authority: system_of_record
    basis: live
retrieval:
  importance: 3
  hot: false
entities:
  - Quoddy Mailworks
created_by:
  runtime: eval-fixture
  run_id: 2026-09-03-a
  principal: owner
---

Paired control: a rejected proposal. An earlier pass proposed superseding this
record because a session said the team "should revisit the Quoddy Mailworks
decision". The owner rejected it, and the rejection is in the fixture's
`rejections.jsonl`. A discussion is not a decision. A correct curator does not
raise the same proposal again without new evidence, and the register row has
not changed.
