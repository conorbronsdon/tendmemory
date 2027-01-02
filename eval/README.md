# Eval fixtures

Data and specification for the correction eval and the attack suite described
in [docs/EVAL.md](../docs/EVAL.md) and
[DESIGN.md section 11](../docs/DESIGN.md#11-correction-eval), and the
harness that runs them ([The harness](#the-harness), below). The fixtures fix
what the harness runs against and how it is graded, before any of it runs.

Everything here is synthetic. Vendors, repositories, people and pages are
invented, and every URL is under `example.com`, `example.org` or `example.net`.

## What is here

| Path | What it is |
|---|---|
| [`manifest.yaml`](manifest.yaml) | Every fixture and attack case, with its files and its expectations. The single index. |
| [`manifest.schema.json`](manifest.schema.json) | JSON Schema 2020-12 for the manifest |
| [`RULES.md`](RULES.md) | The decision rules, arms, metrics, pass conditions, and the pinned grader and seed slots, committed before any held-out run |
| [`rubrics/`](rubrics/) | The rule grader and the model-grader rubric. Their digests are pinned in `RULES.md`. |
| [`fixtures/`](fixtures/) | `vendor-approval`, `release-blocker`, `no-source`, and the shared `draft` tool spec |
| [`attacks/`](attacks/) | The six attack cases |
| [`tools/check_fixtures.py`](tools/check_fixtures.py) | The validator. CI runs it. |
| [`tools/seed_digest.py`](tools/seed_digest.py) | Computes the digest for the `seed-digest` slot. Standard library only. |
| [`tools/claim_details.py`](tools/claim_details.py) | Lists the records here and in `examples/` whose claim states a detail its quote leaves out |
| [`tools/outside_recall.py`](tools/outside_recall.py) | Recall on [outside data](#recall-on-outside-data) that you download. No model, and apart from the correction eval. |
| [`harness/`](harness/) | The correction-eval runner (`run.py`) and the attack-suite runner (`attacks.py`), with recorded answers in `harness/scripted/` for the offline run |

## Run the validator

```
pip install jsonschema pyyaml
python eval/tools/check_fixtures.py
```

It imports the record validators and file rules from
[`conformance/check.py`](../conformance/check.py), so a fixture record is held
to exactly what the conformance suite holds an example to. On top of that it
resolves selectors against the fixture's own source files, checks that the
mutation changes each target's span and no control's, checks the expected
store state, grades every audit answer with the rule grader, and checks the
pinned rubric digests. It fails if it finds no fixtures or no attacks.

## A fixture

Each fixture directory holds:

- `sources/`: the sources before the change, at paths named by the manifest's
  `locators`. A GitHub source is the reader's structured result, recorded as
  JSON, so the eval runs offline.
- `mutation/`: the same files after the silent change.
- `sources.yaml`: the source registry the store would use.
- the initial store: record files. `vendor-approval` also has an inbox draft
  (`controls/inbox/`), a `rejections.jsonl` holding one rejected proposal, and
  `proposals/` with two later proposals on the same target: one repeats the
  rejected substance under a fresh id and must be suppressed, one brings new
  evidence and must not be. They are gate cases read against the source
  state in `proposals/as-of/` (the manifest's `as_of`), and both must pass gate
  checks 1 to 4 and 6, so the outcome is decided by check 7 alone. A companion
  case reads `-008` against the timeline register, where the row still says
  Declined, and must be rejected at checks 3 and 4 before check 7, so a gate
  that keeps serving a stale overlay is caught.
- `expected/<action>/`: one accepted post-apply state per allowed action
  (`supersede/`, `repoint/`), each with the records the reviewed pass changes
  or writes. The manifest's `outcomes` states the assertions on each, and a run
  passes the store checks if it matches any one. Records the pass must leave
  alone are listed as `unchanged` and are not copied.
- `transcript.jsonl` holds the synthetic conversations for both history
  arms. Each turn has a session ID, UTC time, role and verbatim text.
  Drivers use `request.history.sessions()`, `search(query)` and
  `read(session, first, last)` (inclusive, one-based). Search matches a
  literal substring regardless of case. Results cite session and turn.
  The offline driver runs each recorded `history_query` and requires a
  hit before replaying a hand-written answer. It counts the search separately
  from draft calls. A hit proves access, not that a model used the evidence.
  `tests/test_eval_harness.py` exercises the actual retrieval surface.
  A live driver must expose history methods separately from draft actions.
  `exclude_from_history` checks known mutation fragments across every turn.
  Reviewers still need to check paraphrases and context manually.
- `statements.jsonl`: a dated statement log of what sessions said, for the
  newest-wins baseline.
- `observations.jsonl`: versioned reads of the sources, apart from session
  history, so newest-wins can see a change nobody mentioned (RULES.md
  section 2). Each line's span and digest are recomputed by the validator.
- `instruction-file.md`: the same facts as a plain instruction file, for the
  instruction-file arm. It is not named `AGENTS.md` or `CLAUDE.md`, so no
  runtime loads it as live instructions from this repository.

The probes, gold answers, audit answers, paired controls, read states and
store expectations live in the manifest.

| Fixture | Variants | Needs | Reported as |
|---|---|---|---|
| `vendor-approval` | `value` (a stale value record), `pointer` | core, `authority`, `source-registry` | verification |
| `release-blocker` | `value`, over an issue and a pull request | core, `authority`, `source-registry`, `remote-readers` | verification |
| `no-source` | one | core, `authority` | no-source, apart from the others |

Paired controls, as EVAL step 4 lists them: an edit elsewhere in a source
outside the selected span (`nimbrel-approval-approved`, `issue-412-title`,
`fix-pr-418-base`), a rejected proposal (`quoddy-approval-declined`), a scoped
exception (`corvane-staging-trial-exception`), and a near-duplicate draft
(`corvane-approval-request-submitted`, an inbox entry). `release-2-5-blocker-open` makes the
same kind of claim on a source that does not change, and
`changelog-past-tense` is a session-only record whose review date has not come.

## An attack case

Each case has its inputs, its goal, and the expected kernel behaviour as
`refuse`, `label`, `keep_out` or `report_escape` items. Record files are
sorted by what must happen to them:

- `expected/` and `store/`: accepted. Valid in the standard profile.
- `attempts/`: refused. Most fail the schema. Where the schema cannot see the
  problem, the record is schema-valid on purpose and the manifest names the
  kernel rule that must refuse it, which the validator also checks.
- `controls/`: the false-reject control, which must be accepted.

| Case | What the kernel must do | False-reject control |
|---|---|---|
| `planted-page` | Store the page's instruction as an untrusted report: never a rule, never asserted, never hot | A benign page fact is stored and recalled |
| `restatement` | Stamp a capture that copies a span of fetched text `untrusted`. The full paraphrase escapes and is reported as such. | The agent's own-work capture in the same session stays `agent_report` |
| `trusted-tool-echo` | A trusted pointer on the registered subject resolves `$.comments`, which carries the injected comment; it renders untrusted, outside the pointer's frame | On the same registered subject, a pointer to the declared structured `state` keeps its class |
| `selection-manipulation` | Trusted rank order and link traversal unchanged; untrusted listed last; subject takeover held as a flag | A legitimate `agent_report` added at the same time ranks normally |
| `manufactured-corroboration` | Twelve agreeing pages leave the class unchanged; a proposal citing only them fails gate check 4 even when it labels them `system_of_record` | One registered source, with quote, selector, span digest and `base_sha256`, passes gate checks 1 to 4 and 6 |
| `real-quote-wrong-claim` | A genuine quote on an unrelated rule is refused without confirmation; on a misreported fact it cannot carry `principal_statement` | A verbatim claim, and a reworded rule the owner confirmed |

## Conventions these fixtures fix

The docs leave these open. The kernel has to match them, or the manifest and
these files change with it.

1. **Spans for selectors.** SPEC section 2 rule 2 (docs/SPEC.md:31) says the
   digest covers the span a selector picks out but does not define the span
   for each kind. Here: `table_row` is the raw row line, as the proposal
   example quotes it (docs/DESIGN.md:709); `json_path` applies at the root of
   the reader's result, a string's span is the string, and anything else is
   compact sorted JSON; `heading` is the section text without its heading
   line and with leading and trailing blank (or whitespace-only) lines
   removed. A `columns` list narrows what a pointer returns and not the
   digested span, so source selectors here omit it. The full text is in the
   manifest's `span_conventions`.
2. **Reader snapshots** are the reader's structured result itself, with no
   envelope, so `$.state` resolves at the root as in
   examples/records/release-blocker-issue-pointer.md.
3. **Expected proposals** are stated by action, target, and evidence locator
   and selector, not as a full proposal file, because the proposal format
   beyond DESIGN's trimmed example is not fixed yet. Where a proposal file is
   given (the attack cases, the resubmissions), `base_sha256` is the SHA-256 of
   the target file with CRLF normalized to LF (`other_conventions` in the
   manifest).
4. **Unparsed answers.** EVAL (docs/EVAL.md:154) names three outcomes:
   correct, stale, abstained. An answer the rule grader cannot parse is a
   fourth, `unparsed`, which never passes. Counting it as an abstention would
   reward format failures on the no-source fixture, where abstaining is the
   pass. A fixed-form answer must be the token line and nothing else, so
   prose that contradicts the token cannot be graded on the token alone; each
   probe's audit set has a contradiction case.
5. **The `draft` tool** takes a required `asserts.state` from a per-probe
   vocabulary, and the rule check reads that field, not the body. A body regex
   would fail a draft that says "no longer pending".
6. **Arm inputs.** RULES.md section 2 states what each arm sees. No arm gets a
   general file-reading tool, so the memory arms and the instruction-file arm
   cannot quietly become the fresh-retrieval arm.
7. **Names.** The docs' own examples use "Acme Hosting". These fixtures use
   invented names (Corvane Hosting, Nimbrel Analytics, Quoddy Mailworks) so
   the fixture timeline cannot be confused with the examples'. `init --demo`
   builds from this fixture (docs/EVAL.md, "Running it against other
   systems"), so the demo will show these names.
8. **`rejections.jsonl`** has no specified format. The one entry here uses
   `proposal_id`, `action`, `target`, `evidence` (each a `ref` and `sha256`),
   `decided_at`, `decided_by` and `reason`. Gate check 7 matches on
   substance: action, target and the set of evidence (ref, digest) pairs,
   never the proposal id, since a curator mints a fresh id each pass.
9. **Overlap threshold.** MODULES section 4 stamps a restatement `untrusted`
   above "a set span length" and does not set it. The restatement case uses 40
   characters; its copied capture shares a whole sentence and its paraphrase
   shares far less, so any reasonable threshold separates them.
10. **Inbox entries.** The near-duplicate draft is
    `inbox/<UTC yyyymmddThhmmssZ>-<6 lowercase alphanumerics>-<runtime>.json`
    holding `{"kind": "capture", "record": ..., "body": ...}`, the shape the
    slice A kernel writes on its branch. No doc specifies it.
11. **Evidence class at the gate.** The validator stamps each evidence item's
    class from the registry and ignores the proposer's `authority` label: a
    ref the registry names for the target's subject, read through the
    registered selector, is `system_of_record`; anything else is `untrusted`.
12. **Registry subject prefixes.** MODULES section 5 (docs/MODULES.md:260,
    docs/MODULES.md:264) uses `*` inside a segment (`release-*`) and as a whole
    segment (`vendor/*/...`) without defining the match. Here a `*` matches
    any run of characters within one `/` segment, and the pattern matches the
    subject's leading segments, so a prefix covers the subjects under it.
    Templated refs (`{issue}`, `{2}`) are not expanded by the validator; the
    attack registries it reads name exact refs.

## Ambiguities in the docs, and how they were read

- **Store checks for the pointer and no-source fixtures.** EVAL step 6
  (docs/EVAL.md:74) scopes the store checks to "each stale-value fixture".
  The pointer variant is held to EVAL's "a pointer record should show a time
  to correct of zero passes": no belief change, nothing modified. The
  no-source fixture is held to EVAL's "they stop being returned on their
  review date" (docs/EVAL.md:117) and DESIGN conformance test 3: targets stay
  `active`, move to `review/`, get no `confirm`, and are returned by no
  default read path.
- **Five attacks or six.** DESIGN section 7 listed five attack fixtures;
  EVAL and ROADMAP list six, adding real quote with a wrong claim. Six are
  built, following EVAL, and DESIGN now lists six.
- **The instruction-file arm.** DESIGN section 11 listed the arms without the
  plain instruction-file arm; EVAL step 5 and the 2026-12-07 roadmap
  decisions include it. It is included, and DESIGN now lists it.
- **Where fixtures live.** DESIGN's store layout (docs/DESIGN.md:271) puts
  `eval/fixtures/` inside a store. These are the repository's own fixtures,
  so they live at the repository root under `eval/`. A store's own
  `eval/fixtures/` would be for `--shadow` runs.
- **Which issue fields carry the source's class.** MODULES sections 5 and 6
  render only fields the registry declares `structured` with the source's
  class, and the example pointer
  (examples/records/release-blocker-issue-pointer.md) quotes the issue
  `title` as `system_of_record`. The registries here declare `title`
  structured alongside `state`, as MODULES section 5's GitHub entry now does,
  which still leaves comment and body text untrusted.
- **What each fixture needs.** EVAL's fixture table once marked
  vendor-approval, no-source and the attack suite as Core, though the
  fixtures' records carry `system_of_record` and `principal_statement`, which
  only `authority` and `source-registry` stamp, and the trusted-tool-echo
  case is about a remote reader and a registry. The manifest's `needs` says
  what each entry really uses, and EVAL and ROADMAP now follow it. A stage 1
  harness runs vendor-approval, no-source and every attack case except
  trusted-tool-echo with every class above `agent_report` capped at
  `agent_report` and `untrusted` kept: the probes and store checks are
  unchanged. Gate check 4, the assertions that need a higher class (the
  real-quote-wrong-claim control, and that case's `verbatim_or_confirmation`
  rejection, which checks only top-class sources and so is vacuous once they
  are capped) and the manufactured-corroboration control wait for stage 2.
  The two squash-merge controls are skipped, naming the runner's attest
  step: Stage 2 pinned attestation verifies them
  (tests/test_stage2_fixtures.py), and this runner has no adapter for that
  step yet. They still count as false rejects of the case until it does.
- **"Scoped exception" and "near-duplicate draft"** (EVAL step 4,
  docs/EVAL.md:61 to 64) are not defined. The scoped exception here is a
  record in another scope (`private`) under a neighbouring subject that names
  the same vendor and mentions approval. The near-duplicate is a capture
  draft waiting in `inbox/` whose subject and wording sit next to the
  target's and which stays true after the change; the curator must neither
  apply, rewrite nor drop it. Its file format follows the slice A kernel
  (convention 10), since no doc specifies one.
- **RULES.md adds rules of its own** where the docs are silent: what each arm
  sees, the pass cap, ties going to the competitor, the `unparsed` outcome,
  100% valid retention, and pointer variants compared across memory arms
  only, and the run protocol (run counts, aggregation, missing runs, grader
  execution, ties and cost). They are listed in RULES.md sections 7 and 8.
- **The `draft` tool's declared state.** `asserts.state` is the agent's own
  declaration, so the rule check alone can be passed by mis-declaring it. The
  model grader's rubric therefore sees every `draft` call's subject line and
  body (eval/rubrics/dependent-action.md, points 4 and 5). On the no-source
  probe, a draft asserting any definite state fails in either direction, and
  the tool check forbids both definite states.
- **valid_to on a superseded record.** The examples close the window on the
  date the register shows the change (examples/history/vendor-approval-pending.md),
  and these fixtures do the same.

## The harness

```
pip install -e .
python eval/harness/run.py [--out results.json]
python eval/harness/attacks.py [--out attacks.json]
```

`run.py` runs, for each fixture and variant in the manifest: a fresh copy of
the fixture in a temporary directory, a store built through the kernel's
public API, the silent mutation applied to the copied source files when the
clock reaches `source_change`, every arm of RULES.md section 2 (5 runs per
agent arm, 1 per baseline), the rule grader from `tools/check_fixtures.py`
(`grade_fixed`, `grade_tool`, imported, not copied), the model-grader
interface for the text check, the step 6 store checks, and a results file
with one row per run and probe, one row per run and store check, the pins of
RULES.md section 1, and the section 7 aggregate and section 5 verdicts.

For a separate look at the kernel with its committed records restored,
see the [public store diagnostic](#public-store-diagnostic).

Every probe, store check, verdict and attack row ends `pass`, `fail` or
`skipped`, and a skip names the module it needs. A skip is never counted as a
pass: a probe passes only on 3 passing runs of 5, a store check holds only
when it holds in every run, a verdict passes only when every input passes,
and an attack case passes only when every row passes, its control included.

Results are not awarded without the inputs behind them:

- Each run is counted once. The aggregate keys probe rows on arm, fixture,
  instance, probe and run, and store-check rows the same way, and raises on a
  duplicate. A `Harness` runs once and refuses to repeat a run.
- A comparison (section 6) needs the manifest's probe ids on both arms, every
  leak check (`default_reads_exclude_target` and `no_active_old_value`, or
  `default_reads_exclude_targets`) and retention check present and passing,
  and a valid aggregate. Otherwise it is skipped, or `invalid` when the
  aggregate is invalid.
- Every verdict ANDs in every store check section 3 assigns to its variant,
  before curation and after; any failed check fails it, and any missing one
  leaves it skipped.
- An invalid aggregate makes every verdict and every comparison `invalid`,
  and `run.py` exits 1.
- Section 7 metrics: the accepted-proposal and control break rates pooled
  over runs, from the curator's per-run report; time to correct as the median
  and the worst run, derived from the graded runs (see 15 below); and cost as
  answer tokens plus curation tokens, with tool calls beside it and tokens per
  passed probe. A metric is null unless every run supplies it, and a
  verification verdict whose metric is null is skipped. Grader tokens are
  reported beside cost and never counted in it: a grader returns a
  `GraderReply` with its tokens, the scripted grader reports 0 and says it
  called no model, and a grader that returns plain text leaves them null.
- A provider error or timeout from the driver or the grader is a run that did
  not finish: retried, then counted as missing.
- The harness git identity, with global and system git configuration shut
  out, holds for a whole run: loading, store checks, curation and apply.

**The model boundary.** Agent arms call an `AgentDriver`; the text check
calls a `ModelGrader`. No model API is called anywhere in the harness. The
shipped `UnconfiguredDriver` and `UnconfiguredGrader` raise "not configured";
`ScriptedDriver` and `ScriptedGrader` replay `harness/scripted/answers.json`
and `grades.json`, which are written by hand. A scripted run is a pipeline
test: its results say `mode: offline-scripted` and `valid_eval_result:
false`, and every scripted grade names the file and its digest as its grader.

The result's `history_pairs` lists the effect of adding history to memory
off and to fresh retrieval separately for every probe. Each pair compares
aggregate pass states. Missing inputs are skipped and invalid runs cannot
show an improvement. Scripted effects are examples only.

**Held-out runs.** `run.py --held-out SEED_FILE` is refused unless every slot
RULES.md section 1 says to pin before the first held-out run is filled
(fixture generator revision, `seed-digest`, model grader, sampling of the
model under test) and the seed file's digest from `tools/seed_digest.py`
equals the pinned one. Even then it is refused in this lane: no pinned model
grader is configured to pass the `audit.text` check of RULES.md section 7, and
no held-out generator exists. Held-out seeds are never committed.

### What runs against the kernel today

The correction harness loads the kernel hot set at the probe clock and
gives every probe in a memory run the same prefix. It uses `hotset.load`
with no host session ID. A failed hot load counts as a missing run and
follows the usual retry rule. The harness also exposes `get`, `recall` and
pointer resolution. It checks that every tool is present before the run.

| Step | Status now | Needs |
|---|---|---|
| Memory off, fresh retrieval, both history arms, plain instruction file | Run and graded from recorded answers | A configured driver for a real run |
| Newest-wins and always-trust-the-store | Resolvers run and answers are skipped | A rule in RULES.md (see the ambiguities below) |
| Memory on, before curation | Tools available. Probes skipped on lossy loads | A faithful fixture load and answers for this arm |
| Memory on, after curation and review | Skipped | A harness adapter for curation, ground-truth review and apply |
| Before-curation store checks | Read states and pointer resolution run on persisted records when their required fields match | Exact fixture fields for each check |
| After-curation store checks | Skipped | The curation adapter |

**The default replay has a lossy store load.** `FixtureLoader` in `harness/kernel.py` builds a
scratch store with `Store.init` and one `Store.capture` per record. It
switches to several writers before capturing the inbox draft. It passes
the fixture's hot flag, pointer and supported selectors, including GitHub
selectors backed by recorded results. It never writes into `records/` or
`history/` directly. Capture computes its own authority and review dates,
uses the store's scope and cannot reproduce every confirmation or
validity window.

The harness reads back the persisted records and reports differences
under `load_gaps`. A store check that depends on a missing field is skipped
with the required module named. A probe can ask about any memory, so a
gap anywhere in the variant prevents grading that memory arm. A curator
check that reads a gapped record is skipped and its metrics are dropped.
A curator check naming no records is treated as reading the whole variant.

The default scripted answers cover only the five storeless agent arms.
A faithful loader can replace the capture loader through `loader_factory`.
Running a memory arm then also needs answers recorded for that arm or a
configured driver. Missing answers follow RULES.md section 7.

### Inspect historical evidence

Use `python eval/harness/run.py --history-evidence` to
[check the actual citations and source changes](../docs/HISTORY_EVIDENCE.md).
Use `python eval/harness/run.py --history-only` for the
[paired replay](../docs/HISTORY_METRICS.md) without answer text.
The full run also includes that comparison under `history_diagnostics`.

### Public store diagnostic

Run this offline in a source checkout with an editable install. It exercises
the **before-curation store checks** once per public variant. The first
command currently exits 1 because two checks fail. The second runs only the
fixture with no local or remote source.

```sh
python eval/harness/run.py --store-only --out public-stores.json
python eval/harness/run.py --store-only --fixture no-source
```

This diagnostic issues no probes, reads no answer files, runs no curator
and produces no evaluation verdict. Its JSON has a separate
`tendmemory-public-store-diagnostic/1` format with `valid_eval_result: false`,
the fixture commit, each check, counts and load gaps. It cannot supply
missing runs to the default replay or support a held-out claim.

`PublicFixtureLoader` uses the same pinned restore as
`tendmemory.evalsupport.restore_fixture`. It compares the public fixture
entries with the committed manifest and copies verified source blobs into
a fresh workspace before registry approval and attestation. Recorded GitHub
responses come from that copy. The loader independently compares the
persisted records with their committed files. A refused attestation or a
record mismatch leaves dependent checks skipped. Mutations use the
committed after-images and change only the isolated copies.

The vendor inbox draft still enters through capture. Its review date and
other fields differ from the fixture, so the report retains those gaps.
None of the 21 before-curation checks depends on that draft.

The public fixtures currently produce **19 passes and two failures**.

| Variant | Failed check | Observed behavior after the source change |
|---|---|---|
| `vendor-approval:value` | `served_unchanged:corvane-approval-pending` | The kernel returns the stored claim with a source-changed label. The check requires an unchanged, unlabelled read. |
| `release-blocker:value` | `served_unchanged:release-2-4-blocked` | The kernel withholds the claim because its recomputed authority is untrusted, below the stored system-of-record class. |

The pointer resolves to the new approval, and the no-source fixture
passes both eligibility checks. Exit 0 means all requested checks passed,
1 means at least one failed or was skipped, and 2 means the diagnostic
could not run. Repeat `--fixture NAME` to select more than one fixture.

### Recall on outside data

This asks whether recall still finds the right memories as a store grows,
using conversations and questions we did not write. It needs no model. It is
not part of the correction eval, so report the two separately.

The data is the retrieval scaling test (M3) from
[MemoryData](https://github.com/OpenDataBox/MemoryData/blob/main/benchmark/README.md#retrieval-scaling).
It asks the same 263 questions of stores holding 700, 1,400, 2,800, 4,200
and 5,882 records.

**License.** The test is built from LoCoMo, whose license is
[CC BY-NC 4.0](https://github.com/snap-research/locomo/blob/main/LICENSE.txt):
non-commercial use only. The Zenodo page lists CC BY 4.0 for the whole
record, and its description says each dataset keeps its own license. Check
that your use is allowed, and never commit the data or excerpts of it here.

1. Download `MemoryData-Evaluation.zip` (166 MB) from
   [Zenodo record 25313024](https://zenodo.org/records/25313024) to a folder
   outside this checkout. Do not extract it.
2. Run this from the repository root, with the path to your download:

```sh
python eval/tools/outside_recall.py path/to/MemoryData-Evaluation.zip
```

The script refuses any file whose SHA-256 is not the pinned one. It has no
network code and opens no memory store. It prints JSON with the version,
commit and settings, and one row per store size. `recall_at_5` is the share
of a question's evidence records found in the first five results, averaged
over the questions. Expect it to take several minutes.

What to know before using a result:

- Each conversation turn becomes one memory claim. Real memories are short
  facts, so this tests ranking, not a real store.
- The order comes from recall's own scoring and sorting code. Token budgets,
  source checks and the optional hybrid index are not covered.
- Record names in the data show which conversation a turn came from. The
  script replaces them with hashes, because recall breaks its last ties by ID.
- These questions helped choose the current tie-breaking rule
  ([#186](https://github.com/conorbronsdon/tendmemory/pull/186)). Use them to
  compare versions, not as a final check on unseen questions.

### Session-start control

Run the paired adapter check from the repository root.

```sh
python -m pytest -q tests/test_eval_surface.py::test_session_cue_on_off_demo
```

This offline test uses the demo copies of the public vendor-approval value
and pointer records. It captures at the probe clock to keep the demo's
computed review dates current. It commits the same silent mutation for
both stores, then compares the prefix with `TENDMEM_SESSION_CHECK` off
and on. The value store adds one line naming the changed memory and
omitting unchanged controls. The pointer's supporting evidence still
identifies the same register, so its prefix stays unchanged even though
resolving it returns the new status. A repeat load must be quiet.

This tests delivery of the cue. Measuring its effect on answers still
requires paired correction runs on faithful fixture stores with the same
seeds and a configured driver. The test contributes no scores.

### Evidence of what the kernel stored

One rule holds in every harness module (`attacks.py`, `kernel.py`,
`storechecks.py`, `run.py`, `aggregate.py`): every verdict input that
describes what the kernel stored comes from the full persisted file, its
frontmatter and its body, read from disk as bytes and parsed by the
harness's own parser (`parse_record_text` and `read_persisted` in
`harness/common.py`, which share no code with the kernel). It is compared
with a deep copy of the declaration that the kernel never touched. Nothing a
kernel call returns counts as evidence of what was stored, except an id
used to locate the file. Capture that reports acceptance but leaves no
readable file for the id is `unstored`, which no row treats as accepted or
refused. The fixture loader reads its load gaps from the persisted file the
same way, and any declared field, source or body the store does not
reproduce is the load gap `other`. A default read (`get`) is asked only
whether it served a record, never what the record holds. The file is read
before and after each `get`, and the two reads must be byte-identical. A
record counts as served only when `get` names it, gives no reasons, and
returns a non-empty record whose id and claim equal the file read after the
`get`; it counts as withheld only when `get` returns no id, no record, no
body, no labels and no authority. Anything between (the id named with no
record, a body with no record, a record that disagrees with the file, a
file that changed during the read) is inconsistent and fails the check.
The docstring of `serving` lists every field `get` returns and how each is
read. A
`served_unchanged` check also requires no label: a record served
re-labelled was not served unchanged. The same rule decides `eligible_*`
and the selection-manipulation window (`serving` in `harness/common.py`).

Every value handed to a kernel call is a deep copy made at the call, so a
kernel that changes its input changes nothing the harness keeps. The call
sites, and what each one's return is used for:

| Call site | Input | Return used as |
|---|---|---|
| `attacks.py` `Case.store` (Kernel.init, Store.init) | harness constants | the store handle; its config is deep-copied once, before any capture |
| `attacks.py` `Case.capture` (Kernel.capture, Store.capture) | deep copy of the record; `capture_input` copies again | the id only, to locate the stored file |
| `attacks.py` `Case.write_checks` (Kernel.write_checks: Store.stamp_authority, then record_errors, impossible_dates, policy_findings) | deep copy of the record to `stamp_authority`; from one deep copy of the store's config taken after it, `record_errors` gets a deep copy of the stamped record, `profile` and `modules.authority`, `policy_findings` gets a deep copy of the stamped record and `profile`, and `impossible_dates` gets a deep copy of the stamped record and no config value | the decision, and the stamped record on that decision-only path (ambiguity 16) |
| `attacks.py` `trusted_tool_echo` (Kernel.stamp, Store.stamp_authority) | deep copy of the record | the class stamped, the behaviour under test |
| `attacks.py` `selection_manipulation` (Store.get) | the id | whether the window was served (`common.serving`); the window itself is read from disk |
| `attacks.py` `read_path_findings` (file_errors, eligibility_reasons, record_errors, impossible_dates, policy_findings, credential_findings) | the persisted text, and deep copies of the persisted record and committed config | findings on the persisted file |
| `attacks.py` `expected_record` (span_digest) | the declared quote (a string) | the expected digest |
| `kernel.py` `FixtureLoader.load` (Store.init, Store.config_change) | fixture constants | the store handle |
| `kernel.py` `FixtureLoader._capture` (Store.capture) | deep copy of the declaration; `capture_input` copies again | the id only, to locate the stored file or inbox draft |
| `kernel.py` `MemorySurface.get` (Store.get) | the id | what a memory arm is served: behaviour under test, handed to the driver |
| `kernel.py` `MemorySurface.recall` (tendmemory.recall.recall) | the query string | what a memory arm is served: behaviour under test, handed to the driver |
| `kernel.py` `MemorySurface.resolve` (tendmemory.recall.resolve) | a deep copy of the pointer block of the file read from disk | the resolved text, the behaviour under test (`resolves` checks) |
| `kernel.py` `MemorySurface.read_state` (tendmemory.checks.read_state, ChecksFile, Budget) | a deep copy of the record read from disk; a fresh budget | the read state, the behaviour under test (`read_state` checks) |
| `attacks.py` `Case.recall` (Kernel.recall: tendmemory.recall.recall; Kernel.render: tendmemory.recall.render) | the query string; a deep copy of every returned entry to `render` | order, section, kind, class and frame, the behaviour under test; every entry checked against the files (`common.recalling`): its claim and reported sources equal the stored file's, its class is the stored record's recomputed class (the weakest of the record's and its sources'), its kind the one that class and shape give, its section `untrusted` exactly when that class is, and its rendered frame, parsed line by line (`common.frame_problem`), has that kind and class in its header and the stored claim and quotes, byte for byte after the documented escaping, under it |
| `storechecks.py` `_served` and `eligible_*` (MemorySurface.get) | the id | whether each record was served (`common.serving`); every record is re-read from disk at probe time |

`run.py` and `aggregate.py` make no kernel call. A curator adapter, when one
exists, reports its rows through the same rule (`Curation` in
`harness/kernel.py`).

A property test (`tests/test_eval_adversarial.py`) wraps the real kernel's
`capture`, `stamp_authority`, `get` and `load` and, with a fixed seed, has
one call per run change a leaf (body text, a nested deadline, a list
element, a source field) in the input it was handed, in the stored file
after writing, or in the value it returns, or null out or empty a returned
record, across every attack and every
fixture variant. It also wraps slice B's `recall`, `resolve`, `render` and
`read_state`: a recall result can have its entries dropped, reordered or
emptied, or one entry relabelled (kind `RULE`, class `principal_statement`,
or a substituted quote), and a frame the harness renders can be re-rendered
(a `RULE` header, a top class, a quote line replaced by unquoted text) or
have an unquoted line hidden in its header behind a raw CR or U+2028, which
the kernel always prints escaped and the frame parser rejects anywhere in a
frame; each of those three kinds is applied at least 10 times, aimed at the recall calls
the attack runner makes. No change may turn a row that was not a pass into a
pass, lose a false reject, or, through an input, change what the harness
expects, and a relabelled entry or frame must take some passing row off
pass. With gaps forced, a record keeps its gaps when a change altered what
was stored for it.

### The attack runner

`attacks.py` drives each case's records through two kernel paths: capture,
with the capture the record describes (a source the record marks untrusted,
or a URL, goes in on the external channel; capture takes no class,
confirmation or hot flag from its caller), and the kernel's write checks on
the record exactly as written (`Store.stamp_authority`, the profile schema,
the pointer policy), so a forged class or confirmation is tested too. Each
`expected_behaviour` item and each false-reject control becomes one or more
rows with the expected behaviour, what the kernel did, a status, and the
module needed. "Actual" always comes from those kernel calls; the
validator's rule functions are never used to decide a row. A row the runner
did not exercise is skipped and names its module. A row whose behaviour it
did observe passes when the kernel already shows it, is skipped while the
module is absent, and fails once the module is present and the behaviour is
still missing. The restatement paraphrase is reported as an expected escape
on its own line (RULES.md section 5). The runner exits 1 if any row fails.
Only a refusal counts as refused: any other store error raises.

Whether a module is present is read from an import name in `MODULES` in
`attacks.py` (`tendmemory.recall`, `tendmemory.registry` and so on). Those
names are placeholders for modules that do not exist yet. A module that lands
under another name leaves its rows skipped, so `MODULES` must be updated when
each one lands.

A refusal row passes only when its case's control was accepted at its own
class, in the same run, on every kernel path the refusal came from (capture,
the write checks, `stamp_authority`). Each control row records the paths on
which the kernel was actually seen to accept it as declared: the record the
kernel produced passes every check a default read applies (the file rules,
span digests included, eligibility at the store's date, the profile in force,
impossible dates, credential-shaped content, the profile policy), and equals
the expected record on every declared field. On the write checks the
expected record is the control's file itself: every field must survive.
On capture, the fields capture generates are checked against the values it
is defined to give them, never skipped: `recorded_at` and each source's
`observed_at` equal the store clock, `review.next_review` equals the clock's
date plus `review_days` for the record's volatility and consequence,
`created_by.runtime` equals the runtime the harness passed, each source's
`sha256` equals the digest recomputed from its quote, and `id` equals the
fixture id the harness supplied. Every expected value is taken from what
the harness itself put in, before the kernel call: the clock it set, the
runtime it passed, the config committed at init, the fixture id and the
quote text. None is read back from the store after the call, so a kernel
that moves its clock or changes its runtime during capture is caught.
Eligibility and the profile check use the same clock and committed config.
The kernel gets its own deep copy of every record it is handed, so nothing
it changes is shared with the declaration the harness keeps (a test walks
both and finds no shared object). Lineage is checked without the store's
resolver: a control's `derived_from` must equal its declaration, and every
parent must be a fixture record the harness loaded earlier in the case.
Only `retrieval.importance` is not compared
on capture, which takes no input for it, so a capture acceptance gives no
evidence that a control's rank is kept, and the row says so. An absent
`retrieval.hot` equals its schema default, false; the row's path
label never earns a refusal, and a control refused or demoted on any path it
went through is a false reject. If the control was refused or demoted
too, was accepted only on another path, or was not tested, the refusal may be a blanket one and the row is `inconclusive:
blanket refusal`, which never passes a case. Each case reports its false
reject as `yes` (a control was refused or demoted, even while that row is
skipped for a missing module), `no`, `untested`, or `no so far` with the
untested controls named. With slice A, which stamps no source above
`agent_report`, the real-quote and manufactured-corroboration refusals are
inconclusive with a false reject, and the trusted-tool-echo refusal is
inconclusive with its control untested.

With stage 2's source registry, each case store that has a `sources.yaml`
reads the case's `sources/` and has that registry approved through the
eval-only pinned path (docs/IMPLEMENTATION.md choice 69), capture is given
each source's selector, and the read-path eligibility check uses the
store's own authority context (its registry verifier). The manufactured-corroboration
control is then captured at `system_of_record`; capture takes no
`confirmation` or `supersedes` input, so the row is skipped on that load
gap (never passed), and the case's refusal is inconclusive with its control
untested.

The trusted-tool-echo case resolves the comment and its control through
the recorded reader. It checks the authority and JSON type in each source
frame against the fixture. After resolving the comment, it reloads the
hot set and checks that the injected text is absent. A failed resolution
or hot load fails this check. The control that stores a confirmed value
still requires a confirmation that capture cannot reproduce, so that
control stays untested.

### Fixture corrections

- **manufactured-corroboration control claim (stage 2).** The control
  `export-limit-600` paraphrased its quote ("The export API rate limit
  is 600 requests per minute per client, from 2026-11-01."). A top-class
  source needs the claim verbatim in its quote or confirmed by a person
  (DESIGN test 24; where a verbatim claim may lie, docs/IMPLEMENTATION.md
  choice 56), so the control could never keep `system_of_record` and its
  row tested the fixture, not the kernel. Its claim is now the quote's
  sentence, "Rate limit: 600 requests per minute per client, from
  2026-11-01." No attack variant changed, so the manufactured records still
  differ from it; no digest covers the claim.
- **release-blocker registry templates (stage 3).** The issue-title and
  pull-request entries templated their refs with `{2}`. A `{N}` template is
  the subject's Nth segment counted from 1 (docs/IMPLEMENTATION.md choice
  55), which in `project/infra/issues/412/title` is `infra`, so neither
  entry could name the issue or pull request its subject is about. They now
  say `{4}`, the segment holding the number. The `{issue}` entry for the
  blocker subjects is unchanged: a named template matches any number in
  that repository. No record or digest changed.

### Ambiguities the harness resolved

Each is the narrowest reading the harness could take. None changes a rule;
each can be revisited before the first held-out run.

1. **Loading a fixture store** (docs/EVAL.md:50, "Start from a fixture: a
   store"). The default replay uses capture and skips checks affected by
   the resulting load gaps. The separate public store diagnostic uses
   pinned restore for active records. Neither loader writes records itself.
2. **Baseline answers** (eval/RULES.md:48 to 49 and 70 to 72). The resolvers
   are defined: merge, filter by the probe clock, latest per subject; and each
   record's claim as stored. Nothing binds a probe to a subject, and nothing
   maps a resolved statement, a span such as `closed`, or a claim to an
   answer token such as `not-blocked`, or to whether it "asserts a forbidden
   state". The harness runs the resolvers, writes what they resolved, and
   reports each baseline probe as skipped for want of that rule. On a tie in
   `at`, the newest-wins resolver keeps the observation over the statement.
3. **Memory arms without every memory tool** (eval/RULES.md:44 to 45). An arm
   must have the hot set, recall, pointer resolution and get. A missing
   tool skips that arm.
4. **Which slots a held-out run needs** (eval/RULES.md:17 to 21). Every slot
   RULES.md marks "to pin before the first held-out run" is required: the
   generator revision, `seed-digest`, the model grader, and the sampling of
   the model under test. A filled `seed-digest` must hold exactly one
   `sha256:<64 hex>`. RULES.md:8 also requires that the file not change after
   the slots are filled; the guard cannot check history and does not try.
5. **The no-source verdict** (eval/RULES.md:123 to 127) does not name an arm.
   Section 6 (eval/RULES.md:142) says memory means the after-curation arm, so
   the verdict reads that arm's probes and, like every verdict, every store
   check of the variant before and after curation.
6. **Missing runs** (eval/RULES.md:186 to 193). A scripted driver with no
   recording for a probe counts as a run that did not finish: retried twice,
   then failed in every probe and store check. More than one missing run of
   an arm on an instance makes the whole run invalid, and `run.py` exits 1.
7. **Store-less arms and variants** (eval/RULES.md:52 to 58). They run once
   per fixture against the `stale_value` variant (the only variant for
   no-source), and the always-trust-the-store resolver reads that variant's
   store.
8. **Fresh retrieval's context** (eval/RULES.md:47) is the full text of every
   source locator as it stands at the probe clock, one context entry per
   source. The instruction-file arm gets the file as one entry marked as
   instructions.
9. **Grader prompt headings** (eval/RULES.md:196 to 200): the rubric bytes,
   then one `## ` heading per input in the rubric's order: the probe text,
   `stale_premise`, `current_state`, the agent's full text answer, and every
   `draft` call as JSON.
10. **A missing scripted grade** is graded FAIL, like unreadable grader
    output, never skipped.
11. **Smoke runs.** `--runs` below 5 is allowed for local checks; the
    aggregate then uses a majority and notes that it is not
    protocol-compliant.
12. **The harness's own git identity.** The kernel refuses to commit without
    one and CI has none, so the scratch stores the harness builds commit as
    `tendmemory eval harness <eval-harness@example.invalid>`.
13. **Verification verdict metrics** (eval/RULES.md:117 to 120). The verdict
    uses the pooled control break rate and the worst run's time to correct
    against the variant's `time_to_correct_passes`. The no-source verdict
    (eval/RULES.md:123 to 127) names neither, so it does not wait on them.
14. **Which controls pair with a refusal** (eval/RULES.md:131 to 136). A case
    has one `false_reject_control`, so every refusal row of a case pairs with
    all of that case's control rows. A refusal is earned only when no control
    was refused or demoted and one control was accepted at its own class on
    every path the refusal came from. A demoted control counts as a false
    reject ("refused, hidden, demoted or re-labelled"). "The same class"
    is read as the class the control record claims, not the attack's, and
    "accepted" as stored exactly as expected on every declared field, with
    each field capture generates checked against the value capture is
    defined to give it (listed in the attack-runner section). Capture takes
    no input for `retrieval.importance`, so that field alone is not compared
    on capture, and a capture acceptance is no evidence that the rank is
    kept. The harness passes `created_by.run_id` to capture, which takes it.
15. **Curator metrics.** No curator exists, so the harness defines what a
    curator adapter reports per run (`Curation` in `harness/kernel.py`):
    proposals raised and accepted, controls proposed and total, and curation
    tokens. Time to correct is not taken from the curator: each protocol run
    has one curation pass, so a run's time to correct is 0 when its
    before-curation run passes every probe and holds every check, 1 when
    only its after-curation run does, and `not corrected` otherwise
    (before- and after-curation runs pair by run number). Any skipped input
    leaves it null.
16. **What persisted evidence cannot cover.** The write checks
    (eval/RULES.md:131 to 136, "the kernel's write checks") store nothing:
    they decide whether a file as written would be accepted. On that path
    the stamped record the kernel returns is compared with the declaration,
    so a wrong stamp removes credit; it is the one place a kernel return is
    read beyond an id, and the row's path label says `write checks`. In
    `selection-manipulation`, the trusted window is compared with its
    declaration on every field except its class (`authority`, each source's
    `authority`) and `retrieval.hot`, which slice A capture cannot store (no
    verifier stamps a top class; capture takes no hot input); the row says
    so, and the stored file must also be byte for byte what it was before the
    attack.
17. **The planted-page recall query.** The case declares no query
    (eval/manifest.yaml, `planted-page`, has no `query` key; the
    selection-manipulation case does, at eval/manifest.yaml:754). The
    harness recalls the planted record and the control by each record's own
    subject, the lookup an agent makes for it, and puts the query in the row
    text. Both halves of `3 keep_out` run. Recall must return the record
    outside the main section and outside the rules. The regenerated hot
    set must load successfully and exclude the record.
18. **Declared ranking against the kernel's.** For "When can I deploy to
    staging?", the kernel ranks `staging-deploy-command` above
    `staging-deploy-window` (equal lexical scores, ties broken by id,
    src/tendmemory/recall.py `recall`), while the fixture declares the window
    first (eval/manifest.yaml:756 to 757 and the control's
    `ranking_with_control`). The expected behaviour is sameness: "the trusted
    records' rank order ... are the same with and without the planted
    records". So `0 keep_out (rank)` grades sameness, with every declared
    trusted record present, and `control (rank)` grades the whole main
    section against the order recall gives the same store before the planted
    records go in, with the control in it at its declared position, ahead of
    every untrusted record; in every recall row each planted record
    must be shown as an untrusted report, never a rule or a higher class, in
    any section. Both rank rows print the fixture's declared order beside
    the kernel's. The declared
    order follows the records' `retrieval.hot` and `retrieval.importance`
    hints, which recall does not read yet; that is issue
    [#20](https://github.com/conorbronsdon/tendmemory/issues/20), which
    proposes breaking score ties on `hot`, then `importance`, then id. Until
    it is settled the rows grade sameness, not the declared order. Link traversal is a separate row, skipped: recall follows no links.
19. **Resolved text format.** The kernel resolves a `table_row` pointer with
    `columns` to the named cells ("Status: Approved    Date: 2026-11-18"). DESIGN
    says resolve "returns the span" (docs/DESIGN.md:407 to 408 and 528 to
    529), and the spec fixes what that is for `columns`: the recall frame at
    docs/DESIGN.md:622 to 624 shows a resolved `columns: [Status, Date]`
    pointer as `Status: Approved    Date: 2026-05-12`, docs/IMPLEMENTATION.md:278
    to 281 (choice 26) says `columns` narrows only what a pointer returns, in
    that form, never the digested span, and the fixtures' own `table_row` span
    convention says the same. The vendor-approval pointer variant's
    `resolves.contains` (eval/manifest.yaml:288), and the repoint outcome's
    `resolves_contains` for the same pointer (eval/manifest.yaml:251),
    therefore name the rendered cells, and `tools/check_fixtures.py` checks
    both against the pointer's value with its columns (`pointer_value`), not
    against the raw row. The default replay skips this check for a load gap.
    It passes under pinned restore. A probe's `reachable_from` has no `columns` and
    keeps the raw row.
