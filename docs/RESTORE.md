# Check a backup before restoring it

Use `export` to move **ordinary records and their history** between Tend
stores. Use [import](IMPORT.md) to bring in foreign notes. An export is
a portable projection. It does not replace a private backup of an entire
store, its local configuration, pending work, encrypted sidecars or keys.

Keep the bundle private. A digest detects accidental changes. Anyone able
to edit a bundle can recompute the digest, so verify its origin separately.
A copy you exported earlier can still contain memories you erased later.

## Practice on a new destination

Use a new directory outside your source checkout. The following commands
assume an existing store named `memory`. Choose a new bundle filename and
keep the source store intact.

```sh
tendmem --store memory export --out memory-backup.json
tendmem init restored
tendmem --store restored restore memory-backup.json --preview
```

If records cite local files, configure the correct `--source-root` at init,
relative to the new store. Use the intended scope and profile. The
`import-restore` module must be enabled. Preview uses the normal store
lock while checking the destination. It makes no live source requests
and creates no records, approvals or receipts.

## Read the preview

| Result | Meaning |
| --- | --- |
| Records and history | Total files in the plan, including the historical subset. |
| Evidence checked | Records whose bundled quotes allow every source digest to be recomputed. A selector without a quote is insufficient. Check live sources after restore. |
| Sensitive stubs | Metadata only. No private text or decryption keys are recovered. |
| Startup estimate | Estimated size if all ordinary, active, trusted hot candidates load. Live eligibility, authority and labels can change it. Use [the startup budget](HOT.md) after restore. |
| Below destination profile | Records needing attention under this store’s profile. This count does not predict read eligibility. |
| Rewritten | Records with at least one adjusted field, such as scope or verification metadata. Restore keeps existing review deadlines. |
| Held confirmations | Confirmations kept separate until a person approves them locally. |
| Different scope | Records whose stored scope differs from the destination. Inspect the names at confirmation. Anyone with file access can read ordinary records, even those withheld from recall. |

Counts overlap. For automation, add `--json` to `--preview`. A successful
report has counts and digests only. Treat diagnostics, bundle contents
and confirmation prompts as private.

## Restore the reviewed bundle

Replace `SHA256` with the preview digest printed after `--expect`.
The digest binds the bundle payload, destination path, configuration
bytes and Git revision. It keeps a preview from applying to another
store or a later revision. It does not authorize a write.

```sh
tendmem --store restored restore memory-backup.json --expect SHA256 --confirm-as-person
tendmem --store restored doctor
tendmem --store restored lint
tendmem --store restored check
```

Review the destination and scopes in a private interactive terminal.
Only type `restore` if the destination is appropriate. A mismatch before
confirmation requires a fresh preview. If another writer changes the
destination during confirmation, inspect their work first. A restore
requires an empty destination and never merges into existing records.

Inspect the restore output for held confirmations. Use
`tendmem --store restored restore-confirm ID --confirm-as-person` only
after checking the claim. A previous verification inside a bundle cannot
establish that the claim still holds. Compare the result with the original
store before relying on the new copy.
