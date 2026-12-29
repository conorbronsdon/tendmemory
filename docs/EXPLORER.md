# Explore your first memory

Run `tendmem ui --demo`, then open the loopback URL printed in your terminal.
The example creates an isolated store, records three vendor decisions, then
changes the register. It needs Git and the [local install](INSTALL.md).
No model, GitHub account or API key is required.

1. Select **Source changed**. On a narrow screen, tap **Corvane Hosting**
   to open the memory. The stored claim still says Pending.
2. Under **Evidence**, compare the quote captured earlier with the current
   register row. The review board has approved the migration.
3. Select **3 memories** beside the file name. All three records use the
   same source. Choose **Verified** to see the two unchanged rows. Each
   memory checks its own row, so a change elsewhere in the file leaves
   these checks intact.
4. Click **Pending review** and open Corvane Hosting. The rot curator flagged
   the changed row. The review shows the item ID and the terminal command
   for inspecting the proposal. The browser cannot accept a change.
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

### Approve reviews in the browser

Run `tendmem --store PATH ui --approve` in your own terminal. It asks you to
type `approve` there, then prints a sign-in link that works once. Open it in
your browser. The sign-in belongs to that tab. A tab you open yourself is
read only, but a duplicate of the signed-in tab carries the sign-in with
it. Signing in again needs a new terminal start. It always uses a free port, so
`--port` is refused; [Security](../SECURITY.md) says why. **Pending review** now shows **Read the proposal**, a box for
your statement, and **Accept** or **Reject**; a flag offers **Acknowledge**,
which closes it and changes no memory. Before anything is recorded the
page shows the same warnings `tendmem review` would and asks you to type the
run ID, as the terminal does. If the proposal changed after you read it, the
page records nothing and offers **Read the proposal again**. After you accept, **Apply now** applies exactly
the decision you recorded; the page also shows the terminal command for
the same apply, in case you close it first. A change you accepted and have not
applied stays listed at the top until this sign-in ends, even if the page lost
its connection while you accepted it. One that an apply left out, because
something changed after you accepted it, is listed there as not applied. If the sign-in itself loses its
connection, the page stays read only and says to start again. A JSON value type, resolving a
flag and proposals for a new memory still use the terminal. The page shows
only proposals about memories it lists.

The sign-in ends after 30 minutes without use, after 8 hours in all, or
when you press **Sign out**. Signing in again needs a new start in the
terminal. Each decision's commit says `via: browser`, so `git log` shows
which decisions were made in the page.

`--approve` refuses to start without an interactive terminal, so an agent's
ordinary tool call cannot start it. It is a tripwire like the terminal check,
not a login: a program that controls your terminal or your browser can
still approve. Leave it off when you only want to look.

### Start with an empty store

In a new store, the explorer offers a command to try in a second terminal.
Run commands from the store directory. With a source root configured,
[`tendmem suggest --capture`](SELECTORS.md) walks you through selecting
local evidence. It saves only after you review the source and type `save`. Otherwise, start with `tendmem capture --help`.
Expand **See a capture example** for a template to adapt. Running the
capture command saves a record or proposes a draft. The **Copy** button
only copies text. To experiment separately, try `tendmem ui --demo`.

If the store has records but none can be displayed, the explorer offers
`tendmem doctor`. Check the store in a private terminal before adding
another copy of a memory.

### Inspect the capture inbox

Choose **Inbox** beside **Refresh** to see drafts waiting for a decision.
A draft stays out of recall until a person applies it. The count includes
sealed drafts and drafts that might no longer pass review. A question mark
means the inbox could not be checked.

Copy the `tendmem inbox show` command for a draft and run it in a private
terminal. Follow the [inbox review steps](INBOX.md), then choose **Refresh**.
Use **Pending review** for curator proposals concerning existing memories.

Only generated draft names appear in the explorer. They include the
timestamp and runtime name. Draft claims, evidence and bodies stay out
of the browser. A runtime name is visible to local users, so avoid putting
private information in it.

### Find memories that need attention

Press **/** to search by subject, record ID, entity, source path or claim.
Enter several words to require all of them. Counts reflect the whole visible
store. Select a filter to narrow the list or select it again to return to all
matches. To explore everything that uses a source, click the memory count
beside its name. This clears your search. Click the source name above the
results to remove the filter.

| View | What to look for |
| --- | --- |
| **Source changed** | A selected span differs or the selector no longer matches exactly once. Compare the highlighted text under **Evidence**. |
| **Unverified** | The kernel could not compare the evidence. Check for missing files or an unavailable remote source. |
| **Verified** | Comparable evidence matches its stored digest. Check authority separately. A matching agent report is still an agent report. |
| **Pending review** | Open proposals affecting visible memories. Copy the inspection command and run it from your store directory. |
| **Hot set** | Memories marked to load at session start. Review changed sources here first. |
| **Due soon** | Memories scheduled to leave recall in the next 30 days. Sort by **Next deadline** to see the earliest first. |

The first deadline wins. A review date or a date-based condition removes
the record from recall on that date. A **Valid through** date includes the
day shown. Renewing a review does not extend a separate validity limit.
The countdown uses the store’s clock at the last refresh.

**Evidence** shows up to 2,000 characters from changed local selections.
Whole-file, linked and credential-like previews are withheld. The explorer
never contacts a remote reader. For pointers, the check covers the evidence
for the pointer. To read its target, run the displayed
`tendmem get ID --resolve` command from the store directory.

**Related** lets you follow connections without losing your place. Direct
links show [derived records](ACCESS.md) and, with the dependencies module
enabled, [assumptions](DEPENDENCIES.md) that name a record ID. **In common**
lists other visible memories sharing a source or entity. A shared file
can contain several unrelated claims. Inspect each memory’s evidence
separately. Select a connection to open it outside your current filters,
then use the browser’s Back button to restore your search.

**History** shows the supersession chain with the newest record first.
When a claim changes, expand **Compare with previous wording** to see the
differences. Treat previous claims as historical. **Details** includes a
`tendmem why` command for further inspection. **Store settings** shows the
effective configuration, pending request count and module availability.
An enabled subject registry displays **Needs approved rules** until a
person approves a rules file. Subjects remain free-form in the meantime.
Use the CLI for changes and confirmations.

### Navigate without losing your place

Results appear in pages of 50. Use the previous and next page buttons
beside the range to jump to the start of another page. Sorting or
refreshing keeps the selection in view if the memory still matches.

On a narrow screen, open a memory and tap **Results** to return to the list.
Use the arrows beside the position counter to move between matches.
Browser **Back** and **Forward** revisit recent selections and filters.
The address bar includes only preset view, sort and tab names. Search
terms, exact source filters and record selections stay in this tab’s
memory for up to 100 visits and disappear on page reload.

Press **?** outside the search field to see the keyboard shortcuts.

| Keys | Action |
| --- | --- |
| **/** | Focus search and select its current text. |
| **↑** or **↓** | Move from search to the list and browse results. |
| **Home** or **End** | Jump to the first or last result while browsing the list. |
| **Page Up** or **Page Down** | Move 50 results at a time while browsing the list. |
| **Enter** | Open the selected result from search or the list. |
| **←** or **→** | Switch tabs when a detail tab has focus. |
| **Esc** | Close a dialog, return from a memory or clear the search field. |

## Privacy and limits

Use a trusted computer. The server listens only on 127.0.0.1 and has no
login. Other local processes may read it. Keep the URL local and stop the
server when finished. Each refresh loads all eligible, non-sensitive records
and checks local sources, which can take time on large stores. The browser
keeps a snapshot until you refresh or close the tab. Close it after use,
especially before erasing a record. Avoid storing secrets in ordinary records
or source files. Pattern matching cannot identify every secret.

Without `--approve` this explorer is read-only. It does not update check
caches, approve proposals or change review dates. With `--approve` it
records review decisions and applies them, and nothing else. To connect an agent, see [MCP](MCP.md).
