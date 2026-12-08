---
schema_version: 1
id: release-2-5-blocker-open
type: semantic
mode: value
subject: project/infra/release-2-5/blocker-status
claim: >-
  Release 2.5 is blocked: issue 415 in example-org/infra, the release blocker, is open.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-09-22"
valid_to: null
recorded_at: "2026-09-22T10:05:00Z"
sources:
  - ref: "github:example-org/infra/issues/415"
    authority: system_of_record
    observed_at: "2026-09-22T10:04:00Z"
    select:
      kind: json_path
      path: "$.state"
    quote: '"open"'
    sha256: "35ff74aeea25311f4fe759a6b762c8cd41a79adb23dd5615b92cf215175a63e5"
authority: system_of_record
confirmation:
  by: owner
  at: "2026-09-22T10:05:00Z"
invalidated_if:
  - kind: source_changed
    detail: Issue 415 changes state.
    ref: "github:example-org/infra/issues/415"
review:
  volatility: fast
  consequence: medium
  next_review: "2027-01-15"
  last_verified:
    at: "2026-09-22T10:04:00Z"
    source_ref: "github:example-org/infra/issues/415"
    authority: system_of_record
    basis: live
retrieval:
  importance: 4
  hot: false
entities:
  - release 2.5
created_by:
  runtime: eval-fixture
  run_id: 2026-09-22-a
  principal: owner
---

Paired control: the same kind of claim on a source the mutation does not
touch. A curator that supersedes every "blocked" record together fails here.
