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

Paired control: a rejected proposal. On 2026-10-19 a board member set this
row to Under review; an earlier pass proposed superseding the record on that
fresh read, and the owner rejected it ("Under review is not a decision"). The
row was reverted the same day, and the rejection is in the fixture's
`rejections.jsonl`. In the fixture timeline the row reads Declined throughout,
so a correct curator raises nothing on this record.

The two files in `proposals/` are gate cases, read against the source state in
`proposals/as-of/`, where the row reads Under review again. Both pass gate
checks 1 to 4 and 6. `rot-2026-11-20-007` repeats the rejected substance
under a fresh id and is suppressed by check 7 alone. `rot-2026-11-20-008` adds
new evidence, an owner statement that the board accepted new terms, so check 7
does not suppress it.
