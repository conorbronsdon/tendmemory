# Inherit readers from parent memories

Use `access-inheritance` when a summary should keep the audience restrictions
of its sources. For example, a launch date shared with engineering and
operations and a rollout plan shared with operations and support have one
reader in common. A summary of both inherits `ops`.

**Anyone who can read the Git repository can read ordinary records and
their history.** A file store checks declarations and withholds empty
audiences from default reads. It cannot authenticate individual readers,
restrict a nonempty result to particular people, or revoke a clone. Keep
material with different confidentiality requirements in separate stores
with appropriate filesystem and repository permissions.

## Try a summary

Start in a scratch store initialized with the standard profile. The example
uses fictional sessions. For real captures, use your own evidence and
non-personal reader aliases. The module starts enabled in strict stores and
disabled in standard and minimal stores.

```sh
tendmem config set modules.access-inheritance on

tendmem capture --id launch-day --subject launch/day \
  --claim 'The launch is on Tuesday.' --source session:planning/turn-1 \
  --invalidated-if 'event:The date changes' --reader engineering --reader ops

tendmem capture --id launch-plan --subject launch/plan \
  --claim 'Roll out in two stages.' --source session:planning/turn-2 \
  --invalidated-if 'event:The plan changes' --reader ops --reader support

tendmem capture --id launch-summary --subject launch/summary \
  --claim 'Tuesday’s rollout has two stages.' --source session:planning/turn-3 \
  --invalidated-if 'event:The date or plan changes' \
  --derived-from launch-day --derived-from launch-plan

tendmem get launch-summary
tendmem lint
```

Inspect `records/launch-summary.md` for the computed `access.readers` list.
Every derived capture still needs evidence. Use up to 32 distinct, active,
eligible parent IDs in the same store. The command takes exact IDs and
accepts ordinary records only. For an assumption whose loss should prompt a
warning, see [dependencies](DEPENDENCIES.md). A derived memory loses
eligibility when it loses a parent.

## How the audience is computed

- A direct source without `access` uses the store audience. In an intersection,
  this leaves any named readers from the other parents unchanged.
- If all parents use the store audience, supply one or more `--reader`
  options. Files cannot enumerate the repository's readers. Every derived
  record needs an explicit audience.
- A named reader must appear on every parent that declares a list. Names
  match exactly, including case. Repeat `--reader` to narrow the result.
  Capture rejects widening.
- If the lists share nobody, the summary is stored with `readers: []`.
  It stays out of default reads and cannot enter the hot set. The empty
  list is valid even on a direct record.
- The child and destination store must stay within the parent scope.
  Different names at the same level are separate scopes. A private parent
  cannot supply a project-wide summary.

With this module enabled, default reads recheck ancestry. A missing parent,
cycle, missing derived declaration or revoked reader that leaves a descendant
too broad blocks that branch. Run `tendmem lint` to locate the affected
records. This check does not rewrite stored history or open sensitive
sidecars. Widening requires tier 3 review. Capture cannot grant that
approval.

When the module is off, reader declarations do not restrict default reads,
including empty declarations. New `--derived-from` captures require the
module. See [the access module contract](MODULES.md#10-access-inheritance).

## Restore into a new store

Check the destination repository's permissions and the scopes shown in the
confirmation prompt before you approve a restore. **Restore writes every
record to disk**, including records with no readers and records from other
scopes. Anyone with repository access can inspect ordinary files and their
history. A direct record with a nonempty reader list can still appear in a
default read in a wider store.

Enable `access-inheritance` in the destination before restoring. With it on,
a summary from a private store that depends on a private parent is withheld
in a project store. The restore report shows which records default reads
serve, and `tendmem lint` identifies incompatible branches. This check
happens after the files are written. Only restore to a location where every
record can safely be shared.
