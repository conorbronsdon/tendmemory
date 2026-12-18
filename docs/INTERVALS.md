# Review interval suggestions

Use the cost ledger's advisory report to find review schedules worth
revisiting. The report reads local evidence now. It leaves settings,
review dates, comparison caches, proposals and receipts alone.

```sh
tendmem budget --intervals
tendmem budget --intervals --json
```

The Python API returns the same report as the JSON command.

```python
from tendmemory import intervals
from tendmemory.store import Store

report = intervals.suggest(Store("path/to/store"))
```

Each group shares a volatility and consequence. For example, a slow,
high-consequence value uses 30 days by default. If a selected span changed,
the report suggests considering the fast schedule for that consequence
(7 days by default). It also suggests considering a pointer for the
changing fact so the agent reads it before relying on it.

- `current_days` comes from the store's configured schedule. Existing
  deadlines may differ, especially after a person set a date.
- `suggested_days` uses the next faster configured schedule only if it
  is shorter and at least one value changed. It stays null for fast
  values, unchanged groups and schedules that would lengthen the interval.
- `consider_pointer` flags changed slow or fast groups with medium or
  high consequence. Review individual facts before changing a shared
  schedule. A changed selection alone cannot establish how often a fact
  changes or whether the saved claim is wrong.

## Coverage

The report needs the `cost-ledger` module. It scans eligibility locally
and groups direct values in store scope. It excludes ambiguous IDs,
sensitive and untrusted records, pointers, derived claims, empty audiences
and records below the active profile. Neither stored text nor IDs appear
in the report.

`checked` counts values with a completed comparison of every direct source.
`changed` counts those with at least one changed selection. `unknown`
counts attempted values without complete evidence, including session-only
claims, remote references, linked paths and unreadable files. A previously cached check
cannot supply a missing comparison. No remote request runs.

After eligibility, the report considers at most 40 candidate values in
curator priority order and compares at most 60 sources. Lower configured
curation limits apply. The authority verifier shares the source read cap.
`source_reads` counts distinct locator and subject reads in that snapshot.
`partial` flags truncation, ambiguous IDs or unreadable record files.
Check it alongside `unknown`. A quiet or partial report is no reason
to extend review dates.
