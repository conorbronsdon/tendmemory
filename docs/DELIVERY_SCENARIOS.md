# Will a new session receive what it needs?

A valid store can still lose an important reminder. These offline
regressions test what the kernel actually delivers after a merge, a large
import or a move between repositories.

Run the scenarios in a checkout with the test dependencies installed.

```sh
python -m pytest -q tests/test_delivery_scenarios.py
```

All notes, repositories and records are synthetic. The cases draw on
public scenario descriptions from [issue #7](https://github.com/conorbronsdon/tendmemory/issues/7).
They use temporary stores and simulate a person at the review prompts.
They contain no private store data, call no model and contribute no
held-out scores. Receiving a reminder and following it are separate
questions. Only the first is measured here.

## A merge can erase a step

Two hot pointers cite the same release checklist but select different
steps. One leads to the instruction to archive a signed manifest, the
other to the instruction to notify the translation team. The test
deliberately proposes merging the notification pointer into the archive
pointer. Both branches use the same inputs.

| Checkpoint | Required pointers in the start output | Distinct steps resolved |
|---|---:|---:|
| Before review | 2 of 2 | 2 of 2 |
| Review rejects the merge | 2 of 2 | 2 of 2 |
| Review accepts, before apply | 2 of 2 | 2 of 2 |
| After applying the merge | 1 of 2 | 1 of 2 |
| After explicitly capturing a replacement pointer | 2 of 2 | 2 of 2 |

The merged store passes lint and the old ID redirects successfully. But
the surviving pointer selects only the archive step. Check the actions
each pointer resolves to before approving a consolidation. For a guard
that must always apply, put it in the project's standing instructions.

## A large index takes two different paths

**Foreign notes.** The [importer](IMPORT.md) previews all 200 entries in
the supplied order. Requesting the entire batch at once fails before a
draft is written. The test selects the first and last entries and
reviews them separately. Both enter as untrusted reports. Both lose
the foreign hot hint. The existing hot line stays in place, and the
next preview still offers the other 198 notes.

**Native restore.** A separate generated bundle contains 200 hot records,
twice the default 100-line limit. Restore preserves all 200 records.
Another bundle contains 50 hot records with enough multibyte text to
exceed the 10,240-byte limit. In both cases `tendmem recall --hot`
reports the exceeded budget, and `tendmem adapter session-start` returns
no prefix. Neither returns a truncated set or an older cached copy.

Preview warns before either oversized restore. Use [the startup budget](HOT.md)
to inspect individual line costs, then run `tendmem recall --hot` to check the actual prefix.
A successful restore alone tells you nothing about whether it fits.

## A sibling checkout stays outside the source root

A working pointer resolves inside its original repository. The test
exports the store and restores it with a different source root that
lacks the file. Even when the shell runs inside the original repository,
the restored memory is `unverifiable`, its pointer is `unreadable` and
the old answer stays out of the recall frame. A new capture trying to
reach across directories with `../` is refused.

When a file with the same name and different evidence appears in the
configured tree, recall reports `source changed` and resolves to the
local instruction. Check the source root when moving a store between
machines or repositories.
