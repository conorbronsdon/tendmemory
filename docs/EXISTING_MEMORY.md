# Move an existing memory into Tend

You may already have a memory: a folder of notes an agent keeps, an export
from another tool, or a long rules file. This guide covers moving it in
without treating old notes as checked facts.

Plan to bring over less than you have. Each memory needs a subject, a
claim, a source that supports it and a date to look again. A note that
can't fill those in is better left where it is.

## Decide where each note goes

| The old note is… | Put it… |
|---|---|
| A rule the agent must follow | In your project's instruction file, such as `AGENTS.md`. A `procedural` memory needs a person to confirm its exact wording, one at a time, and it leaves recall at its review date. |
| A fact another file already states | In a memory that cites that file, not the old note. Tend can then tell you when the file changes. |
| A value that changes often | In a [pointer](SELECTORS.md), so the current value is read each time. |
| A fact only the old note states | In a memory that cites the note, with `--stance reported`. |
| Out of date, a duplicate or an index of links | Nowhere. |

For a small set of short notes, start with [`tendmem import`](IMPORT.md).
It previews every item, stages the ones you choose in the inbox and labels
them untrusted. It turns each paragraph or list item into one claim, takes
up to 50 files at a time and never brings in rules. For anything larger,
use the two stages below.

## Why it takes two stages

An agent has to read a note to decide what it says. When a runtime adapter
gives Tend the session's transcript, a capture is stamped `untrusted` if its
claim shares 40 or more characters with outside content the session read, or
if a quote of 12 or more appears there. With the adapters Tend ships,
for Claude Code and Codex, outside content includes **everything a shell
command prints** and the output of subagents and MCP tools. Claude Code's
own Read and Grep tools count as local.

A transcript written in Tend's own `kernel` format names each tool turn's
`channel`. Shell output on the `shell` channel counts as local there unless
the turn has `"external": true`, and so does a turn on `local_command`,
`local_file`, `file_read` or `edit`. Any other channel already counts as
outside content, and so does a turn whose `ref` is a web address.

So a session that ran `cat` on the old notes, or had subagents sort them,
usually can't then capture them as its own work. You will see this warning.

```text
warning: stamped untrusted: the claim or a quote traces to external content this session read (restatement taint)
```

That is the check working: the session is repeating what it read. It only
matches text, so **a short or reworded claim can get past it**. The answer to
both is to put a person's review between reading the notes and saving them.

## Stage 1: write a ledger

Have the agent read the notes and write one JSON object per line to a file
outside the store. Nothing is captured yet.

```json
{"subject": "project/build/command", "claim": "The project builds with make.", "source": "notes/build.md", "select": {"kind": "lines", "from": 3, "to": 3}}
{"subject": "vendor/acme/rate-limit", "claim": "Acme allows 60 requests a minute.", "source": "notes/acme.md", "select": {"kind": "heading", "heading": "Limits"}}
```

- `source` is a path under the store's `source_root`. `select` picks the
  [lines, heading or table row](SELECTORS.md) that support the claim.
- Every line is captured as outside content and labelled `untrusted`, unless
  you list its subject when you run stage 2. The ledger has no field for
  this, so the agent that wrote it can't decide it.

Stop the agent, then read the ledger yourself, beside the notes it cites.
Stage 2 captures the ledger and the notes as they are when it runs, so
nothing may change them after you start. **The script doesn't detect a note
or ledger that changed between your review and the load.** If one did, review
it again. For each line:

1. Check that the claim says what its source says, and remove lines you
   don't need.
2. Read **all the text the selector covers**, not only the claim. Stage 2
   commits the subject, the claim, that text and the source path to Git,
   where a later retraction does not remove them. All four must be safe for
   everyone who can read the store and its history. Take out any line that
   holds a credential or a private detail. If you need a private fact,
   [capture it by hand](#capture-a-private-fact-by-hand) instead.
3. Write down the subjects of facts you know came from your own work. **List
   a subject only if every line that uses it is your own work, and so is all
   the text its selector covers.** One outside sentence in that text rules it
   out: narrow the selector or don't list the subject. Who wrote
   the note doesn't settle it: an agent's summary of a web page, an email or
   a tool's output is still outside content. If this note is the only place
   you have seen the fact, don't list it.
4. Look for claims that contradict each other. Old notes often keep both
   the first decision and its replacement.

### Capture a private fact by hand

Delete the line from the ledger first, so the script can't load it. Then
use a text editor to save the details as `private.json`, outside the store
and the project, in a folder only you can read.

```json
{
  "subject": "personal/pat/appointments",
  "claim": "Pat Example sees Dr. Sample on Fridays.",
  "sources": [
    {"external_source": "notes/clinic.md", "select": {"kind": "lines", "from": 3, "to": 3}}
  ],
  "invalidated_if": ["source_changed:The cited note changes."]
}
```

Run this in your own terminal, then delete `private.json`.

```sh
tendmem --store memory capture --sensitive --fields-file private.json --stance reported
```

Use `external_source` for a note, or `source` for your own work. A source
can also have a `quote`. The file can add a `body` and a list of `entities`.

`--sensitive` keeps the subject, claim, quote and source path out of the
store's Git history. They go in an encrypted file under `.sidecar/`, which
Git ignores, and `tendmem erase` can destroy it. Git gets a stub with a
random id, dates and labels. `erase` needs that id. The capture prints it, and
a recall that finds the entry shows it after `memory`, here `s-na0uv9d3cjap`.

```text
[memory s-na0uv9d3cjap | REPORTED, UNTRUSTED SOURCE | verified | sensitive]
```

Check the text under that line before you erase the entry. The key is kept outside the store, in your
system's keyring or in a key directory if there is none. Anyone who has both
the key and `.sidecar/` can read the entry.

It covers only the store. The old note keeps its text, and so does your
project's Git history if the note was committed there.

**Keep the private text in the file, not in the command.** The same details
given as `--claim`, `--subject` or `--external-source` can show in the
machine's process list and audit logs, and stay in your shell's history.
Deleting `private.json` doesn't wipe it from the disk, a backup or a synced
folder.

This runs as written on the standard profile, for a note under the store's
`source_root`. A strict store must also be
told who may read the memory, so add `--reader owner` with your reader's
name. On the minimal profile the command is refused and saves nothing.
Don't use it on a store made with `--writers several`: the capture becomes
an inbox draft that `tendmem inbox apply` can't accept, so it never reaches
recall.

## Stage 2: capture from the ledger

Run this step yourself, in a new terminal your agent didn't open. With no
session transcript the restatement check can't run. Your review of the
ledger takes its place, so list only subjects you are sure of.

This script suits the minimal and standard profiles. For a strict store,
add `"--reader", "owner",` after `"capture",`, with your reader's name.

Save this script outside the store as `load_ledger.py`.

```python
import json
import os
import subprocess
import sys

AGENT = {"TENDMEM_TRANSCRIPT", "TENDMEM_TRANSCRIPT_FORMAT", "TENDMEM_SESSION",
         "TENDMEM_RUNTIME", "CODEX_THREAD_ID"}
if AGENT & set(os.environ):
    sys.exit("This terminal belongs to an agent session. Open a new one.")
store, ledger, *own = sys.argv[1:]  # own: subjects used only for your own work
with open(ledger, encoding="utf-8") as lines:
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            note = json.loads(line)
            if not all(isinstance(note[key], str) for key in ("subject", "claim", "source")):
                raise TypeError
            source = "--source" if note["subject"] in own else "--external-source"
            command = [
                "tendmem", "--store", store, "capture",
                "--subject", note["subject"], "--claim", note["claim"],
                source, note["source"], "--select", json.dumps(note["select"]),
                "--stance", "reported",
                "--invalidated-if", "source_changed:The cited note changes.",
            ]
        except (KeyError, TypeError, ValueError):
            sys.exit("Line %d is not a complete ledger line. Earlier lines were saved." % number)
        if subprocess.run(command).returncode:
            sys.exit("Stopped at line %d. Earlier lines were saved." % number)
```

**Check each subject you type after `ledger.jsonl` before you press Enter.**
Those are the ones you listed as your own work. A wrong one that is also in
the ledger turns an outside fact into your own report (`agent_report`), and
nothing warns you. One that matches no line is ignored, also without a
message, and its fact stays `untrusted`.

```sh
python load_ledger.py memory ledger.jsonl project/build/command
```

Afterwards, recall each fact you listed, for example with
`tendmem --store memory recall build`. The label of your own work says
`agent_report`, and an outside fact says `UNTRUSTED SOURCE`.

- `--stance reported` records that someone said this, not that the agent
  established it. Leave it out only for a claim you checked against a
  source other than the old note.
- Each capture is its own Git commit. If the script stops, fix or remove
  that line, delete the lines above it and run the rest. A subject that is
  already saved is refused, never overwritten.
- **If the store was made with `--writers several`, nothing is in recall
  yet.** Each line prints `captured inbox proposal` and waits as a draft.
  [Review and apply each one](INBOX.md) before the steps below. Don't load a
  line twice: a waiting draft doesn't block a second copy. Drafts are in Git
  too, even ones you decline.
- The script stops if the terminal carries an agent session's settings:
  `TENDMEM_TRANSCRIPT`, `TENDMEM_TRANSCRIPT_FORMAT`, `TENDMEM_SESSION`,
  `TENDMEM_RUNTIME` or Codex's `CODEX_THREAD_ID`. Open a new terminal. Don't unset them inside the session
  that read the notes: its captures could then be stamped as its own work,
  which is what the check exists to prevent.
- An agent session without Tend's adapter may set none of these, so the
  script can't notice it. Open the terminal yourself.

### Correct a wrong label

A label can't be edited. If a fact was loaded with the wrong one, withdraw it
and capture it again. The withdrawal needs your review, and it needs the
memory's id, which recall shows after `memory`.

```sh
tendmem --store memory retract vendor-acme-rate-limit --withdrawn --reason "Loaded with the wrong label."
tendmem --store memory review --batch
```

Use `--withdrawn`, not `--never-true`: the claim may be right, and only its
label was wrong. Accept the change in the review. Then put the fact's line
alone in a new ledger and reword its claim, because a withdrawn claim is never
captured again in the same words. Run the script again on that ledger, with
its subject listed or not as it should have been.

## After the load

1. Run `tendmem --store memory lint` and `tendmem --store memory check`, and
   fix what they report.
2. Look for memories that disagree. Recall returns both sides, and each can
   read as verified because each one's own source is unchanged. The
   `contradiction` curator looks for these pairs, but it is **off by
   default**. Turn it on and run it once.

   ```sh
   tendmem --store memory config set curators.contradiction on
   tendmem --store memory curate contradiction --plan
   ```

   The kernel runs no model. Give the plan to an agent you trust with these
   memories, then [submit and review its flags](REVIEW.md). One plan may not
   fit a large store. It lists what it did not reach.
3. Mark very few memories hot. The [session startup budget](HOT.md) is 100
   lines, and a set over budget loads nothing.
4. Keep the old notes where they are. The new memories cite them, so moving
   or deleting a note makes its memories unverifiable. If the notes aren't in
   Git yet, check whole files for credentials and private details before you
   commit them. Leaving a line out of the ledger doesn't clean its note.
