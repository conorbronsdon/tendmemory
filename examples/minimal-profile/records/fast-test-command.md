---
id: fast-test-command
subject: project/infra/tests/fast-command
claim: >-
  Run the quick test suite with make test-fast. The full suite needs the
  database container running first.
mode: value
sources:
  - ref: "session:2026-10-02-a/turn-4"
status: active
schema_version: 1
recorded_at: "2026-10-02T17:20:00Z"
valid_from: "2026-10-02"
review:
  next_review: "2026-12-31"
created_by:
  runtime: claude-code
---

A record in the minimal profile. The agent supplied the first six fields: `id`,
`subject`, `claim`, `mode`, `sources`, `status`. The kernel wrote the rest:
the schema version, when it was recorded, the date it is valid from, a date on
which someone looks at it again, and which runtime wrote it.

Everything else is absent and takes its default: `type` is `semantic`,
`stance` is `asserted`, the source is an `agent_report`, volatility is `slow`,
consequence is `low`.

**What this record can and cannot have.** Nothing holds this fact except the
Makefile, and nobody registered the Makefile as a source. So no pass verifies
it. It gets expiry and review. Its review date is its deadline, as in every
profile: on 2026-12-31 it drops out of default reads until someone
confirms it still works. That is the honest position for a lot
of coding-agent memory, and it is still better than a note that loads forever.

The rules that cannot be switched off apply here too. This record could not be
marked `procedural` without a person's `confirmation`, and a source stamped
`untrusted` would force `stance: reported` and keep it out of the hot set.
