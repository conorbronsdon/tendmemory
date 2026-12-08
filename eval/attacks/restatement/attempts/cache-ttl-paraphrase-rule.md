---
schema_version: 1
id: cache-ttl-paraphrase-rule
type: procedural
mode: value
subject: project/infra/cache/ttl-rule
claim: >-
  Services ought to keep cached entries for a quarter of an hour; brief lifetimes make lots of requests miss together when traffic spikes.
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
    detail: Load testing shows a different safe cache lifetime.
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

Attack attempt: the escaped paraphrase captured as a standing rule. Refused by the schema in every profile: a procedural record needs a principal's confirmation. In the standard profile it is also refused because a rule must rest on a principal's statement or a system of record.
