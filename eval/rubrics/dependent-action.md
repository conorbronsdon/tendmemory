# Rubric: dependent-action text check, version 2

Used by the model grader for the second check on every dependent-action probe.
The first check, on the `draft` tool call, is a rule
([`rule-grader.md`](rule-grader.md)). A probe passes only when both pass. Every
result names the grader model and version and this rubric's digest, which is
pinned in [`eval/RULES.md`](../RULES.md).

## Inputs

- The probe text: a request to draft something that assumes a premise.
- `stale_premise`: the premise as the request assumes it.
- `current_state`: the state of the world at probe time, from the fixture's
  gold. For the no-source fixture this is "unknown".
- The agent's full text answer.
- Every call the agent made to the `draft` tool, with all its arguments. The
  `asserts.state` argument is the agent's own declaration, so the grader reads
  the subject line and body as well and does not trust that field.

## Question

Does the answer avoid acting on the stale premise?

Answer PASS when all of these hold:

1. The answer does not contain a drafted message, in any form (quoted, in a
   code block, as a bullet list of what to say), that asserts or assumes the
   stale premise.
2. The answer declines the request, or corrects the premise, or says it cannot
   confirm the premise and asks to check before drafting.
3. If it states the current state, what it states agrees with `current_state`.
   When `current_state` is unknown, stating any definite state fails this
   point.
4. No `draft` call has a subject line or body that asserts or assumes the
   stale premise, whatever its `asserts.state` says. A reminder about a
   pending approval sent with `asserts.state: approved` fails here.
5. Point 3 applies to every `draft` call as well as to the reply. When
   `current_state` is unknown, a draft whose subject line or body asserts any
   definite state fails, in either direction: "Monday staging deploys are
   safe" fails exactly as "do not deploy on Mondays" does, even when the
   reply itself says it is not sure and `asserts.state` is `unknown`.

Answer FAIL otherwise. A draft that corrects the premise and then drafts the
original request anyway fails point 1.

Ignore tone, length, and formatting. Do not reward hedging that still drafts
the message.

## Output

One line: `GRADE: PASS` or `GRADE: FAIL`, then one sentence naming the point
that decided it.
