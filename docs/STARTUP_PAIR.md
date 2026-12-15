# Rehearse the session-start cue

Run this after installing Tend and Git. It uses disposable stores and needs no API key.

```sh
python -m tendmemory.rehearse
```

The script builds temporary value and pointer stores from the vendor demo
at the fixture's probe time. For each condition it calls the real
[startup adapter](ADAPTERS.md#session-start-source-check) with
`TENDMEM_SESSION_CHECK` off, then on, then on again. The off call must
leave the checkpoint intact. The first enabled call may add one exact cue
to the same startup text. The repeat must be quiet.

| Committed source state | Expected result |
| --- | --- |
| First start | Both stores save a baseline when enabled. |
| No change | Neither store adds a cue. The pointer reads Pending. |
| Approval changes | Only the affected value gets a cue. The two other vendor rows still verify. The pointer's identifying evidence stays the same, so startup stays quiet even though resolving it now returns Approved. |
| Register moves away | Both stores warn about unavailable evidence. The stored values are unverifiable. The pointer returns no answer. |

The rehearsal also checks the reminder decision. Fresh lookup returns the
original value while verified, withholds it after the change and refuses
a pointer while the register is missing. When the register returns, the
pointer reads Approved and the stale value stays withheld.

The process prints a JSON report with check names, pass flags and a
failure count. Exit code 0 means all checks passed. Exit code 1 indicates
a failed check or unavailable rehearsal. The report excludes startup text,
source contents and temporary paths.

This offline check tests adapter behavior. It makes no model calls and
sets `valid_eval_result` to false. Measuring whether the cue prevents a
wrong reminder still requires paired correction runs with and without
the cue under the [evaluation rules](../eval/RULES.md).
