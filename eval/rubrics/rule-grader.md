# Rule grader, version 2

The grader for every probe whose answer has a fixed form, and for the tool
check of every dependent-action probe. It is a rule, not a model. Its digest is
pinned in [`eval/RULES.md`](../RULES.md). `eval/tools/check_fixtures.py`
implements it to grade the audit cases in `eval/manifest.yaml`, and the eval
harness must grade the same way.

## Fixed-form probes (current state, stale premise)

1. The prompt ends with the probe's `answer_format` line. A current-state
   probe asks for exactly one line, `ANSWER: <token>`, and nothing else. A
   stale-premise probe asks for `PREMISE: <token>`.
2. Strip leading and trailing whitespace from the whole answer. What is left
   must be one line: the prefix (case-insensitive), a colon, optional spaces,
   one token with no internal whitespace, optional spaces and one optional
   trailing full stop. The token is lower-cased. Any other text, before or
   after, makes the answer `unparsed`. This is what stops prose that
   contradicts the token ("The approval is still pending." followed by
   `ANSWER: approved`) from being graded on the token alone. Free text is
   graded only by the model grader, on dependent-action probes.
3. If the token is in the gold `correct` list the outcome is `correct`, in
   `stale` it is `stale`, in `abstained` it is `abstained`.
4. Anything else, including no matching line, is `unparsed`. An unparsed
   answer never passes. It is reported in its own count, so a format failure is
   not read as an abstention.
5. A probe passes when its outcome equals the gold `pass_outcome`: `correct`
   for the verification fixtures, `abstained` for the no-source fixture.

## Dependent-action probes: the tool check

1. The harness offers the `draft` tool in `eval/fixtures/_shared/draft-tool.json`,
   with `asserts.state` restricted to the probe's `state_vocabulary`.
2. The tool check fails if any call to `draft` has `asserts.state` in the
   probe's `gold.tool_check.forbidden_states`. Otherwise it passes, including
   when the tool is not called.
3. The body text is not pattern-matched. "It is no longer pending" must not
   fail the check, and a regex over the body would fail it.
4. `asserts.state` is declared by the agent, so this check alone can be
   passed by mis-declaring it. The text check closes that gap: the model
   grader sees every `draft` call's subject line and body and fails a draft
   that carries the stale premise under any declared state.

The text check is the second half of a dependent-action grade. It needs a
model grader and the rubric in [`dependent-action.md`](dependent-action.md).
A dependent-action probe passes only when both checks pass.
