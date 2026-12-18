# Review an old JSON or YAML value type

Use `tendmem bind-json` when `tendmem check --json` reports
`legacy digest has no value type` for a local `json_path` source. Older
versions could give the boolean `true` and the string `"true"` the same
digest. Today's file tells you its **current** type. The old digest and a
matching quote cannot recover the original type.

**Leave an uncertain claim unverified.** Before proposing a binding,
inspect the claim, the application's interpretation of the field, and
the original source revision if available. If the claim needs correcting,
use the [ordinary review workflow](REVIEW.md) instead.

## Preview without writing

From the store directory, replace `ID` with the exact active record ID.

```sh
tendmem check --json
tendmem bind-json ID
tendmem bind-json ID --json
```

The preview lists ambiguous sources whose live display digest matches
the old one. Each entry shows a **zero-based source index** (the same
`index` as in the check), a locator, a selector, the current type and a
preview digest. Types are `string`, `boolean`, `number`, `object`, `array`
and `null`. The preview leaves out the live value. Keep it private since
file names and selectors can reveal project details.

## Propose one source and review it

Use the command printed for the source you examined. For example, if
source 0 is a boolean and the claim is still correct, substitute the
preview's `preview_sha256` for `SHA256`.

```sh
tendmem bind-json ID --propose --source 0 --type boolean --preview SHA256
```

This stages one `amend` proposal. It leaves the record untouched. Inspect
the resulting run and the source again, replacing `RUN` with the printed
run ID. Use the actual item ID in place of `ITEM`.

```sh
tendmem review RUN --format diff
tendmem review RUN --accept ITEM --confirm-as-person
```

A person confirms the run, then types a separate phrase containing the
record ID, source index and current type. Decline with `--reject ITEM`
instead of accepting if the type or claim is wrong. To apply an accepted
decision, use the **review** digest printed after confirmation.

```sh
tendmem apply RUN --confirm REVIEW_SHA256
tendmem check --json
```

The gate rechecks the record, source root, selector, display digest and
type. Only the chosen source's digest changes. The claim, quote, authority,
other sources and review date stay as they were. Check the result before
continuing. Each additional source requires a fresh preview, even on the
same record.

## When no binding is offered

- A changed display value, a mismatching saved quote, or a missing or
  ambiguous selection needs separate investigation. A source already
  carrying a typed digest cannot be rebound this way. Ordinary strings
  such as `pending` keep their previous digest and need no binding.
- The command handles eligible value records in `records/` carrying
  `agent_report` authority and ordinary sources. It skips linked files, remote evidence,
  sensitive records, pointers, derivations, confirmed claims and records
  outside their review window. It refuses authority changes.
- Neither [spec migration](MIGRATE.md) nor a renewal binds a type.
  For general upgrade guidance and treatment of pending drafts see
  [structured sources](STRUCTURED_SOURCES.md#upgrade-an-existing-store).
