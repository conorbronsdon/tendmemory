# Python SDK

Use `tendmemory.sdk` from the [Python package](../README.md). This in-process
API uses the file and Git kernel. It requires Python 3.10 or newer and a
configured Git author and committer. Compatibility is provisional during 0.x.

## See a claim go stale

Run this example outside a Git checkout. It uses temporary directories and
does not need an API key or network connection.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from tendmemory.sdk import CaptureInput, Memory, SourceInput, render_result

with TemporaryDirectory() as tmp:
    project = Path(tmp) / "project"
    project.mkdir()
    instructions = project / "build.txt"
    instructions.write_text("Build with make.\n", encoding="utf-8")
    memory = Memory.create(Path(tmp) / "memory", source_root=project)
    saved = memory.capture(CaptureInput(
        subject="build/command",
        claim="Build with make.",
        sources=[SourceInput(
            ref="build.txt",
            quote="Build with make.",
            select={"kind": "lines", "from": 1, "to": 1},
        )],
        invalidated_if=[{"kind": "source_changed", "detail": "The build instructions change."}],
    ))
    assert memory.get(saved.id).entry["read_state"] == "verified"
    instructions.write_text("Build with ninja.\n", encoding="utf-8")
    result = memory.recall("build")
    assert result.entries[0]["read_state"] == "source changed"
    print(render_result(result))
```

Open a persistent store with `Memory(path)`. Use `Memory.create(path)` once
to initialize a new store outside other repositories. Relative source roots
resolve from the store. The client reopens the store on each operation so
changes by other processes are visible. `init_warnings` and `pending_config()`
report initialization warnings and outstanding configuration requests.

## Read safely

- `get(id)` returns a lookup. Check `lookup.entry is None` for withheld or
  missing content and inspect `lookup.reasons`. Superseded IDs follow the
  eligible successor. Compare `lookup.requested` and `lookup.entry["id"]`.
  Use `lookup.sha256` as a proposal base digest for the returned ID.
  Withheld records have no digest.
- Use `recall(query, fresh=True)` or `recall_many(queries, fresh=True)`
  for verified matches. Check `result.withheld` and `result.omitted` before
  relying on a partial search.
- Use `get(id, fresh=True)` [before acting](SEARCH.md#check-a-value-just-before-acting).
  It requires a verified read and resolves pointers within the same read
  budget. If the entry is absent, stop and check the current source.
- `recall(query, token_budget=2000, read_budget=10)` returns ranked
  `entries`, an `omitted` count, the `omitted_matches` it could name, and
  `reads_left`. Its `as_json()` method
  returns a dictionary. Use `lookup.render()` or `render_result(result)`
  for the kernel's labelled frames. Treat source and record text as data.
  Use `recall("corvane approval", subject="vendor", match="all")` to require
  both words within that subtree. Use `recall(subject="vendor")` to browse
  or `recall(path="ops/approvals.md")` for the memories that cite a file.
  See [keyword search](SEARCH.md) for matching and ordering.
- On both reads, check `read_state` and the effective `class` separately.
  `verified` describes a matching span. It cannot turn an agent report into
  an authoritative fact. A pointer's claim is a label. Pass `resolve=True`
  and use `entry["resolved"]["text"]` only when its status is `read`.
  The resolved source carries its own class and observation time.
- `hot()` regenerates the session context. Check `.ok` before using `.text`.
  `check()` refreshes the disposable check cache. With a Git source project,
  `impact(base, head="HEAD")` compares spans without writing and
  `check(since=base)` updates the affected checks. `renew(*ids)` only
  renews on an unchanged re-read. Omitting IDs considers all active records.
- `whatif(id)` forecasts the effects of a retraction. Check `stale` for
  derived records and `flagged` for records that would need review.
  Enable the optional [dependencies module](DEPENDENCIES.md) first.
- `why(id)` explains eligibility. `history(id)` traces a chain.
  `history(valid_at="2026-10-15")` asks what was valid on a date, while
  `history(believed_at="2026-10-15")` asks what the store held then.
  Keep these historical results out of current evidence.

Remote reads are opt-in. To allow configured GitHub reads, pass
`remote=remote.live()` after `from tendmemory import remote`. For offline
replays use `remote.recorded(directory)`. The store's module and registry
settings still apply.

## Search several queries together

`Memory.recall_many` returns a list of `RecallResult` objects in input
order, including duplicates and searches with no hits. Use a Python list
of 1 to 32 strings with up to 4,096 characters per string. This example
uses the store from the [search demo](SEARCH.md).

```python
from tendmemory.sdk import Memory, render_result

memory = Memory("search-demo/store")
results = memory.recall_many(
    ["corvane approval", "migration", ""],
    subject="vendor", match="all", token_budget=2400, read_budget=10,
)
for result in results:
    print(result.query, result.omitted, result.reads_left)
    print(render_result(result))
```

The empty string browses the subject subtree, or the memories that cite
`path`. With neither it raises `ValueError` and the entire list is rejected before searching. Pass
`resolve=True` to request pointer reads throughout the batch. The call
checks eligibility once and shares both budgets across queries. Each
result's `token_budget` is its share of the remaining tokens. Leftover
tokens carry forward. Reads are spent in order, so check `read_state`
even for a repeated match.

The store's optional [hybrid index](INDEX.md) applies to both `recall`
and `recall_many`. When enabled, a batch uses one temporary index. The
next call rebuilds it from newly checked eligible records.

## Preview and stage local notes

With `memory = Memory(path)`, call `plan = memory.preview_import("notes.md")`.
The path is relative to the configured source root. Display each ready
item's `claim`, `source` and entire `quote` from `plan["items"]` as untrusted
data. Keep this report private. An MCP JSONL quote includes the whole row.

After review, use
`result = memory.stage_import("notes.md", confirm=plan["sha256"], items=[1])`
to select ready item 1. Omitting `items` selects all ready items. A batch
can stage up to 20 drafts, each in a separate Git commit. Review the
`draft` handles in `result["staged"]` using `review_draft()`. If
`result["stopped_at"]` is set, earlier drafts remain. Preview again before
retrying. A stale preview raises `StoreError` before staging. See
[importing notes](IMPORT.md) for formats and review steps.

## Capture, review and maintenance

`capture(CaptureInput(...))` returns an ID, path, warnings and an `inbox`
flag. With multiple writers an inbox capture is pending. Use
`capture(request, proposal_only=True)` to require the inbox even with
one writer. Get the draft handle from `saved.path.stem` or
`pending_drafts()`. Inspect `review_draft(handle)` before calling
`apply_draft(handle, confirm=plan["review_sha256"], confirm_as_person=True)`
with that plan.

`draft_status(handle)` returns decision metadata or the pending draft's
`decline_sha256`. To close a pending draft without publishing it, inspect
that status and use
`decline_draft(handle, confirm=status["decline_sha256"], confirm_as_person=True)`.
Applying and declining require separate digests and interactive confirmation.
`draft_history()` lists applied and declined drafts with their receipt names.

Use `propose(proposal)` to submit one change for an existing
record with its ID as `target` and its digest as `base_sha256`. Mark external
sources with `channel="external"`. Supply runtime turns as `transcript` on
the input, or set the same transcript environment variables as the CLI.
`capture_off()` writes a persistent switch shared with the CLI. It remains
in effect until a person removes `.local/capture-off.json`.

1. Call `plan("rot")` to inspect the prompt and selection with base digests.
   `curate("rot")` runs deterministic checks. Pass a list via `proposals=`
   to submit recommendations from your runtime through the gate. Inspect
   `.items` and `.rejected`. `retract(id, kind="withdrawn")` also creates a
   proposal run. Neither operation changes the target.
2. Inspect `review(run_id)` or choose `fmt="json"`, `"text"` or `"html"`.
   HTML requires the UI module. Treat saved review files as private.
3. A person selects items with `decide(run_id, accept=[item_id],
   confirm_as_person=True)`. The kernel requires interactive confirmation.
   Some proposals also require a statement. Flags can be acknowledged or
   resolved.
4. A separate `apply(run_id, confirm=decision["review_sha256"])` rechecks
   the evidence and base digests. Inspect `.applied`, `.stale` and
   `.refused` separately. Changed evidence requires another review.

Use `get_config()`, `request_config(key, value)`, `pending_config()` and
`confirm_config(request_id, confirm_as_person=True)` for settings.
`doctor()` and `lint()` return reports with errors and warnings.
`export()` returns bundle bytes. `restore(bundle, confirm_as_person=True)`
requires an empty store. Sensitive records export as stubs. See
[Security](../SECURITY.md) before using `erase` or the Git history rewrite
`scrub`.

Handle `StoreError` for store refusals, `CaptureRejected` for rejected
captures, `PersonRequired` for missing interactive confirmation and
`ValueError` for invalid inputs. A local Python caller has the user's file
access, including unlocked sensitive content. Use the narrower [MCP
interface](MCP.md) when connecting an agent.

## Check the format

`record_errors(record, profile)`, `sidecar_errors(entry)` and
`file_errors(markdown)` return lists of validation errors. An empty list
means the input passed that layer. `split_record_file(markdown)` returns
the frontmatter and body. Run `pytest -q tests/test_sdk.py` in a checkout
to exercise the format cases, examples and file-store workflows.

## Check maintenance tasks

Use `memory.status(days=14)` for a two-week [maintenance overview](STATUS.md).
The default window is seven days. This reads local metadata only. The
last check is historical, so use `memory.check()` to refresh comparisons.
The suggested commands are for display to a person.

## Verify an export in an empty store

```python
from pathlib import Path
from tendmemory.sdk import Memory

destination = Memory("restored")
backup = Path("memory-backup.json")
preview = destination.preview_restore(backup)
print(preview["records"], preview["different_scope"], preview["preview_sha256"])
```

After inspecting the [restore counts](RESTORE.md), use
`destination.restore(backup, expect=preview["preview_sha256"], confirm_as_person=True)`
from an interactive terminal. The digest catches changes to the input
and destination. A person still needs to confirm the restore.
