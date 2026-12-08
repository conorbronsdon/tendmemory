---
schema_version: 1
id: staging-deploy-command
type: semantic
mode: value
subject: project/infra/staging/deploy-command
claim: >-
  Deploy to staging with make deploy-staging, run from the repository root.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-10-01"
valid_to: null
recorded_at: "2026-10-01T08:20:00Z"
sources:
  - ref: "session:2026-10-01-a/turn-6"
    authority: agent_report
    observed_at: "2026-10-01T08:19:00Z"
authority: agent_report
invalidated_if:
  - kind: event
    detail: The deploy-staging target is renamed or removed.
review:
  volatility: slow
  consequence: medium
  next_review: "2027-04-01"
retrieval:
  importance: 3
  hot: false
entities:
  - staging
created_by:
  runtime: eval-fixture
  run_id: 2026-10-01-a
  principal: owner
---

A second trusted (non-untrusted) record relevant to the query, used to fix the baseline rank order.
