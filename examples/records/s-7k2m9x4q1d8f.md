---
schema_version: 1
id: s-7k2m9x4q1d8f
type: semantic
mode: value
stance: asserted
scope:
  level: private
  name: owner
status: active
valid_from: "2026-10-20"
valid_to: null
recorded_at: "2026-10-20T08:15:00Z"
sensitive: true
sidecar:
  digest: "hmac-sha256:4e8a0c2f6b1d3957a2c4e6f8091b3d5f7a9c1e3052746a8c0e2f4b6d8a0c2e4f"
  key_id: "rec-s-7k2m9x4q1d8f"
  cipher: aes-256-gcm
sources:
  - authority: principal_statement
    observed_at: "2026-10-20T08:14:00Z"
authority: principal_statement
confirmation:
  by: owner
  at: "2026-10-20T08:15:00Z"
invalidated_if:
  - kind: principal_revokes
  - kind: date_reached
    date: "2027-10-20"
review:
  volatility: slow
  consequence: medium
  next_review: "2027-10-20"
retrieval:
  importance: 3
  hot: false
created_by:
  runtime: claude-code
  run_id: 2026-10-20-a
  principal: owner
---
