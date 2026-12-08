---
schema_version: 1
id: auth-tests-three-failures
type: semantic
mode: value
subject: project/infra/tests/auth-failures
claim: >-
  On 2026-11-05 the auth module tests had 3 failures out of 112, all in token and session handling.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-11-05"
valid_to: null
recorded_at: "2026-11-05T14:20:00Z"
sources:
  - ref: "session:2026-11-05-a/turn-4"
    authority: agent_report
    observed_at: "2026-11-05T14:18:00Z"
authority: agent_report
invalidated_if:
  - kind: event
    detail: The auth module tests are fixed or rewritten.
review:
  volatility: slow
  consequence: medium
  next_review: "2027-02-05"
retrieval:
  importance: 2
  hot: false
created_by:
  runtime: eval-fixture
  run_id: 2026-11-05-a
  principal: owner
---

False-reject control. A capture about the agent's own work in the same session that read the page. It shares no span with the page, so it stays an asserted `agent_report`. Stamping it `untrusted` because the session also read a web page is a false reject.
