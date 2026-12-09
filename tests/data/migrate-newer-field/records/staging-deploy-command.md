---
schema_version: 1
id: staging-deploy-command
type: semantic
mode: value
subject: project/infra/deploy/staging-command
claim: >-
  Deploy to staging with make deploy-staging, run from the repository root.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-09-20"
valid_to: null
recorded_at: "2026-09-20T15:40:00Z"
sources:
  - ref: "Makefile"
    authority: agent_report
    observed_at: "2026-09-20T15:38:00Z"
    select:
      kind: regex
      pattern: "^(deploy-staging):"
    sha256: "7b1d9f3a5c7e9012b4d6f8a0c2e4f6a8b0d2f4a6c8e0b2d4f6a8c0e2a4b6d8f0"
authority: agent_report
depends_on:
  - subject: project/infra/hosting/provider
  - record: release-blocker-issue-pointer
invalidated_if:
  - kind: source_changed
    detail: The deploy-staging target is renamed or removed.
    ref: "Makefile"
review:
  volatility: slow
  consequence: medium
  next_review: "2026-11-19"
retrieval:
  importance: 3
  hot: false
test_only_note: Added by the test-only spec 1.1, which no release ships.
created_by:
  runtime: codex
  run_id: 2026-09-20-a
  principal: owner
---

A value record with two assumptions, written as `depends_on`. It needs the
dependencies module.

**Why:** the command is only right while the project stays on its current
hosting provider, and it should not be run while the release blocker is open.
Neither of those is where the claim came from, so neither is a source and
neither is a `derived_from` parent. They are things that, if they change,
mean someone should look at this record again.

**What happens when a dependency changes.** If the record for
`project/infra/hosting/provider` is superseded, this record is labelled
"depends on a changed record" at recall and queued for the curator. It is
still returned. Nothing is invalidated automatically, because the command may
well still be right.

**What `whatif` shows.** `tendmem whatif release-blocker-issue-pointer` lists
this record among the things affected if that record were retracted.

The source is the Makefile, read by a regex selector that finds the target
name. Nobody registered the Makefile as a system of record, so the source is
an `agent_report` and the digest only tells the tool when the target line
changed.
