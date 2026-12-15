# Storage parity for 0.5

The [storage contract](DESIGN.md#9-storage-contract) describes behavior
that both storage engines must preserve. Today's Python client
[opens a file store on each operation](../src/tendmemory/sdk.py).
[Reader inheritance](../src/tendmemory/access.py) can compute a declared
audience on files. It cannot establish who is making a request. The
[team release criteria](ROADMAP.md#05-teams) require an authenticated
database service, attributable approvals and a portable restore.

## Rehearse a change outside memory

With Git and the project installed, run from the repository root

```sh
python ci/backend_parity.py
pytest -q tests/test_backend_parity.py
```

The [offline runner](../ci/backend_parity.py) creates two temporary file
stores from the packaged vendor demo and one temporary Git source. One
store holds the saved value and two unrelated controls. The other holds a
pointer to the same vendor. Separate stores preserve the single active
record per subject rule. No approval or personal store is needed.

The JSON report gives a case name, design test number and pass flag for
each check. A failed check exits nonzero. The report always identifies the
file backend and sets `database_tested` to false. These are selected
subcases, so a passing run cannot establish full conformance.

| DESIGN test | What the rehearsal observes |
|---|---|
| 12 | Missing and duplicate vendor rows leave the pointer unreadable. The other two vendors still verify. |
| 23 | An unchecked value differs from a previous comparison with no reads left. A changed value stays labelled in ordinary recall. The three stored digests stay fixed. |
| 24 | A source commit edits one row. Impact leaves the prior comparison intact. Impact and check identify only the affected record. |
| 25 | The live row goes from Pending to Approved and recovers after ambiguity. Source content retains its untrusted class. |

To exercise a second backend, seed the same two stores at the same clock
through its write path. Supply SDK-compatible clients to
`exercise(values, pointers, approve, replace_register)`. Both clients use
`get`. The value client also supplies `recall`, `impact` and `check`.
`approve()` commits the demo mutation to the independent source repository.
`replace_register(text)` replaces its working copy without editing any
memory. Run the same assertions against each backend, fail on any false
row and report which backend actually ran. Keep an absent database run
visible as missing evidence.

## Implementation order

1. **Separate persistence from eligibility.** Extract the reads behind
   [Store.iter_eligible](../src/tendmemory/store.py) and
   [history](../src/tendmemory/history.py) into snapshot operations.
   Preserve the kernel's eligibility rules, valid time and belief time.
   Scope the database snapshot to a server-resolved principal before
   ranking, counting, resolving links or generating summaries. Run the
   vendor rehearsal with the same source reader against both snapshots.
2. **Enforce audience boundaries.** Keep access inheritance enabled in the
   database. Intersect parent audiences on writes and recheck membership
   on each query. Test a revoked reader, an unrelated allowed reader and
   descendants across configuration changes (18 and 19). Include history,
   hot loads, derived data and exports.
3. **Preserve the review boundary.** Stage proposals as immutable branch
   revisions. Bind the person's decision to the reviewed payload and base
   revision. At merge, repeat the [gate](../src/tendmemory/gate.py) and
   [apply checks](../src/tendmemory/review.py) inside the write operation.
   Commit record changes and the server-attributed receipt atomically.
   Test competing merges, stale evidence and direct writes that bypass a
   client. Enforce record and subject schemas and writer policy at the
   storage boundary (4, 17 and 22).
4. **Exercise removal and portability.** Delete sensitive content,
   descendants and index entries in the same transaction, with backup
   retention stated on the receipt (6 and 7). Produce the open
   [export layout](../src/tendmemory/export.py) and run a clean
   [file restore](../src/tendmemory/restore.py) with narrower and wider
   audiences (20). Introduce signed exports after server identity exists.
5. **Run the full matrix.** Validate records written by the service using
   the conformance suite. Run all applicable DESIGN tests on both
   backends, including 19 and 22 on the database and the Git-specific
   scrub test 21 on files. Collect separate [release evidence](RELEASE.md)
   from real team use before making a compatibility commitment.

Database selection and the deployment identity provider remain open.
The [backend requirements](MODULES.md#16-db-backend) apply to either
choice. A local Git author cannot substitute for an authenticated reviewer.
