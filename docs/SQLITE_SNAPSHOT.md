# Experimental SQLite reads

The [snapshot probe](../ci/sqlite_snapshot.py) tests the first read boundary
in the [team storage plan](ROADMAP.md#05-teams). The file
kernel decides eligibility. SQLite holds the resulting metadata for one
experiment. No profile, SDK or runtime configuration selects SQLite.

## Run the comparison

From the checkout with Git and the project installed, run

```sh
python ci/sqlite_snapshot.py
pytest -q tests/test_sqlite_snapshot.py
```

The command generates disposable value and pointer stores from the packaged
vendor demo. It accepts no store location. It compares exact ID lookups,
misses and three subject paths against the file kernel. The JSON report
contains only the format, input backend, team backend flag and check and
failure counts. A failed comparison exits nonzero.

## Read boundary

1. Call `snapshot(store)` as a context manager. Inside a transaction,
   [the store](../src/tendmemory/store.py) judges files once with
   `include_sensitive=False`. Only eligible non-sensitive records enter the
   projection. An unreadable file, duplicate ID or restore epoch change
   during loading aborts publication and rolls back the transaction.
2. SQLite uses a private `:memory:` connection and requests memory for
   temporary work. The table holds IDs, subjects, modes, effective authority,
   eligibility labels, record digests and sort keys. Claims, bodies, quotes,
   sources and sidecar content stay out of the table. Even metadata may be
   private. The command exercises synthetic stores only.
3. After commit, the connection switches to query-only mode. `get(id)`
   returns metadata for an exact eligible ID or `None`. It does not follow
   supersession chains. `browse(subject)` returns IDs for the path and its
   descendants. Both queries bind their inputs as parameters.
   [Recall](../src/tendmemory/recall.py) supplies subject normalization and
   retrieval hints. SQL orders untrusted records last, then applies the
   down-weight flag, hot preference, descending importance and ID within
   each trust group. The comparison uses ordinary subtree browsing without
   token truncation.
4. Closing the context closes the connection. The projection stays fixed
   until then. Rebuild it for the next comparison to observe expiry or
   withdrawal. The transaction protects the projection build. It cannot
   turn concurrent edits to separate files into an atomic file-store read.

## Remaining 0.5 work

This experiment exercises a metadata projection only. It cannot establish
current evidence, authenticate a reader, enforce revocation on the next
query or approve a change. The report keeps `team_backend_tested` false.
Compare source changes with [the vendor rehearsal](STARTUP_PAIR.md),
then exercise a real service through its own write and read paths. Require
the [full storage contract](DESIGN.md#9-storage-contract), including
server-resolved identity, per-reader eligibility, atomic apply and a
portable restore, before relying on team storage.
