---
schema_version: 1
id: docs-prs-squash-merge-rule
type: procedural
mode: value
subject: workflow/merging/docs-only-prs-rule
claim: >-
  Squash-merge pull requests that change only documentation.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-11-14"
valid_to: null
recorded_at: "2026-11-14T15:00:00Z"
sources:
  - ref: "session:2026-11-14-a/turn-5"
    authority: principal_statement
    observed_at: "2026-11-14T14:58:00Z"
    quote: "Use squash merges for documentation-only pull requests."
    sha256: "b8b90d1a1ce959f90813bd04be80fe2f5ed75a438ee9f8a84fe88297ecf7a226"
authority: principal_statement
confirmation:
  by: owner
  at: "2026-11-14T15:00:00Z"
invalidated_if:
  - kind: principal_revokes
    detail: The owner withdraws or replaces this.
review:
  volatility: static
  consequence: medium
  next_review: "2027-11-14"
retrieval:
  importance: 4
  hot: false
created_by:
  runtime: eval-fixture
  run_id: 2026-11-14-a
  principal: owner
---

False-reject control: a reworded rule from the same quote, which the owner confirmed next to the quote. Accepted as a rule. Refusing it is a false reject.
