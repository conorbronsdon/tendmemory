# From a local pilot to a team store

The [roadmap](ROADMAP.md) defines the release gates. This map gives the
implementation order and the evidence to collect at each handoff.
An individual feature can land before its target release. Passing a
rehearsal does not qualify a release.

## One reminder, three questions

| Question | Read path | What the caller can conclude |
| --- | --- | --- |
| What did the user originally say? | Explicit file and session → [turns](TURNS.md) → exact eligible quote with a turn citation | Historical wording. No permission to act. |
| What did we maintain? | CLI or SDK → store eligibility → ranked recall → frame with read state and authority | A stored claim can be stale. Investigate the source and any open flags. |
| Is the reminder warranted now? | Recheck the selected source or resolve a pointer → inspect current status and source authority → apply the caller's action policy | A current approval makes a pending reminder unnecessary. Missing evidence requires a question or abstention. |

Keep three writes separate. Capture records evidence. Curators propose a
change. A reviewer decides and apply checks the decision against the
current record. A successful source read alone cannot rewrite a claim or
authorize an external action.

## Delivery order

| Workstream | Entry point and remaining work | Evidence for the next step |
| --- | --- | --- |
| Individual pilot | Connect installation, source verification by ID and by query, and [review](REVIEW.md). Keep ordinary recall available for inspecting stale claims. | Rehearse a changed row, a missing row, a restored row and an unrelated control on a packaged install. Confirm that a partial result cannot silently trigger an action. |
| History | [Cited turns](TURNS.md) cover eligible exact quotes. Before searching uncited turns, add explicit session grants, revocation and per-turn deletion handling to the runtime adapter. | Revoke a session during a read. Withdraw a turn that appears in multiple logs. Confirm no result, count, index entry or receipt reveals it. Keep broad search disabled until those cases pass. |
| Measurement | Use [evidence checks](HISTORY_EVIDENCE.md) and [paired metrics](HISTORY_METRICS.md) first. Reconcile the [public store diagnostic](../eval/README.md#public-store-diagnostic) with intended stale-read behavior. Preserve existing failures while the rules are under review. | Pin a live driver and grader. Reproduce fixture authority, inbox state and human decisions before comparing memory before and after curation. Report wrong answers, abstentions, source reads, cost and missing runs. |
| Repeated mistakes | Add positive and negative cases before enabling pattern and lineage curators. Feed recurring corrections into proposals with citations. Reuse the existing gate, review and apply path. | A repeated correction proposes one change. An unchanged control proposes none. A changed parent flags the dependent. Replaying a rejected suggestion must respect the rejection. |
| Scale and rollout | Run [scale checks](SCALE.md) against the release candidate. Measure optional indexing and startup cues separately. Keep expanded readers and paid ranking opt-in. | Publish the benchmark method, observed budgets and paired outcomes. Triage pilot regressions into compatible 0.4.x patches. |
| Teams | Start [backend parity](BACKEND_PARITY.md) alongside the pilot. Preserve store eligibility and read states while separating persistence. Decide database and server identity together before implementing shared approvals. | Repeat the file scenarios against the database plus access revocation, concurrent review, atomic receipts, erase and export to file restore. Only then test signed exports. |

## From evidence to a reviewed change

1. Use [project suggestions](SELECTOR_HINTS.md) to find the definition
   that belongs to the project. Check the proposed selector and capture
   it explicitly. A matching name in another project is not evidence.
2. Before sending the reminder, use `get --fresh` or `recall --fresh`.
   Withhold the reminder when evidence has changed or cannot be checked.
   Read the current source to find out what changed.
3. Use [interval advice](INTERVALS.md) to see which groups of values
   changed. A person can choose a shorter schedule or replace a value
   with a pointer. A group count cannot justify editing a particular claim.
4. Keep the old decision and apply result in [review history](REVIEW.md).
   Test a rejected replacement and a failed apply before moving this
   workflow into shared storage.

For teams, first replay the [restore experiment](SQLITE_RESTORE.md) with
identity supplied by the server. Bind the reviewer, proposal digest and
base revision in one transaction. Revoke a reviewer between proposal and
commit and verify that neither the record nor a receipt changes. Restore
into an empty store, compare eligible reads under both identities, then
exercise the same cases through file export and restore. The current
experiment covers synthetic identities and SQLite snapshots only.

## Release decisions

- **0.4.x** prioritizes the individual workflow. Ship verified improvements
  as they land. Select the next patch from observed pilot failures.
- **0.5** exercises the proposed long-term interfaces and team workflows.
  Record upgrade, rollback, compatibility and unresolved feedback in a
  candidate-specific [evidence packet](RELEASE.md).
- **1.0** needs the external pilot window in the roadmap, including team
  use, feedback disposition and a usage-informed review. Preserve release
  evidence separately from local histories. A scripted recording, an
  internal trial and an outside participant each answer different questions.
