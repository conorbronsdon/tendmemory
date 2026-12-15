# Does checking a current source improve an answer?

In the [correction evaluation](../eval/RULES.md), both history arms search
the same synthetic turns. Only `raw_history_fresh` also gets the current
sources. The vendor example asks whether an old pending approval still
warrants a reminder after the register changes.

Run just these two arms from the repository root. Add `--fixture vendor-approval`
to isolate the reminder or `--out FILE` to save the compact report.

```sh
python eval/harness/run.py --history-only
```

Exit 0 means playback completed, even if a recorded answer failed.
An invalid replay, missing answer or skipped comparison returns 1.
Invalid options or an unreadable file return 2. The report counts missing
answers after retries and names the run count.

Read `history_diagnostics` in the harness results. Check `mode`,
`valid_eval_result` and `invalid` first. An offline replay exercises the
pipeline with recorded answers. Its counts cannot establish model quality.

| Field | Interpretation |
| --- | --- |
| `totals` | Counts fixture and probe pairs once each. |
| `probes[].effect` | A win means only the arm with fresh sources passed. A loss means only history alone passed. A tie can mean both failed. Check the two arm statuses. |
| `probes[].run_counts` | Pairs the two arms by run number to expose variation within a probe. The arms run independently. |
| `probes[].cost` | For complete live usage, sums each arm's input and output tokens across all runs. Counts tool calls separately. The delta subtracts history alone from history with fresh sources. |

By default, each arm must pass at least three of five runs for a probe to
pass. Smoke runs with a different run count require a strict majority. If
missing grades could change the outcome, the comparison is skipped. A
run that exhausted retries keeps its failing grade. If the harness marks
the evaluation invalid, all comparisons count as invalid.

Costs exclude grader usage. A scripted replay, invalid evaluation, skipped
run, missing usage or zero total tokens for any answer gives a null cost.
The diagnostic contains no answer text, tool arguments or grader reasons.

Use `history_pairs` for the complementary question of what adding history
changes when access to current sources stays fixed. Neither comparison
replaces the store checks or the correction verdict.
