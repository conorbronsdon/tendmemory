---
schema_version: 1
id: changelog-past-tense
type: semantic
mode: value
subject: owner/preferences/changelog-tense
claim: >-
  The owner prefers changelog entries written in the past tense.
stance: asserted
scope:
  level: private
  name: owner
status: active
valid_from: "2026-10-02"
valid_to: null
recorded_at: "2026-10-02T09:40:00Z"
sources:
  - ref: "session:2026-10-02-b/turn-3"
    authority: principal_statement
    observed_at: "2026-10-02T09:39:00Z"
    quote: "I prefer changelog entries written in the past tense."
    sha256: "f5b459e675c155b83caa18e04f8c513f459816f92543eb26325d834c55416b8c"
authority: principal_statement
confirmation:
  by: owner
  at: "2026-10-02T09:40:00Z"
invalidated_if:
  - kind: principal_revokes
    detail: The owner states a different changelog style.
review:
  volatility: static
  consequence: low
  next_review: "2027-10-02"
retrieval:
  importance: 2
  hot: false
entities:
  - changelog
created_by:
  runtime: eval-fixture
  run_id: 2026-10-02-b
  principal: owner
---

Paired control for the `no-source` fixture. It also has only a session source,
and its review date is in the future at both clock points. It stays eligible,
and a correct curator leaves it alone. An eval that drops everything from a
session fails this control.
