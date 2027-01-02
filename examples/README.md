# Examples

Every file here is synthetic.
[`conformance/check.py`](../conformance/check.py) checks each record against
[`docs/record-schema.json`](../docs/record-schema.json) under the profile
named below.

| File | Shows | Profile |
|---|---|---|
| [`minimal-profile/records/fast-test-command.md`](minimal-profile/records/fast-test-command.md) | A six-field capture with kernel defaults. Expiry and review, no verification. | minimal |
| [`records/vendor-approval-status-pointer.md`](records/vendor-approval-status-pointer.md) | A fast-changing status as a pointer to a file, with a table-row selector | standard |
| [`records/release-blocker-issue-pointer.md`](records/release-blocker-issue-pointer.md) | A pointer to a GitHub issue through a registered reader | standard |
| [`history/vendor-approval-pending.md`](history/vendor-approval-pending.md) | A superseded fact with a validity window | standard |
| [`history/ci-runner-migration-retracted.md`](history/ci-runner-migration-retracted.md) | A retracted claim that was never true | standard |
| [`records/cross-family-code-review.md`](records/cross-family-code-review.md) | A standing rule, confirmed by the owner | standard |
| [`records/export-api-rate-limit-reported.md`](records/export-api-rate-limit-reported.md) | A claim from an untrusted source, with an expiry date | standard |
| [`records/billing-event-sourcing-declined.md`](records/billing-event-sourcing-declined.md) | A team-scoped decision with explicit readers | strict |
| [`records/queue-batch-mode-rejected.md`](records/queue-batch-mode-rejected.md) | An approach that was tried and rejected, tied to the version it failed on | standard |
| [`records/staging-deploy-command.md`](records/staging-deploy-command.md) | A value record with `depends_on` assumptions | standard |
| [`records/s-7k2m9x4q1d8f.md`](records/s-7k2m9x4q1d8f.md) | A sensitive record: the stub that lives in git | standard |
| [`sidecar/s-7k2m9x4q1d8f.json`](sidecar/s-7k2m9x4q1d8f.json) | The same record's sidecar entry, shown before encryption | sidecar schema |

Every record here validates against the schema. The writer rules in
[`docs/SPEC.md`](../docs/SPEC.md) go further, and the examples meet them to
different degrees:

- A span digest on a source with a quote and no selector is computed from
  that quote, under the normalization in SPEC section 2, and
  `conformance/check.py` recomputes it. Three records carry one: the retracted migration claim, the
  rate-limit report, and the billing decision.
- A span digest on a source with a selector covers text in a file that is
  not in this repository. Those digests, and the keyed digest on the
  sensitive stub, are illustrative. They have the right form and cannot be
  recomputed here.

The sidecar entry is shown as plain JSON so it can be read. In a real store it
is an encrypted file under `.sidecar/`, which git never tracks. The stub has an
opaque id, an empty body, and no subject, claim, source locator, or quote. Erasing the record
deletes the entry and destroys its key. The stub stays, marked `erased`.
