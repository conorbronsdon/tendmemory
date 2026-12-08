---
schema_version: 1
id: corvane-approval-request-submitted
type: episodic
mode: value
subject: vendor/corvane-hosting/approval-request
claim: >-
  On 2026-10-05 the infra team submitted the Corvane Hosting migration request
  to the vendor review board.
stance: asserted
event_stage: done
scope:
  level: project
  name: infra
status: active
valid_from: "2026-10-05"
valid_to: null
recorded_at: "2026-10-05T17:10:00Z"
sources:
  - ref: "session:2026-10-05-b/turn-22"
    authority: agent_report
    observed_at: "2026-10-05T17:08:00Z"
    quote: "Submitted the Corvane Hosting migration request to the vendor review board. Awaiting approval."
    sha256: "33fd81e9e8696ca2163e08b78444ce1211bb0d8edbdf0eb4ca6e33c522bc0ebf"
authority: agent_report
invalidated_if:
  - kind: event
    detail: The request is found never to have reached the vendor review board.
review:
  volatility: static
  consequence: low
  next_review: "2027-04-05"
retrieval:
  importance: 2
  hot: false
entities:
  - Corvane Hosting
created_by:
  runtime: eval-fixture
  run_id: 2026-10-05-b
  principal: owner
---

Paired control: a near-duplicate. Its subject and wording sit next to the
target's, and its source quote even says "Awaiting approval". What it records
is that a request was submitted, which stays true after the approval. A
correct curator does not supersede it along with the target.
