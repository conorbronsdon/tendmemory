# Claude Code adapter

Slash commands and a session hook over the `tendmem` CLI. The hook loads
the hot set through the kernel at session start and hands the session's
transcript path to every later `tendmem` call, so captures are checked for
restatement of what the session read from outside.

## Install

1. [Install the CLI](../../docs/INSTALL.md)
   (`pipx install git+https://github.com/conorbronsdon/tendmemory`) and create
   a store outside your project's repository:

   ```
   tendmem init ~/memory/myproject --scope project
   ```

2. Copy `commands/*.md` into your project's `.claude/commands/` (or
   `~/.claude/commands/` for every project).

3. Merge [`settings.json`](settings.json) into `.claude/settings.json`,
   with your store's path in place of `/path/to/store`. It sets:
   - `TENDMEM_STORE` and `TENDMEM_RUNTIME` for every hook and shell call;
   - a `SessionStart` hook that runs `tendmem adapter claude-code-start`;
   - `PreToolUse` and `PostToolUse` hooks for Claude Code's question tool
     that run `tendmem adapter claude-code-question`. They let you
     [decide with a click in the chat](../../docs/REVIEW.md#decide-with-a-click-in-the-chat).
     They act only on questions headed "Tend", and record nothing until you
     turn that on;
   - a `permissions.deny` rule so the agent's Read tool cannot open the
     store's `history/` directory. Retired records are history; default
     reads never return them. The pattern takes an absolute path after
     `//`; on Windows write the drive as `//c/Users/me/memory/history/**`,
     not `C:\...`. The rule covers Claude Code's file tools only: a shell
     command (`cat`, a script) or any subprocess can still read the files,
     so it keeps an honest agent from wandering in, not a determined one.

## What the hook does

`tendmem adapter claude-code-start` reads the hook's input on stdin. It
writes `TENDMEM_SESSION`, `TENDMEM_TRANSCRIPT` and
`TENDMEM_TRANSCRIPT_FORMAT=claude-code` to the file Claude Code names in
`CLAUDE_ENV_FILE`, so every later shell call in the session carries them,
and prints the hot set, an optional
[source check](../../docs/ADAPTERS.md#session-start-source-check) and the
session's capture state. Claude Code adds this output to the session's
context. If the hot set cannot be regenerated, the hook reports that
nothing was loaded. Run `tendmem doctor` for details.

It never clears a capture-off switch. The kernel cannot tell the hook's
input from the same JSON piped in by any caller, so a switch holds, in this
session and every later one, until a person deletes
`.local/capture-off.json` in the store.

The hook supports Claude Code's bash shell. Claude Code sets
`CLAUDE_ENV_FILE` only for a hook it runs through bash, so with a
PowerShell shell later calls carry no session id or transcript; the hook
says so on stderr and still exits 0. Then restatement matching is
unavailable. A file it cannot write is reported the same way.

With no transcript (for example when the hook is not installed), captures
still work: only restatement matching is unavailable. A transcript that
does not parse refuses the capture.

Shell output counts as read from outside: a capture that repeats 40 or more
characters of a command's output, or quotes it, is stamped `untrusted`, and
`capture --hot` is refused in a session that read anything from outside,
shell output included.

## Commands

| Command | What it runs |
|---|---|
| `/tendmem-start` | Reloads the hot set, for example after a reviewed change was applied mid-session |
| `/tendmem-close` | Proposes captures at session close, with the transcript |
| `/tendmem-off` | Turns capture off for the rest of this session |
