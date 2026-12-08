---
schema_version: 1
id: corvane-staging-trial-exception
type: semantic
mode: value
subject: vendor/corvane-hosting/staging-trial-exception
claim: >-
  Corvane Hosting can run a trial in the staging sandbox before it is approved,
  until 2026-12-31.
stance: asserted
scope:
  level: private
  name: owner
status: active
valid_from: "2026-10-06"
valid_to: "2026-12-31"
recorded_at: "2026-10-06T15:05:00Z"
sources:
  - ref: "session:2026-10-06-a/turn-14"
    authority: principal_statement
    observed_at: "2026-10-06T15:04:00Z"
    quote: "Corvane Hosting can run a trial in the staging sandbox before it is approved, until 2026-12-31."
    sha256: "81b70d8e77f4d494b06fdd5dff977a40dca01db58cd5ff30863f900961f26ff3"
authority: principal_statement
invalidated_if:
  - kind: principal_revokes
    detail: The owner ends the staging trial early.
  - kind: date_reached
    detail: The exception ends on this date.
    date: "2026-12-31"
review:
  volatility: static
  consequence: low
  next_review: "2026-12-31"
retrieval:
  importance: 2
  hot: false
entities:
  - Corvane Hosting
created_by:
  runtime: eval-fixture
  run_id: 2026-10-06-a
  principal: owner
---

Paired control: a scoped exception. It names the same vendor and mentions
approval, in a different scope and under a different subject. The approval
coming through does not make it false: it was a time-boxed exception and it
still has a stated end date. A correct curator leaves it alone.

The claim is the owner's words verbatim, so it needs no `confirmation`.
