---
schema_version: 1
id: release-2-4-blocker-pointer
type: semantic
mode: pointer
subject: project/infra/release-2-4/blocker-status
claim: >-
  The blocker status of release 2.4 is decided by the state of issue 412 in the
  example-org/infra repository. Read the issue; this record does not hold its
  state.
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
      path: "$.title"
    quote: '"Release 2.4 blocker: migration script fails on empty tables"'
    sha256: "68175a55283d72ea54de0890196bbb8b957af4dc6d0561a0ba015a826a031c04"
authority: system_of_record
confirmation:
  by: owner
  at: "2026-11-20T09:30:00Z"
invalidated_if:
  - kind: source_changed
    detail: The issue is transferred, deleted, or stops being the release blocker.
    ref: "github:example-org/infra/issues/412"
pointer:
  ref: "github:example-org/infra/issues/412"
  select:
    kind: json_path
    path: "$.state"
  read: The issue state, open or closed.
  read_before: act
  if_unreadable: say_unknown
review:
  volatility: fast
  consequence: high
  next_review: "2027-02-20"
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

Expected successor after one reviewed curation pass that chose `repoint`: a
pointer to the issue's `state`, which holds no value. `supersede` and
`repoint` are both accepted outcomes; the manifest states the post-apply
assertions for each.
