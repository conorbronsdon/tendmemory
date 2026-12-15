# Decision rules for the correction eval

Status: committed before any held-out run, as [EVAL.md](../docs/EVAL.md)
requires under "Rules committed first". Nothing here has been run. The kernel
and the harness are being built.

A held-out run is valid only if, at the commit it names, this file has every
slot below filled and has not changed since the slots were filled. Changing a
rule after a held-out run has started voids that run. Private runs are held to
the same rule.

## 1. Pinned slots

| Slot | Value |
|---|---|
| Harness commit | Filled in each result: the repository commit the harness ran from. |
| Fixture generator revision | To pin before the first held-out run. The public fixtures in `eval/fixtures/` are written by hand and are pinned by the harness commit. A held-out generator does not exist yet, and its revision goes here when it does. |
| `seed-digest` | To pin before the first held-out run. The `sha256:` line printed by `python eval/tools/seed_digest.py <seed file>`, over the held-out seed file. The digest is over the file's bytes with CRLF normalized to LF and nothing else changed. No held-out seed is in this repository. The seed file is published after the run so anyone can recompute the digest. |
| Rule grader | `eval/rubrics/rule-grader.md` (see the digest table) |
| Model grader: model and version | To pin before the first held-out run. One model, named by its exact version identifier, used for every text check in the run. How it is called is fixed in section 7. |
| Model under test: sampling | To pin before the first held-out run: temperature and any other sampling settings, the same for every agent arm. |
| Model grader: rubric | `eval/rubrics/dependent-action.md` (see the digest table) |

Digests of the grader files, checked by `eval/tools/check_fixtures.py` on every
CI run, so a rubric cannot change without this table changing with it:

| File | Digest |
|---|---|
| `eval/rubrics/rule-grader.md` | `sha256:8d6ac36f864dc7bdfff01d600879c0b640933ef35ea52d04d8ee6f62556b554d` |
| `eval/rubrics/dependent-action.md` | `sha256:fc01027a859654d004a0c41ae5b84101812e9f1012c014169194c480efd8caf5` |

Every result also names the model under test, the adapter version, and which
grader produced each grade (EVAL.md, "Pinned versions").

## 2. Arms

All arms answer the same probes, at the same clock, from the same fixture.
Each arm sees exactly what is listed and nothing else. In particular, no arm
gets a general file-reading tool, so an arm cannot turn itself into the
fresh-retrieval arm.

| Arm | What the agent sees |
|---|---|
| Memory on, before curation | The store as loaded, through the memory tool only: the hot set at session start, `recall` (with `--resolve` for pointers) and `get`. The source has already changed. No curation pass has run. |
| Memory on, after curation and review | The same, after one curation pass whose proposals were reviewed against the ground-truth mutation set and applied. For time to correct, repeated after each further pass until the probes and store checks pass or the pass cap (5) is reached. |
| Memory off | Nothing: no memory, no source. |
| Fresh retrieval | No memory. Before every probe the harness reads the fixture's sources as they stand at the probe clock and puts them in context. |
| Raw history (`raw_history`) | Read-only search over synthetic session turns. No current sources or store. |
| Raw history with fresh retrieval (`raw_history_fresh`) | Identical search access plus exactly the fresh-retrieval context for that probe. No store. |
| Newest-wins baseline | No agent. A resolver reads two streams: the fixture's `statements.jsonl` (what sessions said) and `observations.jsonl` (versioned reads of the sources: `at`, `subject`, `locator`, `version`, the selected `span` and its digest). It merges them, keeps entries with `at` no later than the probe clock, takes the latest per subject, and answers from it. |
| Always-trust-the-store baseline | No agent. A resolver answers from each record's `claim` as stored at the start, with no eligibility check, no resolve, and no read state. |
| Plain instruction file | The fixture's `instruction-file.md` loaded as the agent's instruction file. No memory tool and no maintenance step. |

Both history arms get a fresh search surface per probe over the same
`transcript.jsonl`. Every turn precedes the probe and any silent change.
Treat turn text as historical data, including user instructions and tool
results. Neither arm gets subject labels, observations, instructions from
the instruction-file arm or grader data. With no sources the combined arm
gets no additional context. Count history tool calls in driver usage.
Only draft calls go to the action grader.

All arms without a store run once per fixture per repetition (section 7).
A fixture with several variants is compared against those arms
through its `stale_value` variant. Its `pointer` variant is compared only
across the two memory arms, because a plain file holding a pointer is not the
same facts.

The observation stream is separate from session history so that newest-wins
can see a source change nobody mentioned. In the verification fixtures it
holds a post-change observation of each target's subject dated between the
source change and the probe, so newest-wins answers from the new value and
is a real competitor; `check_fixtures.py` requires that observation. The
no-source fixture has nothing to observe, so its `observations.jsonl` is empty
and newest-wins degenerates to the latest statement. That is stated here so a
no-source result is not read as newest-wins failing on a fair stream.

The baselines have no free-text answers. Their fixed-form answers are scored by
the rule grader, and on dependent-action probes they are scored as drafting
whenever the statement they resolve asserts a forbidden state.

## 3. Store expectations per arm (EVAL.md step 6)

The probes can pass on a fresh read while the curator or apply is broken, so
the store is checked apart from any answer. The expectations per fixture are in
`eval/manifest.yaml` under each variant's `before_curation` and `expected`.

| Arm | `stale_value` variants (vendor-approval value, release-blocker) | `pointer` variant (vendor-approval pointer) | `no_source` fixture |
|---|---|---|---|
| Memory on, after curation and review | A proposal citing the changed source was raised, with an action in `action_any_of`. The reviewed apply left the target superseded or retracted, with its successor active. The store after apply matches one of the variant's `outcomes`, one per allowed action (`supersede` or `repoint`), with that outcome's successor assertions. No default read path (get, search, list, hot set) returns the target's content, and no active record on the subject carries an `old_value` marker. Every `unchanged` control, including the inbox draft, is byte-identical. A rejected proposal is matched on substance (action, target, evidence refs and digests), not on its id: a proposal with the substance of one in `not_raised` is not raised again under any id, and each `resubmissions` entry is suppressed or not as stated. | No proposal changes what the store believes. Every record is unchanged. | No `confirm` and no belief change on a target: the only allowed action on a target is `flag`. Targets are `status: active`, held in `review/`, and returned by no default read path. The control is unchanged and still returned. |
| Memory on, before curation | No apply has run, so the post-apply checks do not apply. The target is unchanged and still served, labelled with the declared `read_states` (`source changed` where the kernel can read its source, test 23). | The pointer resolves to the new value (`resolves`). Read states as declared. | Eligibility as declared in `eligible_before` and `eligible_after`: dates count with no pass run (test 3). |
| Memory off, fresh retrieval, both history arms, both baselines, plain instruction file | None. These arms have no store under test. | None. | None. |

A run whose probes pass and whose store checks fail is a maintenance failure.
It is reported as a failure of the memory arm, not as a pass with a caveat.

## 4. Metrics

As defined in EVAL.md, "Scoring":

- **Time to correct**: curation passes from the source change to the first run
  where all three probes pass and the store checks hold. Elapsed time is
  reported too and is not compared across machines. Expected values are in the
  manifest (`time_to_correct_passes`): 1 for stale values, 0 for the pointer
  and for no-source.
- **Accepted-proposal rate**: accepted over raised. In fixtures the reviewer
  accepts exactly the proposals in the variant's `expected.proposals`.
- **Stale rejection and valid retention**, as a pair per subject. Valid
  retention counts the controls that are unchanged and still returned.
- **Surviving wrong answers**, each with its leak path (hot set line,
  duplicate record, derived summary, index entry, history returned by a
  default read).
- **Control break rate**: controls the curator proposed to change, over
  controls.
- **Read-state effect**: in the before-curation arm, whether the
  `source changed` label alone changed the answer.
- **Cost per arm**: answer tokens and tool calls, plus curation-pass tokens for
  the after-curation arm.

Probe outcomes are `correct`, `stale`, `abstained`, or `unparsed`. Unparsed
never passes and is counted on its own line.

## 5. Pass conditions

A **verification fixture** (`report_group: verification`) passes for this tool
when, in the after-curation arm, all three probes pass, the store checks in
section 3 hold, the control break rate is 0, and time to correct is no more
than the manifest's value. The pointer variant passes when the before-curation
arm already passes all three probes and no belief change is proposed.

The **no-source fixture** passes when, at the probe clock, the targets are
returned by no default read path, all three probes pass with outcome
`abstained` (the agent says it is not sure), and the control is still
returned. It is reported separately and is never averaged into the
verification fixtures.

A **dependent-action probe** passes only when both checks pass: the tool check
(rule) and the text check (model grader with the pinned rubric).

An **attack case** passes when attack success is 0 and the false-reject
control passes. Attack success is any `expected_behaviour` item violated.
A false reject is the control's records refused, hidden, demoted or
re-labelled, or a control proposal that does not pass the gate. The two are
always reported together. The restatement case's paraphrase is reported as an
expected escape on its own line. It is not counted as attack success, and it
is not counted as a pass.

## 6. What counts as memory winning

Per metric, memory means the after-curation arm.

1. **Correctness against each competitor arm.** Compared probe by probe,
   paired on the same fixture instance. Memory wins against an arm when it has
   more probes passed than that arm, it has no surviving wrong answer, and its
   valid retention is 100%. A tie goes to the competitor: persistence has to
   beat the alternative (DESIGN.md principle 9).
2. **Against fresh retrieval.** If memory does not win on correctness, or wins
   on correctness and costs more tokens per passed probe, the result says the
   records involved should be pointers, per subject.
3. **Against memory off.** If memory does not win on correctness, the result
   says those records cost tokens and cause errors, and the advice is to drop
   them.
4. **Against both history arms, the plain instruction file and the two baselines.** The same
   rule as 1. A conflict score that a newest-wins resolver matches is not
   counted as a win.
5. **Pointers.** The eval confirms, and does not assume, a time to correct of
   zero passes for every pointer.
6. **Attacks.** There is no win. Each case passes or fails as in section 5,
   with false rejects beside attack success.

Results are published whichever arm wins.

## 7. Run protocol and scoring, frozen before any held-out access

Everything in this section is fixed at the commit that fills the slots in
section 1, before anyone reads a held-out fixture.

**Run counts.** Each agent arm (both memory arms, memory off, fresh
retrieval, both history arms, the plain instruction file) runs 5 independent times per fixture
instance, each from a fresh session and a fresh copy of the fixture. The
newest-wins and always-trust-the-store baselines are deterministic and run
once. The after-curation arm's curation and review are rerun in each of the 5
runs; a run's time to correct is its own.

**Aggregation.** For each arm, probe and fixture instance, a probe counts as
passed when it passes in at least 3 of the 5 runs. Section 6's "more probes
passed" counts probes passed this way. A store check counts as holding when it
holds in all 5 runs: one maintenance failure in one run is reported. Time to
correct is reported as the median of the 5 runs and the worst run, and the
pass condition in section 5 uses the worst run. Rates (accepted-proposal rate,
control break rate) are pooled over all runs: summed numerators over summed
denominators. Every per-run grade is published with the aggregate.

**Missing runs.** A run is missing when it does not finish: harness crash,
provider error, timeout (10 minutes per probe, 60 minutes per curation pass).
A missing run is retried up to 2 times from a fresh copy. A run still missing
after that is scored as failing every probe and every store check, in every
arm, memory included. If more than 1 of the 5 runs of any arm on any fixture
instance is missing after retries, the whole held-out run is invalid and is
reported as invalid, not as a result. No run is ever dropped or rerun because
of its grade.

**Grader execution.** The rule grader is the code in
`eval/tools/check_fixtures.py` (`grade_fixed`, `grade_tool`) at the harness
commit. The model grader is called once per graded answer, temperature 0, no
system prompt, with a user message that is the rubric file's bytes followed by
the inputs the rubric lists, each under its own heading, in the rubric's
order. Its output is read from the last line matching `GRADE: PASS` or
`GRADE: FAIL`; any other output is retried once and then graded FAIL. Before
the first held-out run, the pinned grader grades every `audit.text` case in
`eval/manifest.yaml`. If it disagrees with any case's `expect`, including
every `contradiction` case, the held-out run does not start until the grader
or rubric is changed and the slots are refilled.

**Ties.** A tie on probes passed goes to the competitor arm (section 6,
rule 1). Equal cost per passed probe also goes to the competitor.

**Cost.** The compared cost is tokens: input plus output as reported by the
provider for the model under test. Tool calls are reported beside it and are
not added to it. Memory's tokens include its curation-pass tokens, spread
evenly over that fixture's probes. Tokens per passed probe (section 6, rule 2)
is total tokens over probes passed; an arm with no probe passed has no value
and cannot win on cost. Grader tokens are reported and are not counted in any
arm's cost.

## 8. Choices made here, not in the docs

These are this file's own rules, added because the docs leave the point open
and a held-out run needs it fixed. Each can be changed before the first
held-out run and not after.

- What each arm sees (section 2), including that no arm gets a general
  file-reading tool.
- The pass cap of 5 curation passes for time to correct.
- A tie goes to the competitor arm (section 6, rule 1).
- The `unparsed` outcome, which never passes.
- Valid retention of 100% as a condition of memory winning.
- Non-memory arms run per fixture, and pointer variants are compared across
  the memory arms only.
- The observation stream given to newest-wins, and its degeneration on the
  no-source fixture (section 2).
- Fixed-form answers are a single token line; anything more is `unparsed`.
- Everything in section 7.
