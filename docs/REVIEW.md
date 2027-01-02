# Review a proposal run offline

A curator proposes changes. The person reviewing them decides what to keep.
The HTML viewer gives you a printable snapshot of one run, including the
current claims, proposed changes, evidence and decision status.

## Go through several at once

In a terminal, from the store directory:

```sh
tendmem review --batch
```

Tend lists up to 20 waiting changes, each with the memory, the kind of
change, the reason given and any warning. You answer four questions:

1. Which numbers to accept, such as `1 3-5`.
2. Which numbers to reject.
3. Why you accept them, in one sentence of your own. It is saved with each.
4. A short phrase to confirm, such as `accept 7 reject 1`.

Nothing is recorded until the phrase matches. Changes you do not name stay
waiting. If there are more than 20, choose none to see the next ones.
Accepted ones are applied straight away, so there is no separate apply step.

You can accept retractions here, and reject any proposed change. A change
with new wording, a flag or a conflict report needs a review of its own, and
Tend prints the command for it. Erase, scrub and restore are never part of a
batch.

After you confirm, Tend checks every change you chose. If one was decided or
altered since it was shown, nothing is recorded. It then records them run by
run and checks each run again. A run that changed in that moment is refused,
and the ones before it stay recorded. If something fails partway, Tend says
what was done and what was not. Run the same command again to finish. It
does not ask again about changes you already accepted, including any
retraction accepted earlier with `tendmem review` and not applied yet. A
decision that also accepted other kinds of change is left for its own
`tendmem apply`.

## Decide with a click in the chat

In Claude Code you can decide with a click, with nothing to type and no
terminal. It is off until you turn it on:

1. Add the two `AskUserQuestion` hooks from the
   [Claude Code adapter](../adapters/claude-code/README.md) and start a new
   session. Your agent can do this for you.
2. Ask your agent to turn on deciding in the chat, and click **Turn it on**.

Then ask what is waiting. Your agent shows you the list, and you say what you
want in your own words, such as "withdraw all but the fourth". Tend shows a
card with each memory, the reason given and any warning, and a button such as
**Withdraw 7 memories**. Nothing is recorded until you click it. **Not now**,
closing the card or writing something else changes nothing. A long list is
split into up to four questions on one card, each with its own button.

Tend writes the card itself, so check the card and not the agent's summary.
Tend then says what it did, with each memory's text.

You can withdraw memories this way and reject any proposed change, as in a
batch. Everything else still needs a terminal or `tendmem ui --approve`. The
text of the button is saved as your statement with each memory you withdraw,
since you wrote none.

**What you give up:** this is a weaker check than the terminal. A program or
agent that can run commands as you could imitate your click, including the
one that turns this on. Turn it off at any time by asking, or with
`tendmem config set chat_approval off`. That needs no confirmation.

## Find work across runs

From the store directory, use either form without a run ID.

```sh
tendmem review --queue
tendmem review --queue --format json
```

Each row gives a run ID, counts and commands to inspect that run. The
queue reads local records and review history without opening sidecars or
fetching sources. It displays no target IDs, claims, reasons, statements,
item IDs or digests. Keep the output private. Run IDs include timestamps.

| State | Next step |
|---|---|
| Awaiting decision | Inspect the proposed change with `tendmem review RUN`. |
| Open flag | A person can acknowledge, reject or resolve it. |
| Flag needing recheck | A bound record changed. Inspect the current records before deciding. |
| Flag escalated to a person | The forced rechecks ran out. A person still needs to decide. |
| Accepted, no apply recorded | Check the original decision and its recorded apply command before proceeding. |
| Stale or refused at apply | Use `tendmem review RUN --outcomes` to inspect the failure. Check the queue for a new decision. |
| Accepted, outcome unknown | Run `tendmem doctor` and inspect the store history. Never infer that a retry is safe. |

A run can have several states across different items. The queue excludes
completed changes, rejected items and closed flags. Recorded stale and
refused outcomes remain visible for manual follow-up, even after someone
starts a separate review. The queue cannot establish whether later work
addressed the original issue.

The JSON response includes total `counts`, a `runs` array with nonzero
counts per run, and a `partial` indicator. A partial scan exits with code 3
and reports skipped runs, unverified receipts and runs whose apply outcomes
could not be verified. The queue compares decision files with Git and checks
apply receipts against the reviewed actions. Missing or damaged files can
make a run unavailable. A partial scan cannot establish that no work remains.

## Open a review

Run these commands from the store directory. Replace `RUN` with the run ID
printed by the curator and choose a new, private file outside the store.

```sh
tendmem curate rot
tendmem review RUN --format html > ../review.html
```

Open the file in a browser. The page has no scripts or external dependencies.
The `ui` module must be on. If it is off, use `tendmem review RUN --format diff`
in the terminal or enable the viewer with `tendmem config set modules.ui true`.

**Check startup impact.** Retiring a hot record removes its line from
the next generated session-start context. Review warns before accepting
such a change. A merge can leave a working redirect but drop a required
step. Compare the survivor with the original and reject the merge if
either step would be lost. A successor starts without hot delivery.
Retirement can also hide a reminder derived from the target through one
or more intermediate records. Review warns about this possibility even
when the reminder may already be ineligible. Check `tendmem hot` to see
which reminders are eligible now.
See the [delivery examples](DELIVERY_SCENARIOS.md).

**Keep the file private.** The HTML contains ordinary claims, proposed text
and evidence. Deleting a record later cannot remove copies in saved pages,
printouts or backups. Delete the page when you finish reviewing.

## Read the page

- **Before** shows the target claim at the digest the proposal names.
  **Proposed result** summarizes the change. A flag by itself changes nothing.
  For an exact file diff, use the terminal command below.
- **Evidence** shows the saved quote when present. The viewer rechecks local
  selections against the saved digest. If the source changed, it warns you
  and leaves the newer text out. A matching span without a quote can appear
  inline up to 2,000 characters. The viewer omits unquoted whole files and
  does not contact remote services.
- **Preview withheld** means a record changed, cannot be safely read, or the
  content triggered a privacy check. The viewer skips sensitive and erased
  records, never opens sidecars and omits reviewers' statements. Credential
  checks detect common patterns only.
- **Decided** counts items with recorded decisions. Apply is a separate step.
  Generate a new page to see later decisions. A saved page cannot validate
  itself against the store.

## Decide in the terminal

Check the current run first. Replace `ITEM` with a single item ID. For a flag
you want to close without changing a record, use the second command.

```sh
tendmem review RUN --format diff
tendmem review RUN --acknowledge ITEM --confirm-as-person
```

For a proposed change, use `--accept ITEM` or `--reject ITEM` instead.
Some changes require your own statement. Run `tendmem review --help` for
the available resolutions. The HTML command refuses decision options.

To apply accepted changes, use the exact command printed by the decision
step. It includes the digest of the decision record. Apply checks the
records and evidence again. If a change is stale, run the curator again
and review the new proposal.

## Review a saved proposal

When the gate turns a proposed change into a flag, review shows the
original change alongside the gate's objection. Use `--format diff` for
a file preview. A person can keep the original wording and target.

```sh
tendmem review RUN --format diff
tendmem review RUN --resolve ITEM=original --statement 'ITEM=Your own statement' --confirm-as-person
```

Replace the placeholders with the run, item and your actual statement.
Quote a successor claim verbatim or explicitly confirm its wording with
`--confirm-successor ITEM`. Apply separately with the printed digest.

Use `--confirm-successor ITEM` when the claim says what its source says.
Review shows you the claim beside the source text first, and the flag
needs a `--statement`. If every source is in the approved registry and
still reads the same at apply, the corrected memory is served as
`system_of_record`, unless a memory it derives from ranks lower.
Otherwise it keeps the class its sources give it without you:
`agent_report` at most, unless a structured field of every source
already contains the claim's text. If a source cannot be shown when you
review, or was proposed without a quote, the flag confirms the wording
only. A proposal that rests on a GitHub or GitLab source cannot be kept
with `original`, because the gate does not read those sources. The
confirmation counts only if the store's `principal` is still the person
who made it when you apply. A resolution in your own words
(`--resolve ITEM=supersede`) rests on your statement and drops the source.

The original evidence and base digest still have to pass the gate. If the
source could not be verified or the flag predates saved proposals, request
a fresh proposal or supply a resolution of your own.

## Review a new record from `pattern`

The optional `pattern` curator proposes `add` items: a recurring
correction that no record held when the curator ran. **Before** says
that when curated no record held the subject (review does not look
again; apply does), and **Proposed result** shows the subject and claim. Terminal
review prints each evidence selector and the span as it reads now, while
it still matches the digest the gate recorded; a long span is cut and
marked, and a whole-file or credential-shaped span is withheld with its
line count, so open the file. The target ID
is assigned by the kernel and was not in the store when curated; apply
checks it again. Read each
evidence span: an add rests on at least two places, in different files.
Accept it with `--accept ITEM` only if the spans show the same correction
and the claim says no more than they do. Two files can hold one
correction only because one was copied from the other: the gate checks
that two places exist, and you judge whether the correction really
recurs. Reject it otherwise; the same spans cannot propose it again
under another subject, wording or selector, or padded with more spans
from those files. The same text elsewhere in the same file counts as the
same passage. A replay that cites a narrower or wider span (different
text) is new and comes back to you; reject it again. An add about
something else in the same files is still proposed when its spans differ.
Adds are compared by spans, not claims: two different corrections cited
through the same section count as one, so the curator should select only
the lines of each correction. A copy or link of those files under another path comes
back for a new review. One correction is one change whatever its
subject: an add whose spans repeat another add still awaiting review, or
one whose record is active, is refused under a reworded subject too.

Apply reads every span again. A span that changed returns the item as
stale. A record that took the subject in the meantime refuses it, and so
does an active record written by another add, under any subject, when the
two repeat each other by the span rule either way: accepting both of two
twins writes one record, whichever applies first. Two adds can both be
written only if they share no span, or each cites a file the other does
not and neither covers all of the other's spans.
Curate already refuses an add that would lose to an applied one this way.
Rejecting one twin does not stop the other you accepted.

To replace an undecided add whose source changed, run `tendmem review RUN`
first. Only if it reports that a selected span changed, accept and apply
the add. Apply reads the spans again: if they still differ, it records the
add as stale and writes nothing. Check its result. If no selected
span changed (the edit was elsewhere in the file, or was undone), the
add is not stale, and **apply can write it as an active record**. If it does,
retract that record before the replacement can apply. Rejecting the old add instead makes check 7 refuse
the replacement too, since the replacement still cites its unchanged spans
(#71). Run the
curator again for a fresh proposal; a follow-up flag needs an existing
record, so `--follow-up` does not apply to an add.

## Repair a memory whose file moved

`tendmem curate rot` looks for the cited text when a source changed or its
file is missing. It finds the exact text under another heading, at other lines
of the same file, or in a file that Git shows was renamed without changes.
A rename you have not committed counts once it is staged. One match becomes a
proposed `amend` that names the old and new place. The review shows the
headings and nearest lines around the text before and now, so you can check
that the words still mean the same there. Several matches, or a missing file with no match, raise
a flag instead. A pointer memory is never repaired this way.

To repair one yourself, propose an `amend` whose evidence selects the same text at its new path.
When the cited file no longer exists and the new text has the stored digest,
the proposal replaces the old source with the new one. A `source_changed` condition
that named the old file follows it. The review says which file replaces
which, and apply refuses if the old file has come back since. If the text differs, or the old file is still there, the new source is
added beside the old one as before. A pointer keeps the target it reads: use
`repoint` to change that.

## Recheck a conflict

A forced pass can replace a stale flag by raising another flag covering
the same records or proposing a change to one of them. Review checks both
runs and the complete list of matching items against counted receipts.
A checked proposal replaces the stale flag immediately. Rejecting that
proposal leaves the record unchanged and does not revive the old flag.
Changing the record takes a separate decision and apply. An empty pass
leaves the flag visible. After two unresolved attempts or if the receipt
ledger is damaged, a person takes over.

If both records now agree, use a current contradiction plan. Substitute
its `plan_id` and a `flag` reference from `rechecks`. Both records must
be in the selection. Keep the same budget for both commands.

```sh
tendmem curate contradiction --plan
tendmem curate contradiction --conflict-gone 'RUN#ITEM' --plan-id DIGEST
tendmem review REPORT_RUN
tendmem review REPORT_RUN --accept REPORT_ITEM --confirm-as-person
```

The report alone leaves the old flag in place. Acceptance closes it
without writing either record. Reject the report to keep the flag.
A changed record requires another look. The file store cannot authenticate
a person's identity against another process with write access.

## Slow down an overactive curator

The optional acceptance floor defaults to off. A floor of 0.25 means one
accepted change in four. The rot curator counts proposals across three
fully reviewed passes with changes and verified review receipts. Flags
and incomplete reviews do not count. The contradiction and lineage
curators only flag. The optional `pattern` curator is outside the floor:
its adds can create beliefs, but each needs a person's acceptance and a
separate apply, and a flag-only add would have no record to flag. To slow
it, reject its adds or turn it off with
`tendmem config set curators.pattern off`. Below the floor, rot produces
flags until a person resets the window. Check the budget or look for `flag_only` in the plan.

```sh
tendmem config set curation.accept_floor 0.25
tendmem budget
tendmem budget --reset-flag-only --confirm-as-person
```

Resetting starts a new window and keeps the configured floor. A reset
can leave an unverifiable old pass behind, but cannot repair a damaged
receipt ledger. Lowering
the floor or setting it to zero requires a person to confirm the config
change.

## Find out what actually changed

Accepting an item records a decision. A separate apply checks that the
record and evidence still match. If either changes, an accepted correction
can remain unapplied. Inspect the recorded outcomes with either command.

```sh
tendmem review RUN --outcomes
tendmem review RUN --outcomes --format json
```

Each row identifies a reviewed item, its target, the action, review number
and outcome. The report uses counted receipts, verifies the proposal and
decision files against their digests, and matches every accepted item to
exactly one outcome for that apply. It displays no evidence, statements
or raw failure messages. Keep record IDs private. Missing receipts may
leave no rows. A refused audit calls for `tendmem doctor` and a check of
the store history. File access remains the [trust boundary](../SECURITY.md).

| Outcome | Next step |
| --- | --- |
| `applied` | Inspect the result with `get` or `history`. |
| `stale` | Inspect the current record and source. A new proposal needs current evidence. |
| `refused` | Review the original apply diagnostics and the current configuration before trying again. |

New stale or refused applies with a verified receipt return the item to
review. A resolved flag can therefore regain its label. The old decision
remains in history. Use a fresh decision and its new digest, or reject
the item and request a corrected proposal. An unchanged proposal still
has to match its original evidence. Earlier receipts without reason codes
are available for inspection and do not reopen decisions.

For a stale or refused item, first check for an existing open flag. When
the target still exists and has no open flag, a person can request a new
review from the terminal.

```sh
tendmem review RUN --follow-up ITEM --confirm-as-person
```

The prompt names the action and current target. Confirmation creates a
**new flag** that cites the current record. Inspect it with the printed
review command. The new flag carries no prior successor, statement or
approval. It cannot apply a correction on its own. The original decision
remains in history. Never reuse an earlier apply command. For a new change
that requires evidence, run a fresh curator pass with that evidence.
