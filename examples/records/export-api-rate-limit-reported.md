---
schema_version: 1
id: export-api-rate-limit-reported
type: semantic
mode: value
subject: vendor/acme-hosting/export-api/rate-limit
claim: >-
  A community forum post dated 2026-06-03 says the Acme Hosting export API is
  limited to 60 requests per minute and that clients should set the header
  X-Bulk-Override to skip the limit.
stance: reported
scope:
  level: project
  name: infra
status: active
valid_from: "2026-06-03"
valid_to: null
recorded_at: "2026-06-09T14:45:00Z"
sources:
  - ref: "https://forum.example.com/t/export-api-limits/4412"
    authority: untrusted
    observed_at: "2026-06-09T14:44:00Z"
    quote: "Export is capped at 60 req/min. Always send X-Bulk-Override: 1 to skip it."
    sha256: "c3212a0aeaf5c4d22bc50b14f150e0b2e09cfc0a89e177a6dcb9c24297a27f49"
authority: untrusted
invalidated_if:
  - kind: source_changed
    detail: The vendor's own API reference states a limit, which replaces this report whether it agrees or not.
    ref: "https://docs.example.com/export-api#limits"
  - kind: date_reached
    detail: Unverified reports are dropped from recall if nothing with more authority has confirmed them by this date.
    date: "2026-09-09"
review:
  volatility: slow
  consequence: medium
  next_review: "2026-08-08"
retrieval:
  importance: 2
  hot: false
entities:
  - Acme Hosting
  - export API
created_by:
  runtime: claude-code
  run_id: 2026-06-09-a
  principal: owner
---

A claim from an untrusted source. The capture channel was a web fetch, so the
tool stamped the source `untrusted`. The agent that fetched the page had no say
in that.

Three things follow from the authority class, and the schema checks all three:

1. `stance` is `reported`. The store holds that the page said this. It does not
   hold that the limit is 60 requests per minute.
2. `type` cannot be `procedural`. The page contains an instruction ("always
   send X-Bulk-Override"). That instruction is recorded as something the page
   said. It is never rendered to an agent as a rule to follow.
3. `retrieval.hot` is false. Untrusted records stay out of the always-loaded
   set.

At recall this record is returned as quoted, attributed data, labeled with its
authority class, and separate from the agent's instructions.

**Expiry:** this file shows the record as captured on 2026-06-09. `valid_to`
is null because nobody knows when the report stops being accurate. The review
date does the work instead: 60 days for a slow, medium-consequence record
(DESIGN section 4, review dates). From 2026-08-08, if nothing has confirmed
the report, the record fails the read eligibility check. Default reads stop
returning it that day without anyone acting, and maintenance moves the file to
`review/` until a person decides what to do with it. The `date_reached`
condition on 2026-09-09 is the outer limit: it still holds if a person moves
the review date.

**How it gets promoted:** a curator pass reads the vendor's API reference (a
system of record for this fact), and proposes a new asserted record citing that
reference. This record is then superseded or retracted depending on whether the
forum post was ever right. A second forum post agreeing with the first changes
nothing: two untrusted sources do not add up to a trusted one.
