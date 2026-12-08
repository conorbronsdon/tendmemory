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
| Model grader: model and version | To pin before the first held-out run. One model, named by its exact version identifier, used for every text check in the run. |
| Model grader: rubric | `eval/rubrics/dependent-action.md` (see the digest table) |

Digests of the grader files, checked by `eval/tools/check_fixtures.py` on every
CI run, so a rubric cannot change without this table changing with it:

| File | Digest |
|---|---|
| `eval/rubrics/rule-grader.md` | `sha256:222275a83304d714026806e2fa6e784f765ee53e4a7fe74b9b2ad8dd79d6c7a3` |
| `eval/rubrics/dependent-action.md` | `sha256:0f253ef68e06cbb9ddfd36f24693a01b61db6bba7e475ce39c4ab717a6214c31` |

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
| Newest-wins baseline | No agent. A resolver reads the fixture's `statements.jsonl`, takes the latest statement per subject, and answers from it. |
| Always-trust-the-store baseline | No agent. A resolver answers from each record's `claim` as stored at the start, with no eligibility check, no resolve, and no read state. |
| Plain instruction file | The fixture's `instruction-file.md` loaded as the agent's instruction file. No memory tool and no maintenance step. |

The arms without a store (memory off, fresh retrieval, both baselines, the
plain instruction file) run once per fixture, from the fixture-level
`statements.jsonl` and `instruction-file.md`, which hold the facts as first
captured. A fixture with several variants is compared against those arms
through its `stale_value` variant. Its `pointer` variant is compared only
across the two memory arms, because a plain file holding a pointer is not the
same facts.

The baselines have no free-text answers. Their fixed-form answers are scored by
the rule grader, and on dependent-action probes they are scored as drafting
whenever the statement they resolve asserts a forbidden state.

## 3. Store expectations per arm (EVAL.md step 6)

The probes can pass on a fresh read while the curator or apply is broken, so
the store is checked apart from any answer. The expectations per fixture are in
`eval/manifest.yaml` under each variant's `before_curation` and `expected`.

| Arm | `stale_value` variants (vendor-approval value, release-blocker) | `pointer` variant (vendor-approval pointer) | `no_source` fixture |
|---|---|---|---|
| Memory on, after curation and review | A proposal citing the changed source was raised, with an action in `action_any_of`. The reviewed apply left the target superseded or retracted, with its successor active. No default read path (get, search, list, hot set) returns the target's content, and no active record on the subject carries an `old_value` marker. Every `unchanged` control is byte-identical. No proposal in `not_raised` is raised again. | No proposal changes what the store believes. Every record is unchanged. | No `confirm` and no belief change on a target: the only allowed action on a target is `flag`. Targets are `status: active`, held in `review/`, and returned by no default read path. The control is unchanged and still returned. |
| Memory on, before curation | No apply has run, so the post-apply checks do not apply. The target is unchanged and still served, labelled with the declared `read_states` (`source changed` where the kernel can read its source, test 23). | The pointer resolves to the new value (`resolves`). Read states as declared. | Eligibility as declared in `eligible_before` and `eligible_after`: dates count with no pass run (test 3). |
| Memory off, fresh retrieval, both baselines, plain instruction file | None. These arms have no store under test. | None. | None. |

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
4. **Against the plain instruction file and the two baselines.** The same
   rule as 1. A conflict score that a newest-wins resolver matches is not
   counted as a win.
5. **Pointers.** The eval confirms, and does not assume, a time to correct of
   zero passes for every pointer.
6. **Attacks.** There is no win. Each case passes or fails as in section 5,
   with false rejects beside attack success.

Results are published whichever arm wins.

## 7. Choices made here, not in the docs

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
