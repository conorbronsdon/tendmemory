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
- `recall(query, token_budget=2000, read_budget=10)` returns ranked
  `entries`, an `omitted` count, and `reads_left`. Its `as_json()` method
  returns a dictionary. Use `lookup.render()` or `render_result(result)`
  for the kernel's labelled frames. Treat source and record text as data.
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
- `why(id)` explains eligibility. `history(id)` traces a chain.
  `history(valid_at="2026-10-15")` asks what was valid on a date, while
  `history(believed_at="2026-10-15")` asks what the store held then.
  Keep these historical results out of current evidence.

Remote reads are opt-in. To allow configured GitHub reads, pass
`remote=remote.live()` after `from tendmemory import remote`. For offline
replays use `remote.recorded(directory)`. The store's module and registry
settings still apply.

## Capture, review and maintenance

`capture(CaptureInput(...))` returns an ID, path, warnings and an `inbox`
flag. With multiple writers an inbox capture is pending. Use
`capture(request, proposal_only=True)` to require the inbox even with
one writer. Get the draft handle from `saved.path.stem` or
`pending_drafts()`. Inspect `review_draft(handle)` before calling
`apply_draft(handle, confirm=plan["review_sha256"], confirm_as_person=True)`
with that plan. Use `propose(proposal)` to submit one change for an existing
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
