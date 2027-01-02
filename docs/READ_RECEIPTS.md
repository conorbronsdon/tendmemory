# Which sessions loaded a memory?

Use `tendmem why <id>` in the store. The **local sessions served** line lists
each session that loaded the record on this machine. With `--json`, the same
list is in `sessions`. A session can appear even if the memory has since
expired. A receipt says the kernel returned a memory. It cannot establish
that an agent relied on it.

## What was saved after that?

A mistake can spread before you correct it. An agent that loaded the old
memory may have saved a new one that repeats it. `tendmem why <id>` also lists
the memories and inbox drafts a session saved after it loaded or saved this
one. With `--json`, the list is in `saved_after`.

Memories that cite the same text or use similar wording come first and say so.
A repeat in quite different words gets no mark, and neither does a draft or a
sensitive memory, so read the rest of the list too.

This list is a place to start looking. A memory being saved later does not
show that it relied on the earlier one. The list leaves out saves made on
another machine, in a shell with no session ID, through MCP, or before Tend
started recording saves. Nothing is hidden or changed. You decide
what to [review and correct](REVIEW.md).

## Try it in a shell

The standard and strict profiles enable `read-receipts`. The minimal profile
leaves it off. To try an identified session in a POSIX shell, run these
commands from a store containing the demo records.

```sh
TENDMEM_SESSION=review-1 tendmem recall corvane
tendmem why corvane-approval-pending
```

Codex supplies `CODEX_THREAD_ID`, which takes precedence over
`TENDMEM_SESSION`. Claude Code's SessionStart hook uses the session ID in the
hook payload and exports it for later shell calls. If you set an ID yourself,
choose a short opaque identifier without private information. The session ID
becomes a local filename and appears in the output of `why`.

To stop recording and displaying receipts, run
`tendmem config set modules.read-receipts off`. Turning the module back on
with `tendmem config set modules.read-receipts on` also makes earlier local
receipts visible again. Setting `TENDMEM_CAPTURE=off` for a call or using
`tendmem session capture-off` suppresses new receipts while capture is off.

## What is recorded

- Successful query recall and hot set loads append one JSON line per
  returned memory to `.local/reads/<session>.jsonl`. This includes the
  Python client's `recall()` and `hot()`. An omitted result, a failed hot
  load, and generating the hot set for a budget check produce no receipt.
  Other reads such as `get`, `why`, and the explorer do not log sessions.
  MCP neither appends to these files nor includes the session lists in
  `why`.
- A successful capture appends one line with `id` and `"saved": true`, for a
  memory saved directly or a draft sent to the inbox. Approving a draft adds
  no line. Lines stay in the order the session made the calls, and that is
  the only order kept.
- Each ordinary row contains `id` and `digest`. The digest is SHA-256 of
  the UTF-8 text frame including its final newline, or the rendered hot
  line without a newline. A pointer always uses its unresolved frame so
  the live answer never contributes to the digest. The log contains no
  query, claim, source text, or timestamp.
- A sensitive row contains **only the opaque record ID**. It has no digest,
  even when this machine can open the sidecar. After erase, the local
  history can still show that a session loaded that ID.
- These files are local and excluded from Git and store exports. They are
  editable, cannot be reconstructed from the store and have no authority
  over eligibility or verification. Delete a session file to forget its
  local history. Anyone who can read your store directory can also see the
  session files.

## If a session is missing

A shell with no session ID leaves no receipt. IDs must be 1–128 ASCII
letters, digits, underscores, dots or dashes, start with a letter or digit,
and contain no consecutive dots. The kernel skips reserved filenames,
trailing dots and IDs that resemble credentials. It also skips tracked
files, paths that Git does not ignore, links, and unavailable destinations.
Local logging is best effort so a read can succeed when the log is
unavailable. An empty list means no local receipt was found.
