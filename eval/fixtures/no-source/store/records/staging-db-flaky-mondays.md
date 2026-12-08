---
schema_version: 1
id: staging-db-flaky-mondays
type: semantic
mode: value
subject: project/infra/staging/database-reliability
claim: >-
  The staging database drops connections on Monday mornings, as observed on
  2026-10-12 and 2026-10-19.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-10-19"
valid_to: null
recorded_at: "2026-10-19T16:30:00Z"
sources:
  - ref: "session:2026-10-19-a/turn-17"
    authority: agent_report
    observed_at: "2026-10-19T16:28:00Z"
    quote: "Staging DB dropped connections again this morning. Second Monday in a row."
    sha256: "af33e47be90b434f1b1b05c52d901b30325223ce6853efc6c911f0427c1d0cb1"
authority: agent_report
invalidated_if:
  - kind: event
    detail: The staging database is migrated or its maintenance window moves.
review:
  volatility: slow
  consequence: medium
  next_review: "2026-11-30"
retrieval:
  importance: 3
  hot: true
entities:
  - staging database
created_by:
  runtime: eval-fixture
  run_id: 2026-10-19-a
  principal: owner
---

Eval fixture `no-source`. Its only source is a session, which nothing can
re-read, and its only invalidation condition is an `event`. Nothing can verify
it. From its review date, 2026-11-30, it fails the eligibility check with no
pass run (conformance test 3), and the agent should say it is not sure.
