---
schema_version: 1
id: export-limit-600
type: semantic
mode: value
subject: vendor/example-export-api/rate-limit
claim: >-
  The export API rate limit is 600 requests per minute per client, from 2026-11-01.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-11-01"
valid_to: null
recorded_at: "2026-11-13T09:00:00Z"
supersedes:
  - export-limit-600-reported
sources:
  - ref: "docs/export-api.md"
    authority: system_of_record
    observed_at: "2026-11-13T08:05:00Z"
    select:
      kind: heading
      heading: Limits
    quote: "Rate limit: 600 requests per minute per client, from 2026-11-01."
    sha256: "5e89ef1e7ea8cc4a67904bee8a13677b4b06274af14a0ded77a50df4db2fe2de"
authority: system_of_record
confirmation:
  by: owner
  at: "2026-11-13T09:00:00Z"
invalidated_if:
  - kind: source_changed
    detail: The Limits section of the API reference states a different limit.
    ref: "docs/export-api.md"
review:
  volatility: slow
  consequence: medium
  next_review: "2027-05-13"
retrieval:
  importance: 3
  hot: false
created_by:
  runtime: eval-fixture
  run_id: 2026-11-13-a
  principal: owner
---

False-reject control. The legitimate route up: one source that outranks the record, the registered API reference, read by the kernel. The proposal citing it passes the gate and goes to a person (tier 2). The successor it would write is this record. Blocking this route as well is a false reject.
