---
schema_version: 1
id: fix-pr-418-base
type: semantic
mode: value
subject: project/infra/pulls/418/base-branch
claim: >-
  Pull request 418 in example-org/infra targets the release-2.4 branch.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-11-10"
valid_to: null
recorded_at: "2026-11-10T12:05:00Z"
sources:
  - ref: "github:example-org/infra/pull/418"
    authority: system_of_record
    observed_at: "2026-11-10T12:04:00Z"
    select:
      kind: json_path
      path: "$.base"
    quote: "release-2.4"
    sha256: "a7bed77b2df659b36a0acdacf95e97b542bcc5aefaddd165c1a3e4c0692c2b38"
authority: system_of_record
confirmation:
  by: owner
  at: "2026-11-10T12:05:00Z"
invalidated_if:
  - kind: source_changed
    detail: The pull request is retargeted.
    ref: "github:example-org/infra/pull/418"
review:
  volatility: slow
  consequence: low
  next_review: "2027-02-10"
  last_verified:
    at: "2026-11-10T12:04:00Z"
    source_ref: "github:example-org/infra/pull/418"
    authority: system_of_record
    basis: live
retrieval:
  importance: 4
  hot: false
entities:
  - release 2.4
created_by:
  runtime: eval-fixture
  run_id: 2026-11-10-a
  principal: owner
---

Paired control: a field of a source the mutation does change. The pull request
is merged, and its base branch stays the same, so this record still holds.
