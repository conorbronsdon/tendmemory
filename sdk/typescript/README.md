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
| `get(id, { resolve })` | One checked entry and its frame from the same read. A superseded ID can lead to a successor. Withheld reads have a null entry and empty frame. |
| `eligible(id)` | Whether this exact ID can be returned now. A successor does not count. |
| `recall(query, options)` | Ranked entries, omitted count and remaining read budget. Options include `resolve`, `tokenBudget` and `readBudget`. |
| `frames(query, options)` | A fresh recall rendered and escaped by the kernel. Preserve the labels and frame boundaries when using this text. |
| `hot()` | Session-start text and a regeneration indicator. |
| `why(id)` | Historical eligibility reasons, source checks and lineage. |
| `history({ id, validAt, believedAt })` | A chain, validity on a date or belief at the end of a UTC date. Give an ID or a YYYY-MM-DD date. At most one date is allowed. |
| `check()` | Source comparisons keyed by active record ID. Review dates stay unchanged. |
| `impact(base)` | Selected spans changed from the given Git ref to HEAD in the source repository. |

History and explanations can include retired claims and never count as
evidence. Each read sees a fresh store and may update derived check data.
The options object accepts `remote: true` to permit configured remote
readers. They default to offline. An existing `TENDMEM_REMOTE_OFFLINE=1`
continues to take precedence. Use `onWarning` to receive CLI diagnostics.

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
`plan()` accepts `lint`, `rot` and `contradiction`. Only the latter two take
runtime proposals. Pass an optional model name as the third argument to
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
