# Codex adapter

An instruction file and custom prompts over the `tendmem` CLI.

## Install the plugin

1. [Install the CLI](../../docs/INSTALL.md) so that `tendmem` is on your
   PATH, and create a store outside your project's repository
   (`tendmem init ~/memory/myproject --scope project`).
2. Set the store in `~/.codex/config.toml`, with its absolute path:

   ```toml
   [shell_environment_policy.set]
   TENDMEM_STORE = "/absolute/path/to/store"
   TENDMEM_RUNTIME = "codex"
   ```

3. Add the plugin and start a new session:

   ```
   codex plugin marketplace add conorbronsdon/tendmemory
   codex plugin add tendmemory@tendmemory
   ```

The plugin adds five skills: `tendmem-start`, `tendmem-close`,
`tendmem-off`, `tendmem-curate` and `tendmem-review`. Type `$` to pick one.
They run only when you ask, so begin a session with
`$tendmemory:tendmem-start`. The plugin has no hooks and no MCP server,
because a Codex plugin cannot ask where your store is. To add the MCP tools, follow
[the MCP guide](../../docs/MCP.md).

## Install by hand

1. [Install the CLI](../../docs/INSTALL.md)
   (`pipx install git+https://github.com/conorbronsdon/tendmemory`) and create
   a store outside your project's repository
   (`tendmem init ~/memory/myproject --scope project`).
2. Set `TENDMEM_STORE` to the store's path, and `TENDMEM_RUNTIME=codex`, in
   the environment Codex runs shell commands in (for example
   `shell_environment_policy.set` in `~/.codex/config.toml`).
3. Append [`AGENTS.md`](AGENTS.md) to your project's `AGENTS.md`.
4. Copy `prompts/*.md` into `~/.codex/prompts/`. They run as
   `/prompts:tendmem-start`, `/prompts:tendmem-close` and
   `/prompts:tendmem-off`.

The start prompt runs `tendmem adapter session-start` to load the hot set
and [check committed changes](../../docs/ADAPTERS.md#session-start-source-check)
to the local evidence since the previous start.

## The transcript

Codex writes each session to a rollout file under `$CODEX_HOME/sessions`
(default `~/.codex/sessions`) and gives every shell command the session's
thread id in `CODEX_THREAD_ID`. `tendmem capture --transcript-format codex`
with no `--transcript` path reads the rollout file of that thread, and only
that one: the file name ends with the thread id and its `session_meta`
names it. Without `CODEX_THREAD_ID` the capture needs `--transcript FILE`;
when the thread has no rollout file it is refused with the reason, and
capturing again without `--transcript-format` works, with restatement
matching unavailable.

What counts as read from outside: every tool output except a file edit
(`apply_patch`), shell output included, since a command can fetch anything.
Codex's built-in web search records the query and no result text, so what
it returned cannot be checked for restatement; it still counts as an
external read, so `capture --hot` is refused after one.

## Capture off

`/prompts:tendmem-off` runs `tendmem session capture-off`, which records the
thread id in the store. Every later capture is refused, whatever thread id
a call carries or leaves out. Codex reports no session end, so the switch
holds, in later threads too, until a person deletes
`.local/capture-off.json` in the store.

## Limits

Codex has no rule that denies the agent a read of one directory, so the
instruction file asks it not to read the store's `history/` directly.
