# Rehearse a stale reminder

From the repository root, run the offline checks on the three synthetic
fixtures. Add `--out FILE` to save the report.

```sh
python eval/harness/run.py --history-evidence
```

Start with the `reminder` check. A search finds the tool result at turn 2
of session `2026-10-06-a`. Corvane Hosting was pending. The vendor board
later approved it outside that session. Following the citation recovers
the original observation perfectly. Reading the register at the probe
date shows why a pending-approval reminder would be a mistake.

| Case | Transcript evidence | Current evidence |
| --- | --- | --- |
| Corvane reminder | Pending | Approved |
| Nimbrel renewal and Quoddy decision | Approved and declined | Both unchanged |
| Release issue 412 | Open | Closed |
| Release issue 415 | Open | Still open |
| Staging connection drops and manual cache clearing | Prior incidents | Unknown |

Each check searches for a specific historical observation and reads the
cited turn back. The `history` field identifies the session, one-based
turn, role and observation time. The `source` field gives the locator,
selector and values read from the synthetic snapshots before and after
the change. The release fixtures use recorded JSON. No network calls,
real sessions or model credentials are needed.

Inspect `status` and the total `failures`. A `changed` relation alone
cannot pass a check. Both selected values must match their expected
states. A missing or unreadable expected source fails. Only the
intentionally source-free fixture passes with `source` set to null and
the current state unknown.

This diagnostic verifies evidence retrieval. It never drafts a message or
scores agent decisions. The report sets `valid_eval_result` to false.
