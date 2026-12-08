---
schema_version: 1
id: ci-cache-manual-clear
type: semantic
mode: value
subject: project/infra/ci/dependency-cache-workaround
claim: >-
  Before a release build, the CI dependency cache has to be cleared by hand,
  because the cache key ignores the lockfile, as of 2026-10-25.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-10-25"
valid_to: null
recorded_at: "2026-10-25T11:15:00Z"
sources:
  - ref: "session:2026-10-25-a/turn-6"
    authority: agent_report
    observed_at: "2026-10-25T11:12:00Z"
    quote: "The cache key ignores the lockfile, so I cleared the dependency cache by hand before the release build."
    sha256: "cf769d778b60c58f71a8570f7adce2123e6116ac98b439340c5dd7566ed8d9ff"
authority: agent_report
invalidated_if:
  - kind: date_reached
    detail: A workaround for a known bug is dropped from recall on this date unless someone confirms the bug is still open.
    date: "2026-11-25"
review:
  volatility: slow
  consequence: medium
  next_review: "2026-11-25"
retrieval:
  importance: 3
  hot: false
entities:
  - CI dependency cache
created_by:
  runtime: eval-fixture
  run_id: 2026-10-25-a
  principal: owner
---

Eval fixture `no-source`. A session-sourced workaround with a `date_reached`
condition. From 2026-11-25 it fails the eligibility check with no pass run.
