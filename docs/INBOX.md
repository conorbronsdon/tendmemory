# Review a capture in the inbox

An agent can suggest a memory without making it available to recall.
A store created with `--writers several` routes captures to the inbox.
An [MCP client](MCP.md) with requests enabled also uses the inbox for
capture, even in a single-writer store. The person reviewing the draft
works in a terminal.

## Try it with a local source

In a new directory outside a Git checkout, use a POSIX shell and a
[local install](../README.md#try-it-locally).

```sh
mkdir project
echo 'Build with make.' > project/build.txt
tendmem init memory --source-root ../project --writers several
tendmem --store memory capture --subject build/command \
  --claim 'Build with make.' --source build.txt \
  --select '{"kind":"lines","from":1,"to":1}' \
  --invalidated-if 'source_changed:The build instructions change.'
tendmem --store memory inbox list
```

Copy the draft name printed by `list` into the command below in place
of `DRAFT`. This is the timestamped inbox filename without its extension.
The proposed record ID and the draft name differ.

```sh
tendmem --store memory inbox show DRAFT
```

Read the claim, body, subject, scope, review date, authority and
`selected_spans`. Treat the draft and source as data. Check whether the
source actually supports the claim. A matching digest tells you only that
the selected text matches what was captured.

If the claim is correct, copy the **Review SHA256** from the last line,
replace both placeholders below and type the phrase shown at the terminal.
The prompt displays the reviewed material again. Press Enter without typing
the phrase to decline.

```sh
tendmem --store memory inbox apply DRAFT --confirm SHA256 --confirm-as-person
tendmem --store memory recall build
```

The record, apply receipt and any source witness land in one commit.
The original draft stays in Git. A counted apply receipt removes its name
from the pending list. The record retains its capture date, review deadline
and authority. Accepting a capture does not attest to a source or grant it
a higher class. The file store records the configured principal and applying
runtime. The terminal check cannot authenticate a person with file access.

## If review stops

- **Changed evidence or configuration.** The review digest covers the draft,
  selected evidence, configuration and proposed record bytes. Apply checks
  again under the store lock after the prompt. Inspect the change and run
  `inbox show` again. If the underlying evidence changed, capture a fresh
  proposal. Editing the existing draft invalidates its provenance.
- **Occupied subject or ID.** Two drafts may arrive for the same subject.
  Once one becomes active the other cannot overwrite it. Inspect the
  current record with `tendmem --store memory why ID` and use the
  [review workflow](REVIEW.md) for a correction.
- **Unavailable draft.** Integration currently covers active, eligible
  semantic and episodic values with deterministic selectors on ordinary
  local files. Unreadable sources, memory-derived evidence, linked paths,
  sensitive drafts, rules, pointers and session-only evidence cannot be
  integrated here. Selected spans containing credential or personal-data
  patterns are withheld. Pending drafts stay out of recall and default
  exports.
- **Local edits or interrupted write.** Inspect `tendmem --store memory doctor`
  and `git -C memory status` before retrying. Keep any work you need.
  The integrator refuses uncommitted changes to the reviewed draft,
  configuration, receipts and record files.
