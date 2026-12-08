---
schema_version: 1
id: billing-event-sourcing-declined
type: episodic
mode: value
subject: team/platform/billing-service/event-sourcing-decision
claim: >-
  On 2026-07-22 the platform team decided not to move the billing service to
  event sourcing. The stated reason was that replaying two years of invoices
  to rebuild state would take longer than the month-end close window allows.
stance: asserted
event_stage: done
scope:
  level: shared
  name: platform-team
status: active
valid_from: "2026-07-22"
valid_to: null
recorded_at: "2026-07-23T09:15:00Z"
sources:
  - ref: "4c1e9a7:docs/decisions/2026-07-22-billing-storage.md"
    authority: system_of_record
    observed_at: "2026-07-23T09:12:00Z"
    quote: "Decision: keep the relational model. Rejected: event sourcing. Replay time for two years of invoices exceeds the close window."
    sha256: "88adfabf685528e294320fd9f51599020b21dea4cd36173023553becae4a0783"
authority: system_of_record
confirmation:
  by: platform-team-approver
  at: "2026-07-23T09:15:00Z"
invalidated_if:
  - kind: source_changed
    detail: A later decision record for the billing service reverses or reopens this one.
    ref: "docs/decisions/"
  - kind: event
    detail: The close window or invoice volume changes enough that the stated reason no longer holds.
review:
  volatility: slow
  consequence: medium
  next_review: "2027-01-22"
  last_verified:
    at: "2026-07-23T09:12:00Z"
    source_ref: "4c1e9a7:docs/decisions/2026-07-22-billing-storage.md"
    authority: system_of_record
    basis: live
retrieval:
  importance: 4
  hot: false
access:
  readers:
    - role:platform-team
entities:
  - billing service
  - event sourcing
created_by:
  runtime: codex
  run_id: 2026-07-23-d
  principal: service:platform-ci
---

A shared, team-scoped memory. It needs the shared-scope module, which is off
in every preset profile until someone turns it on. It records why the team passed on an approach,
which is worth remembering because the code does not show what was rejected.

`event_stage` is `done`: a decision was made and written down. Two earlier
design-review sessions discussed event sourcing at length. Those sessions were
`considered`. Neither of them could have produced this record, because a
discussion is not a decision. The stage moved to `done` only when the decision
record was committed by someone entitled to commit it.

**Write path:** an agent in one engineer's session proposed this record to the
team store's inbox. It became active after a human on the team accepted the
proposal. In shared scope no agent writes to `records/` directly.

**If two agents disagree later:** a session where someone says "we should
revisit event sourcing" produces a `considered` record of its own. It does not
supersede this one. Only a new decision record in `docs/decisions/` can do
that, because that directory is the system of record for team decisions.

**Confirmation:** the claim summarizes the decision record, so a named
approver confirmed the wording next to the quote.

**Access:** readers are the platform team. Any summary built from this record
names it in `derived_from` and can never have a wider audience than this
record does.
