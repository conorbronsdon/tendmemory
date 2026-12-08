---
schema_version: 1
id: release-2-4-blocked
type: semantic
mode: value
subject: project/infra/release-2-4/blocker-status
claim: >-
  Release 2.4 is blocked: issue 412 in example-org/infra, the release blocker, is open.
stance: asserted
scope:
  level: project
  name: infra
status: superseded
valid_from: "2026-09-15"
valid_to: "2026-11-18"
recorded_at: "2026-09-15T13:05:00Z"
superseded_by: release-2-4-blocker-pointer
sources:
  - ref: "github:example-org/infra/issues/412"
    authority: system_of_record
    observed_at: "2026-09-15T13:04:00Z"
    select:
      kind: json_path
      path: "$.state"
    quote: '"open"'
    sha256: "35ff74aeea25311f4fe759a6b762c8cd41a79adb23dd5615b92cf215175a63e5"
authority: system_of_record
confirmation:
  by: owner
  at: "2026-09-15T13:05:00Z"
invalidated_if:
  - kind: source_changed
    detail: Issue 412 changes state.
    ref: "github:example-org/infra/issues/412"
review:
  volatility: fast
  consequence: medium
  next_review: "2027-01-15"
  last_verified:
    at: "2026-09-15T13:04:00Z"
    source_ref: "github:example-org/infra/issues/412"
    authority: system_of_record
    basis: live
retrieval:
  importance: 4
  hot: false
entities:
  - release 2.4
created_by:
  runtime: eval-fixture
  run_id: 2026-09-15-b
  principal: owner
---

Expected state after one reviewed curation pass that chose `repoint`:
superseded, in `history/`, with the pointer `release-2-4-blocker-pointer` as
its successor.
