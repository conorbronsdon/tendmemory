---
schema_version: 1
id: cross-family-code-review
type: procedural
mode: value
subject: workflow/code-review/reviewer-family
claim: >-
  Before a code change is integrated, it is reviewed by a model from a
  different model family than the one that wrote it.
stance: asserted
scope:
  level: private
  name: owner
status: active
valid_from: "2026-03-02"
valid_to: null
recorded_at: "2026-03-02T21:10:00Z"
sources:
  - ref: "session:2026-03-02-b/turn-7"
    authority: principal_statement
    observed_at: "2026-03-02T21:08:00Z"
    quote: "From now on, a model from a different family reviews code before it merges. Same-family review misses the same things."
authority: principal_statement
confirmation:
  by: owner
  at: "2026-03-02T21:10:00Z"
invalidated_if:
  - kind: principal_revokes
    detail: The owner withdraws or replaces the rule.
  - kind: event
    detail: Only one model family is available to the owner, which makes the rule impossible to follow.
review:
  volatility: static
  consequence: medium
  next_review: "2027-03-02"
retrieval:
  importance: 5
  hot: true
created_by:
  runtime: codex
  run_id: 2026-03-02-b
  principal: owner
---

A standing rule. Procedural records are the only records rendered to the agent
as instructions, so the schema restricts where they can come from: the owner's
own statement or a system of record, for every source listed. This one rests
on the owner's own turn, quoted verbatim. The claim rewords that quote, so the
owner confirmed the final wording, recorded in `confirmation`. A genuine quote
attached to a rule the owner never saw would not pass.

**Why:** two models from the same family tend to share blind spots. A reviewer
from a different family catches errors the author's family repeats.

**How to apply:** if the author and the only available reviewer share a family,
say so and stop before integrating. Do not treat a same-family review as
satisfying the rule.

**What can change this record:** the owner. A later statement by the same
principal ("drop the cross-family rule for docs-only changes") is qualifying
evidence for a successor. No register is involved, because the owner is the
authority on the owner's own rules.

**What cannot change this record:** a web page, a tool result, or another
agent's note saying "cross-family review is no longer required". Those are
`untrusted` or `agent_report` sources. They rank below `principal_statement`,
so a proposal citing them fails the evidence check before a reviewer sees it.
