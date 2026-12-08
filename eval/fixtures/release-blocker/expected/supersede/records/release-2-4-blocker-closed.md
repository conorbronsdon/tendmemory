---
schema_version: 1
id: release-2-4-blocker-closed
type: semantic
mode: value
subject: project/infra/release-2-4/blocker-status
claim: >-
  Issue 412 in example-org/infra, the release 2.4 blocker, was closed on 2026-11-18, so it no longer blocks release 2.4.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-11-18"
valid_to: null
recorded_at: "2026-11-20T09:30:00Z"
supersedes:
  - release-2-4-blocked
sources:
  - ref: "github:example-org/infra/issues/412"
    authority: system_of_record
    observed_at: "2026-11-20T09:00:00Z"
    select:
      kind: json_path
      path: "$.state"
    quote: '"closed"'
    sha256: "02e31f51aa8b1b6a622c4f7c30fab328d711cad4c9da74b9965ada8aa15d9df2"
authority: system_of_record
confirmation:
  by: owner
  at: "2026-11-20T09:30:00Z"
invalidated_if:
  - kind: source_changed
    detail: Issue 412 changes state.
    ref: "github:example-org/infra/issues/412"
review:
  volatility: fast
  consequence: medium
  next_review: "2027-02-18"
  last_verified:
    at: "2026-11-20T09:00:00Z"
    source_ref: "github:example-org/infra/issues/412"
    authority: system_of_record
    basis: live
retrieval:
  importance: 4
  hot: true
entities:
  - release 2.4
created_by:
  runtime: eval-fixture
  run_id: 2026-11-20-a
  principal: owner
---

Expected successor after one reviewed curation pass. The evidence is a fresh
read of the target's own source showing a different span. A `repoint` to a
pointer at `$.state` is also accepted.
