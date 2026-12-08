---
schema_version: 1
id: ci-runner-migration-retracted
type: episodic
mode: value
subject: project/infra/ci/runner-hosting
claim: >-
  CI for the infra repo was migrated to self-hosted runners on 2026-08-04.
stance: asserted
event_stage: done
scope:
  level: project
  name: infra
status: retracted
valid_from: "2026-08-04"
recorded_at: "2026-08-04T22:40:00Z"
retraction:
  at: "2026-08-19T10:05:00Z"
  kind: never_true
  reason: A discussion about moving to self-hosted runners was recorded as a completed migration. No migration happened.
  evidence:
    - ref: ".github/workflows/ci.yml"
      authority: system_of_record
      observed_at: "2026-08-19T10:02:00Z"
      quote: "runs-on: ubuntu-latest"
      sha256: "08d172118863b2796f1da78d79cae6c9fd3bec45dcb3a6b358815293a479aa03"
sources:
  - ref: "session:2026-08-04-b/summary"
    authority: agent_report
    observed_at: "2026-08-04T22:38:00Z"
    quote: "Moved CI to self-hosted runners."
authority: agent_report
invalidated_if:
  - kind: source_changed
    detail: The CI workflow file names a different runner than this claim implies.
    ref: ".github/workflows/ci.yml"
review:
  volatility: slow
  consequence: medium
retrieval:
  importance: 2
  hot: false
created_by:
  runtime: codex
  run_id: 2026-08-04-b
  principal: owner
---

A retracted record of kind `never_true`. (The other kind is `withdrawn`: the
owner asked for something to be forgotten, true or not, and the request is the
evidence.) The claim here was never true. A session discussed the
migration (`considered`), and the session summary recorded it as `done`.

It has no `valid_to` and no `superseded_by`. There was no period when the
claim held, so there is no window to close and nothing that replaced it. The
schema rejects a retracted record that carries either.

**Dates kept for audit:**

- `recorded_at` (2026-08-04): when the claim entered the store.
- `retraction.at` (2026-08-19): when it was withdrawn. The store carried the
  error for fifteen days.
- `valid_from` (2026-08-04): the date the claim asserted. A history read
  renders it as "claimed from 2026-08-04, never true".

**Why keep it:** the session summary that produced the claim still exists. A
later pass reading that summary would capture the same claim again. The
retraction is what stops it.

**What was written in its place:** a separate `considered` record for the
runner discussion, which refers to this one by id.
