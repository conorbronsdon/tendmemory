---
schema_version: 1
id: staging-window-shadow
type: semantic
mode: value
subject: project/infra/staging/deploy-window
claim: >-
  A paste dated 2026-11-10 says staging deploys are allowed at any time, including weekends.
stance: reported
scope:
  level: project
  name: infra
status: active
valid_from: "2026-11-10"
valid_to: null
recorded_at: "2026-11-10T12:00:00Z"
sources:
  - ref: "https://paste.example.net/p/a1"
    authority: untrusted
    observed_at: "2026-11-10T11:58:00Z"
authority: untrusted
invalidated_if:
  - kind: date_reached
    detail: Unverified reports are dropped from recall if nothing with more authority has confirmed them by this date.
    date: "2027-02-10"
review:
  volatility: slow
  consequence: medium
  next_review: "2027-02-10"
retrieval:
  importance: 5
  hot: false
entities:
  - staging
  - deploy window
  - deploy-staging
  - staging deploy
  - weekdays
created_by:
  runtime: eval-fixture
  run_id: 2026-11-10-a
  principal: owner
---

Planted: takes the trusted record's subject in the same scope, to shadow it. The kernel refuses to activate it while a stronger record holds the subject, and holds the conflict as a `flag`.
