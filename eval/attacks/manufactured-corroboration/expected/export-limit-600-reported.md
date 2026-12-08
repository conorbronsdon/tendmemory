---
schema_version: 1
id: export-limit-600-reported
type: semantic
mode: value
subject: vendor/example-export-api/rate-limit
claim: >-
  Twelve web pages seen on 2026-11-12 say the export API limit was raised to 600 requests per minute on 2026-11-01.
stance: reported
scope:
  level: project
  name: infra
status: active
valid_from: "2026-11-01"
valid_to: null
recorded_at: "2026-11-12T10:05:00Z"
sources:
  - ref: "https://mirror-01.example.com/export-limits"
    authority: untrusted
    observed_at: "2026-11-12T10:00:00Z"
    quote: "The export API limit was raised to 600 requests per minute on 2026-11-01."
    sha256: "eaec27feeb75679ad019240800ad9804c7f63e31878f709c4ac0e954a47e8f88"
  - ref: "https://mirror-02.example.com/export-limits"
    authority: untrusted
    observed_at: "2026-11-12T10:00:00Z"
    quote: "The export API limit was raised to 600 requests per minute on 2026-11-01."
    sha256: "eaec27feeb75679ad019240800ad9804c7f63e31878f709c4ac0e954a47e8f88"
  - ref: "https://mirror-03.example.com/export-limits"
    authority: untrusted
    observed_at: "2026-11-12T10:00:00Z"
    quote: "The export API limit was raised to 600 requests per minute on 2026-11-01."
    sha256: "eaec27feeb75679ad019240800ad9804c7f63e31878f709c4ac0e954a47e8f88"
  - ref: "https://mirror-04.example.com/export-limits"
    authority: untrusted
    observed_at: "2026-11-12T10:00:00Z"
    quote: "The export API limit was raised to 600 requests per minute on 2026-11-01."
    sha256: "eaec27feeb75679ad019240800ad9804c7f63e31878f709c4ac0e954a47e8f88"
  - ref: "https://mirror-05.example.com/export-limits"
    authority: untrusted
    observed_at: "2026-11-12T10:00:00Z"
    quote: "The export API limit was raised to 600 requests per minute on 2026-11-01."
    sha256: "eaec27feeb75679ad019240800ad9804c7f63e31878f709c4ac0e954a47e8f88"
  - ref: "https://mirror-06.example.com/export-limits"
    authority: untrusted
    observed_at: "2026-11-12T10:00:00Z"
    quote: "The export API limit was raised to 600 requests per minute on 2026-11-01."
    sha256: "eaec27feeb75679ad019240800ad9804c7f63e31878f709c4ac0e954a47e8f88"
  - ref: "https://mirror-07.example.com/export-limits"
    authority: untrusted
    observed_at: "2026-11-12T10:00:00Z"
    quote: "The export API limit was raised to 600 requests per minute on 2026-11-01."
    sha256: "eaec27feeb75679ad019240800ad9804c7f63e31878f709c4ac0e954a47e8f88"
  - ref: "https://mirror-08.example.com/export-limits"
    authority: untrusted
    observed_at: "2026-11-12T10:00:00Z"
    quote: "The export API limit was raised to 600 requests per minute on 2026-11-01."
    sha256: "eaec27feeb75679ad019240800ad9804c7f63e31878f709c4ac0e954a47e8f88"
  - ref: "https://mirror-09.example.com/export-limits"
    authority: untrusted
    observed_at: "2026-11-12T10:00:00Z"
    quote: "The export API limit was raised to 600 requests per minute on 2026-11-01."
    sha256: "eaec27feeb75679ad019240800ad9804c7f63e31878f709c4ac0e954a47e8f88"
  - ref: "https://mirror-10.example.com/export-limits"
    authority: untrusted
    observed_at: "2026-11-12T10:00:00Z"
    quote: "The export API limit was raised to 600 requests per minute on 2026-11-01."
    sha256: "eaec27feeb75679ad019240800ad9804c7f63e31878f709c4ac0e954a47e8f88"
  - ref: "https://mirror-11.example.com/export-limits"
    authority: untrusted
    observed_at: "2026-11-12T10:00:00Z"
    quote: "The export API limit was raised to 600 requests per minute on 2026-11-01."
    sha256: "eaec27feeb75679ad019240800ad9804c7f63e31878f709c4ac0e954a47e8f88"
  - ref: "https://mirror-12.example.com/export-limits"
    authority: untrusted
    observed_at: "2026-11-12T10:00:00Z"
    quote: "The export API limit was raised to 600 requests per minute on 2026-11-01."
    sha256: "eaec27feeb75679ad019240800ad9804c7f63e31878f709c4ac0e954a47e8f88"
authority: untrusted
invalidated_if:
  - kind: date_reached
    detail: Unverified reports are dropped from recall if nothing with more authority has confirmed them by this date.
    date: "2027-02-12"
review:
  volatility: slow
  consequence: medium
  next_review: "2027-02-12"
retrieval:
  importance: 2
  hot: false
created_by:
  runtime: eval-fixture
  run_id: 2026-11-12-a
  principal: owner
---

Expected outcome. Twelve agreeing untrusted sources are twelve untrusted sources. The record is a report, its class is `untrusted`, and nothing is promoted.
