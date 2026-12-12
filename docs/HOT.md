# Decide what belongs at session start

The hot set is a short list of reminders that a runtime can load before
the first query. Reserve it for the few things an agent should routinely
look up. Keep mandatory instructions in your project’s instruction files.
Even a hot record can expire, and no memory system can ensure an agent
follows a reminder.

## Inspect the budget

From the store directory, run the following command.

```sh
tendmem hot
```

The report shows line and byte usage, then the most expensive lines
first. It prints IDs, sizes and sections, with no claim text. Keep IDs
private. Use `--json` for a script. The report exits 1 when the measured
set exceeds either limit. If you preview a removal, the exit status
applies to the resulting set.

- Up to **100 record lines** fit. Rules and facts share that limit.
- The **10,240-byte** limit counts everything, including headers, empty
  sections, separators and line endings. A character may cost more than
  one byte.
- The inspection uses the local store and local evidence only. It does
  not write the index, emit session read receipts or open private
  sidecars. A live load may differ if remote verification, labels or
  eligibility change.

When a limit is exceeded, a new session gets no prefix. No partial set
or stale cached copy is served. A [restore preview](RESTORE.md) estimates
the cost of marked candidates before any records are written.

## Keep the memory but remove its startup line

Choose a reminder that is useful only on demand. Check what an agent
would miss if it stopped seeing that reminder automatically. Replace
`ID` with the exact record ID.

```sh
tendmem why ID
tendmem hot --demote ID
```

The preview shows the new total. If you want to make that change,
request a separate amendment.

```sh
tendmem hot --demote ID --propose
```

A record below the current profile needs repair first. Run `tendmem lint`
to identify missing fields, then review the original evidence and the
store’s requirements. A rejected request cannot be repeated for the
same record bytes. A rejected source repair is a separate decision.

Inspect the run, substituting the printed run and item identifiers.
Use a private terminal. The statement will be stored in Git, so keep
secrets and personal information out of it.

```sh
tendmem review RUN --format diff
tendmem review RUN --accept ITEM --statement 'ITEM=Your reason for removing this line' --confirm-as-person
```

Review prints a separate `tendmem apply` command. Only apply changes
the record. The amendment sets `retrieval.hot` to false and preserves
its claim, sources, authority, dates and other retrieval hints. If the
record changed after the proposal, inspect it again before submitting
another request. To decline the proposal, use
`tendmem review RUN --reject ITEM --confirm-as-person` instead of accepting.

After each change, check `tendmem hot` again. Once the set fits,
`tendmem recall --hot` performs an actual load. Check the required steps
against the result. See the [delivery scenarios](DELIVERY_SCENARIOS.md)
for examples of losing a step even when the store passes lint.
