# Migrate a file store

Run `tendmem migrate` from the store directory to see the store's spec
version and the versions this installation understands. The package version
and the record spec version are independent. This release knows spec
`1.0` only. An existing `1.0` store needs no spec migration.

**Stores with JSON or YAML evidence** may need a source review after
upgrading. Run `tendmem check --json` and look for `legacy digest has no
value type`. A matching old text digest can leave the source unverifiable.
`tendmem migrate` cannot recover the original type. Run
[`tendmem bind-json ID`](BIND_JSON.md) to preview a single record's
candidates for human review. Follow the
[structured source upgrade steps](STRUCTURED_SOURCES.md#upgrade-an-existing-store).

## Review a version change

When the tool knows a second minor version of the same major, use these
steps. Substitute the target version for `VERSION`. Use the run ID and batch
digest printed by the first command in the following commands.

```sh
tendmem migrate plan --to VERSION
tendmem migrate show RUN
tendmem migrate apply RUN --confirm SHA256 --confirm-as-person
```

Planning commits a batch under `proposals/RUN/`. Inspect it before applying.
The batch covers each record and inbox draft, plus the proposed configuration
change. Minor versions may add optional fields. The migration refuses a step
that would edit a record or a downgrade that would lose a field.

Apply requires a person at a terminal. The tool checks the batch digest,
receipts, configuration and bound files before asking for confirmation. It
repeats the checks after you type the run ID. If a file changes during
review, inspect `git status`, preserve any work you need, then plan and
review a fresh batch. A successful migration commits the new configuration
with its receipt. Record files and inbox drafts stay unchanged.

## If a run was already applied

Each batch applies once. Returning to the old version requires a fresh plan.
For a missing or edited configuration receipt, Tend also checks the original
receipt in the store's local Git history. Removing a receipt does not make
an old batch reusable while that evidence remains. Run `tendmem doctor` if
a configuration approval is missing.

These checks depend on the available Git history. A rewritten or incomplete
history can remove evidence. The store lock coordinates Tend writers but
cannot stop other programs changing files between a check and a write.
See [the file store's limits](../SECURITY.md).
