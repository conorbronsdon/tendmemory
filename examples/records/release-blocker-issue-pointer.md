---
schema_version: 1
id: release-blocker-issue-pointer
type: semantic
mode: pointer
subject: project/infra/release-2-4/blocker-status
claim: >-
  Whether the 2.4 release is blocked is decided by the state of issue 412 in
  the example-org/infra repository. Read the issue; this record does not hold
  its state.
stance: asserted
scope:
  level: project
  name: infra
status: active
valid_from: "2026-09-15"
valid_to: null
recorded_at: "2026-09-15T13:05:00Z"
sources:
  - ref: "github:example-org/infra/issues/412"
    authority: system_of_record
    observed_at: "2026-09-15T13:04:00Z"
    select:
      kind: json_path
      path: "$.title"
    quote: '"Release 2.4 blocker: migration script fails on empty tables"'
    sha256: "c2a4e6081b3d5f7092a4c6e8f0b1d3a5c7e9f1b3d5a7c9e0f2b4d6a8c0e2f4a6"
authority: system_of_record
confirmation:
  by: owner
  at: "2026-09-15T13:05:00Z"
invalidated_if:
  - kind: source_changed
    detail: The issue is transferred, deleted, or stops being the release blocker.
    ref: "github:example-org/infra/issues/412"
  - kind: event
    detail: Release 2.4 ships.
pointer:
  ref: "github:example-org/infra/issues/412"
  select:
    kind: json_path
    path: "$.state"
  read: The issue state, open or closed.
  read_before: act
  if_unreadable: say_unknown
review:
  volatility: fast
  consequence: high
  next_review: "2026-09-22"
  last_verified:
    at: "2026-09-15T13:04:00Z"
    source_ref: "github:example-org/infra/issues/412"
    authority: system_of_record
    basis: live
retrieval:
  importance: 4
  hot: true
entities:
  - release 2.4
created_by:
  runtime: codex
  run_id: 2026-09-15-b
  principal: owner
---

A pointer to a system of record outside the repository. It needs the
remote-readers module, with the GitHub reader registered, and a
`sources.yaml` entry for `project/infra/release-*/blocker-status` that
declares `state` and `title` structured, as the entry in
[MODULES.md section 5](../../docs/MODULES.md#5-source-registry) does.

**Authority:** `system_of_record`, because the quoted title is a field that
registry entry declares structured. Under an entry that left `title` out, the
title would be `untrusted` source content and so would this record.

**Why:** an issue gets closed in a browser, by someone else, while no agent
session is open. A stored "the release is blocked" would keep loading for
weeks. The pointer reads the issue state at the moment it matters.

**How the read happens:** the GitHub reader fetches the issue as structured
data and `pointer.select` takes one field from it. No model call is involved.
The source digest covers the selected title only, so a new comment on the
issue does not look like a change to this record.

**If the reader is off or the network is down:** the read fails, and
`if_unreadable: say_unknown` applies. The agent says it does not know whether
the release is blocked. It does not answer from an earlier session.

`read_before: act` lets the agent discuss the blocker as unverified, and
requires the read before anything depends on it: tagging a release, telling
someone it is unblocked.
