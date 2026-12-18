# SQLite restore experiment

The [restore probe](../ci/sqlite_restore.py) checks whether synthetic
record versions, proposals and review receipts survive a trip through
canonical JSON into an empty SQLite database. It creates two temporary
databases, uses only the Python standard library and accepts no store or
bundle path. From the checkout, run

```sh
python ci/sqlite_restore.py
pytest -q tests/test_sqlite_restore.py
```

The command reports pass flags and a failure count. Failed checks exit
nonzero. The report keeps `team_backend_tested` false.

## Snapshot and restore

One read transaction exports the three tables in primary key order.
The fixture starts with a pending vendor and an unchanged control. Two
accepted proposals advance the vendor to revision two. An alternative
proposal against revision zero remains unmerged. Only digests represent
the synthetic contents.

| Table | Fields in row order |
| --- | --- |
| `records` | ID, revision, content digest |
| `proposals` | ID, target ID, base revision, base digest, candidate digest |
| `receipts` | Proposal ID, reviewer, reviewed digest |

The restoring caller supplies the expected snapshot digest separately.
Before writing, the probe checks that digest, the format, row shapes and
unique keys. It requires the fixture reviewer and recomputes each receipt
digest over the reviewer and the full proposal. Starting from the known
fixture digests, it reconstructs every accepted revision and verifies
the final records. Each proposal, including an unmerged one, must name
a base revision and digest that existed.

Restore takes a SQLite writer lock before checking that every table is
empty. It inserts all rows in one transaction, reads them back and
compares the canonical bytes before committing. The rehearsal interrupts
the second receipt insert, checks the empty destination from a separate
connection, retries the restore and verifies that another restore cannot
overwrite it. The tests also change the reviewer and recompute the
receipt, break the chain, alter the control and introduce a change after
insertion but before commit.

## What remains for 0.5

The fixed reviewer and known initial digests are fixture assumptions.
These checks measure consistency. A checksum supplies no proof of who
approved the changes or exported the snapshot. No signer, identity
provider, user content or access decisions participate.

The [storage contract](DESIGN.md#9-storage-contract) still requires
server-attributed approvals and a database export that can be opened by
the [file restore path](../src/tendmemory/restore.py). Exercise that path
with real record schemas, confirmation and evidence checks, audience
restrictions and sensitive stubs. Verify a signed export against its
intended identity before relying on the [team release gate](ROADMAP.md#05-teams).
