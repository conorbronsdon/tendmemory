# SQLite proposal merge experiment

The [offline probe](../ci/sqlite_proposals.py) exercises a subset of
[storage contract test 4](DESIGN.md#9-storage-contract) on disposable
synthetic data. It has no store argument, user records or runtime adapter.
It uses only the Python standard library. Run from the checkout with

```sh
python ci/sqlite_proposals.py
pytest -q tests/test_sqlite_proposals.py
```

The command writes a temporary SQLite database so separate connections
can compete for a real write transaction. It closes all connections and
discards the directory on exit. The JSON report contains pass flags and
a failure count. A failed check exits nonzero. The report always marks
`team_backend_tested` false.

## What the experiment measures

1. Stage two alternatives for the same synthetic vendor. Each proposal
   binds its ID and target to a base revision, base digest and candidate
   digest. Staging leaves current rows and receipts unchanged. A review
   digest covers that proposal and the fixed fixture reviewer.
2. Submit the other proposal's review. The reviewed payload must match
   before any update. Next, inject a receipt insertion error after the
   record update. An independent observer must see the original revision
   and no receipt after rollback.
3. Release two writers together on separate connections. Each obtains
   `BEGIN IMMEDIATE`, reloads the proposal and checks for a previous
   receipt. The update must match both base revision and digest. Whichever
   writer commits first advances one revision and inserts one receipt
   in the same transaction. The second sees a stale base. The unrelated
   control stays unchanged.
4. Retry the winner. The unique proposal key on the receipt and the replay
   check prevent a second application. Compare the receipt with the
   original confirmation and recompute the proposal digest. The tests
   also race two identical submissions, alter a staged payload, change
   the recorded reviewer and restore the original content after an
   intervening revision.

## Boundary for the team backend

The reviewer is a constant assigned by the experiment. No caller supplies
an identity, and no person or service is authenticated. The digest checks
consistency with the supplied review. It cannot establish provenance when
someone controls the database and the confirmation. The probe represents
one update per proposal with synthetic versions. It makes no eligibility,
source freshness or authority decisions.

For the [team backend](MODULES.md#16-db-backend), bind the review to a
server-resolved person and enforce policy and schema on every write path.
Keep the kernel's [review and apply checks](../src/tendmemory/review.py),
including fresh evidence and authority checks. Exercise real proposal
branches, record changes, lineage and receipt writes together. Require
separate revocation and identity tests 19 and 22 before relying on shared
approvals.
