# Review a proposal run offline

A curator proposes changes. The person reviewing them decides what to keep.
The HTML viewer gives you a printable snapshot of one run, including the
current claims, proposed changes, evidence and decision status.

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
