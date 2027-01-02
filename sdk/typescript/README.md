# tendmemory for TypeScript

Read a local memory store, check a claim against its sources and submit
corrections for review. Each call starts the installed `tendmem` executable
without a shell. The Python kernel owns eligibility, authority, framing,
evidence checks and all file writes. There are no runtime npm dependencies.

## Install from this checkout

Use Node 20 or newer, Git and Python 3.10 or newer. From the repository
root, activate a Python virtual environment and run the following commands.

```sh
python -m pip install -e .
npm ci --prefix sdk/typescript
npm run build --prefix sdk/typescript
tendmem init --demo
```

From your Node project run `npm install /absolute/path/to/tendmemory/sdk/typescript`.
Use ESM imports. Keep the environment with `tendmem` on PATH or supply
`{ executable: "/absolute/path/to/tendmem" }` as the second argument to
`new Memory()`. Use the CLI and SDK from the same checkout during 0.x.

## Read the demo

Pass the **Pointer store** path printed by the demo to this program.

```ts
import { Memory } from "tendmemory-sdk";

const memory = new Memory(process.argv[2]);
const result = await memory.get("corvane-approval-status-pointer", { resolve: true });
if (result.entry) {
  console.log(result.frame);
} else {
  console.error(result.reasons);
}
```

The frame shows the pointer label and the register's current value separately.
If the register becomes unreadable, no earlier value fills the gap.

| Method | Result |
| --- | --- |
| `get(id, { resolve, fresh })` | One checked entry and its frame from the same read. A superseded ID can lead to a successor. Use `fresh: true` before acting to require a verified read and resolve pointers. Withheld reads have a null entry and empty frame. |
| `eligible(id)` | Whether this exact ID can be returned now. A successor does not count. |
| `recall(query, options)` | Ranked entries, omitted count and matches, and remaining read budget. Options include `subject`, `path`, `match`, `resolve`, `fresh`, `tokenBudget` and `readBudget`. With `fresh: true`, check `withheld` for matches lacking current evidence. |
| `recallMany(queries, options)` | One `RecallResult` per query, in order, using a single CLI process and shared budgets. |
| `frames(query, options)` | A fresh recall rendered and escaped by the kernel. Preserve the labels and frame boundaries when using this text. |
| `hot()` | Session-start text and a regeneration indicator. |
| `why(id)` | Historical eligibility reasons, source checks and lineage. |
| `whatif(id)` | Read-only forecast of derived IDs that would go stale and dependents that would need review after a retraction. Requires the dependencies module. |
| `turns(session, file, options)` | Inspect an [eligible session quote](../../docs/TURNS.md). Choose `{ list: true }`, `{ query }` or `{ first, last }`. Results are untrusted history. |
| `history({ id, validAt, believedAt })` | A chain, validity on a date or belief at the end of a UTC date. Give an ID or a YYYY-MM-DD date. At most one date is allowed. |
| `pendingDrafts()` | Pending inbox handles without the draft contents. |
| `draftStatus(handle)` | Pending status and decline digest, or a decision with its receipt name. |
| `draftHistory()` | Applied and declined drafts with decision times and receipt names. |
| `check()` | Source comparisons keyed by active record ID. Review dates stay unchanged. |
| `impact(base)` | Selected spans changed from the given Git ref to HEAD in the source repository. |

Use `memory.recall("corvane approval", { subject: "vendor", match: "all" })`
to require both words in the same memory. The default is `match: "any"`.
Use `memory.frames("", { subject: "vendor" })` to browse a subject and its
descendants. Both methods accept the same filters and budgets.

History and explanations can include retired claims and never count as
evidence. Each read sees a fresh store and may update derived check data.
The options object accepts `remote: true` to permit configured remote
readers. They default to offline. An existing `TENDMEM_REMOTE_OFFLINE=1`
continues to take precedence. Use `onWarning` to receive CLI diagnostics.

## Search a batch

With the same `memory` instance, pass 1 to 32 strings of up to 4,096
characters each. The SDK sends a JSON array to the CLI over standard input.

```ts
const batch = await memory.recallMany(["corvane approval", "migration", ""], {
  subject: "vendor", match: "all", resolve: true,
  tokenBudget: 2400, readBudget: 10,
});
for (const row of batch) {
  console.log(row.query, row.results.length, row.omitted, row.reads_left);
}
```

The empty string browses and requires a `subject` or a `path`. Invalid
queries reject the entire batch. Repeated queries and empty results keep
their positions. Each query gets an equal share of the remaining tokens
in `row.token_budget`. Unused tokens carry forward. Source checks and
pointer resolutions draw from one read budget in query order. Check
each entry's `read_state` and any resolved source's status and class.

Both `recall` and `recallMany` honor the store's optional
[hybrid index](../../docs/INDEX.md). A batch checks eligibility once,
builds at most one temporary index and discards it after the call. See
[search](../../docs/SEARCH.md) for ranking rules and the CLI equivalent.

## Propose a correction

Use the **Value store** from the demo. The plan includes current source
spans and binds every target to its file digest. This example flags the
first record whose selected source changed.

```ts
import { Memory } from "tendmemory-sdk";

const memory = new Memory(process.argv[2]);
const plan = await memory.plan("rot");
const target = plan.selection.find(row =>
  row.reads?.some(read => read.outcome === "changed"));
if (target) {
  const batch = await memory.propose("rot", [{
    action: "flag",
    target: target.id,
    base_sha256: target.base_sha256,
    reasoning: "The register changed. Check the approval status.",
    cites: [{ id: target.id, sha256: target.base_sha256 }],
  }]);
  console.log(batch.counts, batch.rejected);
  console.log(await memory.review(batch.run));
}
```

The kernel also runs its own checks and can combine duplicate flags.
`plan()` accepts `lint`, `rot`, `contradiction`, `pattern` and `lineage`. All
but `lint` take runtime proposals. A `pattern` proposal is an `AddProposal`:
a new record's subject and claim resting on spans in at least two files
(a `regex` selector is refused). Pass an optional model name as the third argument to
`propose`. The SDK sends JSON over stdin. A pass commits a proposal run and
receipt even if the gate refuses every item. Check `counts` and `rejected`.
Review decisions, applying changes, confirmation, erasure, scrub and renewal
remain separate kernel operations.

**Local access matters.** This client has the CLI user's permissions,
including access to unlocked sensitive entries. Query text is passed in
process arguments. Keep results and diagnostics out of shared logs and
avoid exposing this object as an agent tool. Use the repository's MCP
server for read-only agent access with closed sidecars.

A failed CLI operation rejects with `MemoryError`. Its `code` can be a
numeric exit status or a transport code such as `ENOENT`. The SDK buffers
up to 16 MiB per output stream. After an interrupted proposal submission,
check the store for a committed run before retrying.

## Verify

From the checkout root with the same Python environment active, run
`python conformance/check.py` and `npm test --prefix sdk/typescript`.
The tests use disposable Git stores and exercise both successful and
refused proposals. They also read stores after the kernel applies reviewed
decisions, renews, erases and scrubs records.

### Check maintenance tasks

`await memory.status(14)` gives [local maintenance counts](../../docs/STATUS.md)
for a 14-day window. Omit the argument for seven days. The result includes
draft, review and configuration counts along with deadlines and the last
completed comparisons. It reads no sources. Display suggested commands as
text and let the person choose what to do.
