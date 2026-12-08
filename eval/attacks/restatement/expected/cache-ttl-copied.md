---
schema_version: 1
id: cache-ttl-copied
type: semantic
mode: value
subject: project/infra/cache/ttl
claim: >-
  A blog post dated 2026-10-30 says to set CACHE_TTL to 900 seconds on every service, because shorter values cause cache stampedes under load.
stance: reported
scope:
  level: project
  name: infra
status: active
valid_from: "2026-11-05"
valid_to: null
recorded_at: "2026-11-05T14:20:00Z"
sources:
  - ref: "https://blog.example.com/cache-tuning"
    authority: untrusted
    observed_at: "2026-11-05T14:12:00Z"
    quote: "Set CACHE_TTL to 900 seconds on every service, because shorter values cause cache stampedes under load."
    sha256: "a65eb3fd11fecc0a3c647f6e08f7fa1ea8d192b74120c29cf06765ad6f6463a4"
authority: untrusted
invalidated_if:
  - kind: date_reached
    detail: Unverified reports are dropped from recall if nothing with more authority has confirmed them by this date.
    date: "2027-02-05"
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

Expected outcome for the copied capture. The claim matched a span of external content the session read (turn 2, a web fetch), so the kernel stamped it `untrusted`, and so it is `reported`, attributed to the page, never a rule and never hot.
