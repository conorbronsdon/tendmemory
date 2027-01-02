# Review a capture in the inbox

An agent can suggest a memory without making it available to recall.
A store created with `--writers several` routes captures to the inbox.
An [MCP client](MCP.md) with requests enabled also uses the inbox for
capture, even in a single-writer store. The person reviewing the draft
works in a terminal.

| What you want to do | Command |
|---|---|
| Find waiting drafts | `tendmem inbox list` |
| Check the evidence before adding a memory | `tendmem inbox show DRAFT` |
| Check a decision or get a decline digest | `tendmem inbox status DRAFT` |
| Find earlier decisions and receipts | `tendmem inbox history` |

Run these commands from the store directory, or add `--store PATH` before
`inbox`. Add `--json` to `list`, `status` or `history` for machine-readable
metadata. None of these three commands displays claims or evidence.

## Try it with a local source

In a new directory outside a Git checkout, use a POSIX shell and a
[local install](INSTALL.md).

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

When `claim_details` appears, the claim states a number, date, version or
code name that the selected text does not contain. `capture` prints the same
note as a warning, and `tendmem review` shows it beside a proposed claim. It
refuses nothing, and its absence does not mean the source supports the claim:
ordinary words are not compared, and nothing is said when a source's text was
not kept. For a sensitive record the note names no detail.

A note is often harmless. Of the repository's made-up records, 11 of 39 get
one. Three of those are planted wrong claims. The other eight leave out of
the quote something the claim rightly says, usually a date or a release
number. Run `python eval/tools/claim_details.py` in a checkout to list them.

If a replaced memory once held the same claim, the plan includes a
`warning` that names it and its replacement. A fact can change back, so this
does not block you. Check the source before you accept.

When `similar_memories` appears, it lists up to three memories that cite the
same text or share many of the claim's words, whatever their subject. Each
entry says whether that memory is active or was replaced, and why it is
listed. Use it to spot a repeat or a conflict that a different subject would
hide. It is for your information: it refuses nothing, and the review digest
does not cover it. Similar words do not mean the claims agree, a reworded
repeat can be missed, and sensitive memories are never listed.
[Guided capture](SELECTORS.md) prints the same list before you save.

If the claim is correct, copy the **Review SHA256** from the last line,
replace both placeholders below and type the phrase shown at the terminal.
The prompt displays the reviewed material again. Press Enter without typing
the phrase to cancel. The draft stays pending.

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

## Decline a draft

If the claim is wrong, duplicates another proposal or cannot be checked,
close that draft without making it a memory. First verify the exact draft
name. You can use `show` to read a reviewable proposal, or go straight to
`status` for a sealed, expired or malformed draft.

```sh
tendmem --store memory inbox status DRAFT
```

For a pending draft, copy **Decline SHA256** from the last line into the
command below. The digest is specific to declining that draft, its committed
bytes and the current configuration. A digest from `show` cannot authorize a
decline. A decline digest cannot authorize `apply`.

```sh
tendmem --store memory inbox decline DRAFT --confirm SHA256 --confirm-as-person
tendmem --store memory inbox history
```

At the terminal, type `decline DRAFT` with the exact name shown. Declining
requires no access to the original source or decryption key. It works with
an ordinary committed draft file even when the JSON cannot be parsed. The
tool checks the digest again under the store lock after the prompt.

**Declining is final for this draft.** Only a receipt is committed. It
records the draft name, review digest, principal, runtime and time. The
original draft stays in Git and any encrypted entry stays sealed. This
does not erase data or block a future capture. If you change your mind,
capture a fresh proposal with a new draft name.

After either decision, `status` and `history` show the result and receipt
filename. Only receipts that pass the store's Git audit count. If the
history looks incomplete, run `tendmem --store memory doctor`.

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
  patterns are withheld. Pending and declined drafts stay out of recall
  and default exports.
- **Local edits or interrupted write.** Inspect `tendmem --store memory doctor`
  and `git -C memory status` before retrying. Keep any work you need.
  The integrator refuses uncommitted changes to the reviewed draft,
  configuration, receipts and record files.
