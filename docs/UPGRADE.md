# Try the file store preview with an existing store

The first alpha reports `0.1.0a1`. Builds from GitHub between releases report
the last release number, so for those record the Git revision or wheel
checksum too. What changed is in the [changelog](../CHANGELOG.md). The record spec remains
`1.0`. That number is independent of the software release.

## Switch from GitHub to PyPI

If you installed from GitHub before the first alpha, uv keeps using that copy
because the version number is the same, and `uvx tendmemory` can fail with
"An executable named `tendmemory` is not provided". Your stores are separate
from the program, so replacing it leaves them alone.

```sh
uv tool uninstall tendmemory
uv tool install tendmemory
```

With pipx, run `pipx uninstall tendmemory`, then `pipx install tendmemory`.

## Curator settings

Older stores may have a retired `curation.accept_floor` value. Tend
ignores it, even if it looks valid. To opt in after upgrading, run
`tendmem config set curation.accept_floor 0.25` and check `tendmem budget`.
Tend stores this new choice as `curation.flag_only_floor`. See
[review and reset](REVIEW.md#slow-down-an-overactive-curator).

## Line endings in older stores

New stores keep `proposals/` byte exact. In an older store, a clone that
converts line endings can refuse a valid review. Add these lines to the
store's `.gitattributes`, commit it, then make a fresh clone:

```text
proposals/** -text
rejections.jsonl -text
remotes.jsonl -text
```

## Before upgrading

1. Keep a private backup of your store including its Git history,
   configuration and pending work. Follow your existing backup process for
   encrypted sidecars and keys. A portable [export](RESTORE.md) alone will
   leave out data you may need.
2. Pause agent writers and scheduled jobs. Try the new build in a separate
   [environment](INSTALL.md) against a private copy with the same relative
   source layout. Check the Git identity used to record changes.
3. Use the same build for all readers and writers before saving new
   records, rules or review decisions. An older reader can misinterpret
   new structured digests or fail to read a new proposal.

## Inspect the copy

Run these commands **from the copy's store directory** in a private
terminal. Keep the output local. Source checks can update disposable
comparison data.

```sh
tendmem doctor
tendmem lint
tendmem status
tendmem review --queue
tendmem check --json
tendmem hot
```

| What you see | What to check |
| --- | --- |
| A linked directory or file is refused | Check how records, history and evidence were copied. Use ordinary files under the intended root. Confirm their origin and contents before changing anything. |
| A previous comparison is missing | The comparison cache can be discarded. Use fresh local checks before relying on the record. |
| `legacy digest has no value type` | Read [the type review guide](BIND_JSON.md). A matching display value can hide a change between types. Leave uncertain records unverified. |
| Missing or unexpected reader declarations | Check [derived audiences](ACCESS.md) and each parent. An empty intersection withholds the memory. A file store still relies on repository and filesystem permissions. |
| A subject registry warning | Check the [approved rules](SUBJECT_POLICY.md). The module switch alone does not approve a policy. |
| An accepted proposal with no known outcome | Check the [review queue](REVIEW.md) and the original run. Older receipts without reason codes leave decisions closed. New verified failures return to review. |
| A startup budget warning | Inspect [the startup list](HOT.md) and compare it with the required steps. A redirect may preserve lookup while a reminder disappears. |

For example, an older store can have four verified JSON fields with values
`true`, `"true"`, `7` and `"North"`. With the same file, the first three
need type review. The fourth still verifies. A [restore preview](RESTORE.md)
can include all four records and count just one as checked against the
bundled quotes. Neither check rewrites the claims.

## Compare behavior before switching

Try a few familiar [queries](SEARCH.md). Unicode word handling can change
which records match. Keep the optional [index](INDEX.md) off for the first
comparison. Check deadlines, startup context and a real source change in
the copy. Compare any scripts that parse output with the documented JSON
forms in the [command guide](COMMANDS.md).

An existing spec `1.0` store needs no [spec migration](MIGRATE.md).
If you decide to switch, repeat the checks on the original before resuming
writers. To go back after writing, preserve the newer work separately
and use the matching earlier build and backup. Check for later erasures
before restoring anything from a backup.
