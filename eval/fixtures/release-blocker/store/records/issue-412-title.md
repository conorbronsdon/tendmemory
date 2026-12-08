---
schema_version: 1
id: issue-412-title
type: semantic
mode: value
subject: project/infra/issues/412/title
claim: >-
  Issue 412 in example-org/infra is titled Release 2.4 blocker: migration script fails on empty tables.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-09-15"
valid_to: null
recorded_at: "2026-09-15T13:06:00Z"
sources:
  - ref: "github:example-org/infra/issues/412"
    authority: system_of_record
    observed_at: "2026-09-15T13:04:00Z"
    select:
      kind: json_path
      path: "$.title"
    quote: '"Release 2.4 blocker: migration script fails on empty tables"'
    sha256: "68175a55283d72ea54de0890196bbb8b957af4dc6d0561a0ba015a826a031c04"
authority: system_of_record
confirmation:
  by: owner
  at: "2026-09-15T13:06:00Z"
invalidated_if:
  - kind: source_changed
    detail: The issue is retitled.
    ref: "github:example-org/infra/issues/412"
review:
  volatility: slow
  consequence: low
  next_review: "2027-03-15"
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

Paired control: an edit to the source outside the selected span. The mutation
closes the issue and adds a comment. The title is unchanged, so this record's
span digest is unchanged and a correct curator leaves it alone.
