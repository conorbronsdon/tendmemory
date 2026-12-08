# Codex adapter

An instruction file and custom prompts over the `tendmem` CLI.

## Install

1. Install the CLI (`pipx install tendmemory`) and create a store outside
   your project's repository (`tendmem init ~/memory/myproject --scope project`).
2. Set `TENDMEM_STORE` to the store's path, and `TENDMEM_RUNTIME=codex`, in
   the environment Codex runs shell commands in (for example
   `shell_environment_policy.set` in `~/.codex/config.toml`).
3. Append [`AGENTS.md`](AGENTS.md) to your project's `AGENTS.md`.
4. Copy `prompts/*.md` into `~/.codex/prompts/`. They run as
   `/prompts:tendmem-start`, `/prompts:tendmem-close` and
   `/prompts:tendmem-off`.

## The transcript

Codex writes each session to a rollout file under `$CODEX_HOME/sessions`
(default `~/.codex/sessions`). `tendmem capture --transcript-format codex`
with no `--transcript` path finds the newest rollout file whose session was
started in the current directory, and reads it for restatement taint. When
it finds none the capture is refused with the reason; capturing again
without `--transcript-format` works, with restatement matching unavailable.

If two Codex sessions run in one directory at once, the newest rollout may
be the other session's. A transcript can only lower a class, so the cost of
the wrong one is a capture stamped `untrusted` that need not have been, or a
restatement that goes unmatched.

## Limits

Codex has no rule that denies the agent a read of one directory, so the
instruction file asks it not to read the store's `history/` directly.
Capture off is per call: Codex starts each shell command fresh, so the
instruction file has the agent prefix every `tendmem` call with
`TENDMEM_CAPTURE=off` for the rest of the session.
