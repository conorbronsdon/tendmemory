# Connect an agent over MCP

A local client can start `tendmem` as a subprocess and ask about a single
store. No extra package, listening port or model key is needed. The default
server offers four read tools. [Request mode](#let-an-agent-submit-requests)
adds three tools for proposals and configuration.

## Try the demo first

1. Install [tendmemory](../README.md) and run `tendmem init --demo`.
2. Copy the absolute path printed beside **Pointer store**.
3. Add the server to your client. Replace both paths with absolute paths.
   Use `command -v tendmem` or `(Get-Command tendmem).Source` in PowerShell
   to find the executable.

For clients using an `mcpServers` JSON configuration, merge this entry
into your existing configuration.

```json
{
  "mcpServers": {
    "tendmemory": {
      "command": "/absolute/path/to/tendmem",
      "args": ["--store", "/absolute/path/to/pointer-store", "mcp"],
      "env": {"TENDMEM_REMOTE_OFFLINE": "1"}
    }
  }
}
```

For Codex, add this section to `~/.codex/config.toml`.

```toml
[mcp_servers.tendmemory]
command = "/absolute/path/to/tendmem"
args = ["--store", "/absolute/path/to/pointer-store", "mcp"]

[mcp_servers.tendmemory.env]
TENDMEM_REMOTE_OFFLINE = "1"
```

Restart the client and ask it to **use tendmemory recall with query
"Corvane Hosting" and resolve set to true, then report the approval status
and cite the register**. The demo's final register shows Approved. The
returned frame separates the register row from the pointer's label.

## Pick a store

Replace the example store path and restart the client. The standard preset
has the module on. For a minimal store, run
`tendmem --store PATH config set modules.mcp-server on`. To stop reads on a
running server, set the same key to `off`. Each call reopens the store and
checks the module. An unapproved configuration blocks access. Run
`tendmem --store PATH doctor` to investigate.

Connect only a client you trust with the store's contents, including old
claims and source spans. A client may forward results to its model provider.
Sensitive sidecar entries stay closed even if this machine can open them.
History can still show stub metadata. The server withholds results matching
the kernel's credential patterns. These patterns cannot detect every secret.

The examples keep GitHub reads offline. Remove the offline setting to allow
the same remote reads as the CLI, subject to store settings and the server
process's environment. Local source checks work either way. Reads may update
disposable check and review files in `.derived/`. They do not change records,
tracked files or settings.

## Read tools

| Tool | Arguments | What the agent receives |
| --- | --- | --- |
| `recall` | `query` (the question plus likely synonyms), optional `subject`, `path`, `match` and booleans `resolve` and `fresh` | Eligible matches in the kernel's ranked frames with authority and current read states. |
| `get` | `id`, optional booleans `resolve` and `fresh` | One current frame, following supersession to an eligible successor. |
| `why` | `id` | Eligibility, source comparisons, dependencies and lineage. |
| `history` | An `id`, one date, or both | A chain, records valid on `valid_at`, or records held at the end of `believed_at` in UTC. Use YYYY-MM-DD. |

Use `recall` with `"fresh": true` to withhold unverified matches and read
pointer targets now. Treat any withheld count as a partial search.

Before acting on a saved value, call `get` with `"fresh": true`. This
[checks the evidence](SEARCH.md#check-a-value-just-before-acting) and
resolves pointers. On refusal, the tool returns an error without the
claim or proposal digest. Check the current source or ask the user.

Resolution defaults to false. A pointer label cannot answer a question
about the value. If resolution fails, follow the frame's instructions to
ask or say the value is unknown. Both `why` and `history` may include retired
information. Their output is historical and grants no authority.

### Search or browse a subject

Send these `recall` arguments to find records about café access in one
project. Both words must appear somewhere across a memory's subject,
entities and claim. Omit `match` or set it to `"any"` to accept either word.

```json
{"query": "café access", "subject": "projects/paris", "match": "all"}
```

Queries accept up to 1,024 characters. Matching ignores case and recognizes
equivalent Unicode spellings, including decomposed accents. Accents still
matter, so `cafe` and `café` are different words. The returned claim keeps
the spelling in the record.

To browse the same project, pass the required `query` key with an empty
string and a valid subject. Whitespace or punctuation alone is invalid.

```json
{"query": "", "subject": "projects/paris"}
```

Before editing a file, send its path the same way to see which memories
cite it. Give it as the memory does, from the source root.

```json
{"query": "", "path": "ops/approvals.md"}
```

The subject filter includes `projects/paris` and `projects/paris/access`
and excludes `projects/paris-office`. Use an ASCII path of up to 160
characters. Capitalization and one trailing slash are optional. Wildcards
are invalid. The same eligibility, source checks and recall budgets apply
to browsing and searching.

### Transport

The transport is newline-delimited UTF-8 JSON-RPC over stdio. Starting
`tendmem --store PATH mcp` directly waits for a client handshake. The
server accepts one request at a time, with a 128 KiB line limit and a
65,536-character result limit. Oversized results are withheld in full.
Close stdin to stop the server.

## Let an agent submit requests

For a trusted local agent, append `"--allow-requests"` after `"mcp"` in the
argument list. Restart the client. This opts into three additional tools.
They may write ordinary text to the store's Git history. Keep sensitive
material out of requests. Config changes that add protection can take
effect immediately. The server never exposes a review, apply, attest,
erase, scrub or confirmation tool.

- **capture** takes `subject`, `claim`, `ref` and `select` plus an optional
  exact `quote`. The kernel reads the selected local span. Even in a
  single-writer store, the result is an [inbox draft](INBOX.md).
  It stays out of recall until a person reviews and integrates it.
- **propose** takes `target`, `base_sha256` from the latest `get` frame,
  `reasoning`, the matching local `ref` and `select`, and an exact current
  `quote`. Without `replacement` it raises a flag. With `replacement` it
  requests a successor claim. The gate can refuse or downgrade it to a flag.
  Inspect the returned run with [review](REVIEW.md).
- **config** with no arguments returns three effective protections.
  Pass `module` and a boolean `enabled` to request a change to `authority`,
  `source-registry` or `sensitive-sidecar`. Dependency checks still apply.
  A reduction remains pending until a person confirms it separately.
  These three switches do not report the store's [subject policy](SUBJECT_POLICY.md).
  An approved policy still applies to draft captures. Review and change
  subject rules locally with `tendmem subjects` and `tendmem config`.

For example, after the [build instructions walkthrough](EXPLORER.md), use
these capture arguments on a fresh store with the same source root.

```json
{
  "subject": "build/command",
  "claim": "Build with ninja.",
  "ref": "build.txt",
  "select": {"kind": "lines", "from": 1, "to": 1},
  "quote": "Build with ninja."
}
```

Capture and propose honor the session capture switch. Both are local-only.
MCP does not record read receipts or expose local session identifiers.
