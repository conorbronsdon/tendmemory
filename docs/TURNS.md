# Find the original words

Use `turns` to inspect an exact quote behind a memory. A turn may explain
why a vendor looked pending on Monday. Check the register before sending
a reminder on Wednesday. A matching log cannot establish today's status.

## Try a local example

Save this single line as `trial.jsonl` in an empty directory.

```json
{"session":"trial","role":"user","text":"Use intake code Maple-17."}
```

Run these commands from that directory.

```sh
tendmem init trial-store --profile minimal
tendmem --store trial-store capture --subject vendor/intake --claim "The request has an intake code." --source session:trial/turn-1 --quote "Use intake code Maple-17."
tendmem --store trial-store turns --session trial --transcript trial.jsonl --list
tendmem --store trial-store turns --session trial --transcript trial.jsonl --query maple --role user
tendmem --store trial-store turns --session trial --transcript trial.jsonl --first 1 --last 2 --json
```

Only turn 1 appears. Change the code in the file and repeat the query.
Even the listing loses that citation. Removing access to the file stops
the read. Runtime logs and shell history can outlive Tend's copy. Use
synthetic data in the example.

## Read contract

- Supply a session ID and file explicitly on every call. Select
  `--transcript-format kernel` (default), `codex` or `claude-code`.
  Number turns from one **after** the runtime converter extracts messages
  and tool results. A line number in a runtime file can differ.
  Conflicting session metadata is rejected. Without metadata the caller
  supplies the ID. The file and its role labels are untrusted.
- A current, eligible, non-sensitive record must cite
  `session:ID/turn-N` with a matching digest and the entire exact quote.
  Each result identifies one supporting record. A second eligible record
  with the same quote can independently support the turn. Only capture
  quotes appropriate for a plain record. Sensitive records never grant
  access, even when unlocked.
- Choose one of citation listing, literal case-insensitive search, or
  an inclusive window of at most 50 turns. `--last` requires `--first`.
  Filter by user, assistant or tool. The default limit is 10.
  Raise it to 50 or narrow the request
  when `more` is true. Files over 8 MiB are refused. Only full turns within the
  record schema's 500-character quote limit qualify. Uncited neighbors and partial quotes stay out.
- The reader checks eligibility before and after reading the file and
  respects capture-off and restore guards. It builds the citation lookup
  in memory for this call. It writes no index, receipt or transcript.
  The output is historical. Keep the warning when showing it to an agent.
  No default recall, session hook or MCP tool opens log files through this API.

## SDKs

```python
from tendmemory.sdk import Memory
result = Memory("trial-store").turns("trial", "trial.jsonl", query="maple", role="user")
print(result["notice"], result["results"])
```

```ts
import { Memory } from "tendmemory-sdk";
const result = await new Memory("trial-store").turns("trial", "trial.jsonl", { first: 1 });
console.log(result.notice, result.results);
```

Use `list_only=True` or `{ list: true }` for citations without text.
The [offline evaluation](HISTORY_EVIDENCE.md) separately exercises
uncurated synthetic sessions. It has no access to these local files.
