# Adapters

Thin command and instruction files over the `tendmem` CLI, one directory per
runtime ([DESIGN.md section 10](../docs/DESIGN.md#mcp-server-local-ui-library-adapters)).
An adapter does three things:

- **Session start.** Loads the hot set through the kernel
  (`tendmem adapter session-start`), which regenerates it from records and
  loads nothing when it cannot. A [source check](../docs/ADAPTERS.md#session-start-source-check)
  flags changes to selected local evidence since the last start. An
  adapter never reads `.derived/INDEX.md` itself.
- **Session close.** Proposes a few captures, each handed the session
  transcript, which restatement taint reads
  ([MODULES.md section 4](../docs/MODULES.md#4-authority)). With no
  transcript only restatement matching is unavailable; every other stamping
  rule still applies.
- **Capture off.** Tells the agent how to turn capture off for the session
  when the user asks.

For Cursor, Copilot CLI and OpenCode, see the
[project skills](../docs/ADAPTERS.md), including curate and review. Every command
an adapter file shows in a `sh` block is run against a demo store by
`tests/test_adapters.py`, so a documented command that stops working fails
the build.

| Runtime | Directory | Transcript | Read-deny for `history/` |
|---|---|---|---|
| Claude Code | [`claude-code/`](claude-code/) | The session hook hands the transcript path to every later call | A `permissions.deny` rule |
| Codex | [`codex/`](codex/) | `tendmem adapter codex-transcript` finds the session's rollout file | Not supported by the runtime; the instruction file asks the agent not to read it |

Point every call at the store with `TENDMEM_STORE` (or `--store`).

For read-only tool access from [OpenClaw](openclaw/), generate an MCP
entry for one explicit store. It has no session hooks or capture tools.
For fresh recall and lookup from a single-user [Hermes](hermes/) CLI
profile, install the optional memory provider.
