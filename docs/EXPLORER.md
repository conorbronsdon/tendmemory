# Explore your first memory

Run `tendmem ui --demo`, then open the loopback URL printed in your terminal.
The example creates an isolated store, records three vendor decisions, then
changes the register. It needs Git and the [local install](../README.md#try-it-locally).
No model, GitHub account or API key is required.

1. Select **Source changed**. Corvane Hosting still says Pending.
2. Under **Evidence**, compare the quote captured earlier with the current
   register row. The review board has approved the migration.
3. Select **Verified** to see the two unchanged rows. They share the same
   file. Each memory checks its own row, so a change elsewhere in the file
   leaves these checks intact.
4. Click **Pending review**. The rot curator flagged the changed row. Expand the
   review to find its run and item IDs. The browser cannot accept a change.
5. Press **Ctrl-C** in the terminal to stop the server and remove the demo.

## Correct the example

For a persistent demo, run `tendmem init --demo` and change to the printed
**Value store** directory. Step 7 prints the exact run and item IDs. Inspect
the [proposal](REVIEW.md), set the shell variable `CLAIM` to your own
statement, and use the printed review command. After you confirm, review
prints a separate apply command bound to that decision. Run it from the
same directory. Check `tendmem recall Corvane` and open the successor’s
**History** in `tendmem ui`. The correction rests on your statement. The
pointer store continues to read directly from the register.

## Create a store you can keep

Try this in a new folder outside any Git repository with a POSIX shell. Keep the memory directory
separate from the source project. The source root is relative to the store.

```sh
mkdir project
echo 'Build with make.' > project/build.txt
tendmem init memory --source-root ../project
tendmem --store memory capture --subject build/command \
  --claim 'Build with make.' --source build.txt --quote 'Build with make.' \
  --select '{"kind":"lines","from":1,"to":1}' \
  --invalidated-if 'source_changed:The build instructions change.'
tendmem --store memory recall build
tendmem --store memory ui
```

Leave the explorer running. In a second terminal in the same folder, run
`echo 'Build with ninja.' > project/build.txt`. Click **Refresh**. The old
claim is still stored, but the source check shows the change. Try
`tendmem --store memory why build-command` to inspect the record from the CLI.
For a fact that changes often, [use a pointer](../README.md#what-it-is)
so recall can read the answer directly.

## Using an existing store

Run `tendmem --store PATH ui`. To choose a port, add `--port 8765`. The
standard and strict profiles enable the UI. For a minimal store, run
`tendmem --store PATH config set modules.ui on` first.

- Press **/** to search by subject, record ID, entity, source path or claim.
  Status counts cover the whole visible store. Search narrows the selected group.
- Sort by review date to find upcoming deadlines. **Copy ID** gives you the
  record identifier for CLI commands. **History** shows the record chain.
  Past claims can be wrong even when they were once accepted.
- **Verified** means the comparable evidence still matches its stored digest.
  Check authority separately. A matching agent report is still an agent report.
  A pointer's own evidence check does not resolve its target. Use
  `tendmem --store PATH recall --resolve SUBJECT` for that.
- **Source changed** can mean the selected span differs or the selector no
  longer matches exactly once. Previews show up to 2,000 characters from
  changed local selections. Whole-file, linked and credential-like previews
  are withheld. **Unverified** includes missing files and unavailable remote
  sources. The explorer never contacts a remote reader.
- **Store settings** shows the effective configuration, pending request
  count and module availability. Use the CLI for changes and confirmations.

## Privacy and limits

Use a trusted computer. The server listens only on 127.0.0.1 and has no
login. Other local processes may read it. Keep the URL local and stop the
server when finished. Each refresh loads all eligible, non-sensitive records
and checks local sources, which can take time on large stores. The browser
keeps a snapshot until you refresh or close the tab. Close it after use,
especially before erasing a record. Avoid storing secrets in ordinary records
or source files. Pattern matching cannot identify every secret.

This explorer is read-only. It does not update check caches, approve
proposals or change review dates. To connect an agent, see [MCP](MCP.md).
