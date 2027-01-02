# Claude Code adapter

Slash commands and a session hook over the `tendmem` CLI. The hook loads
the hot set through the kernel at session start and hands the session's
transcript path to every later `tendmem` call, so captures are checked for
restatement of what the session read from outside.

## Install the plugin

1. [Install the CLI](../../docs/INSTALL.md) so that `tendmem` is on your
   PATH, and create a store outside your project's repository:

   ```
   tendmem init ~/memory/myproject --scope project
   ```

2. In Claude Code 2.1.275 or later, run:

   ```
   /plugin install tendmemory --marketplace conorbronsdon/tendmemory
   ```

3. Enter the absolute path to your store when Claude Code asks for it, or run
   `/plugin configure tendmemory@tendmemory` to set or change it. Then start a
   new session.

The plugin adds the hooks and commands described below, and the four
[read-only MCP tools](../../docs/MCP.md) with remote checks off. Its commands
carry the plugin's name, such as `/tendmemory:tendmem-start`. It uses one
store for every project where it is on, and each command names that store.
Claude Code asks you before it runs one, unless your own rules allow it.
Choose a store path without an apostrophe, which would break those commands.

A plugin cannot set a permission rule. To keep the agent's Read tool out of
retired records, add the `permissions.deny` rule from
[`settings.json`](settings.json) to your own settings. If you set the
adapter up by hand before, remove those hooks and commands first, or each
hook runs twice.

## Install by hand

1. [Install the CLI](../../docs/INSTALL.md)
   (`pipx install tendmemory`) and create a store outside your project's
   repository:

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
`CLAUDE_ENV_FILE`, so every later shell call in the session carries them.
When its own arguments name a store, as the plugin's do, it writes
`TENDMEM_STORE` and `TENDMEM_RUNTIME` too. It then prints the hot set, an optional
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

## Optional: show memories when a file is opened

An agent often doesn't ask for memories. This hook shows the ones that cite a
file when the agent opens or edits it. Nothing turns it on for you. It needs
a version of Tend after 0.1.0a2. To use it, merge this into the `hooks` in your settings:

```json
"PreToolUse": [
  {
    "matcher": "Read|Edit|Write|NotebookEdit",
    "hooks": [
      { "type": "command", "command": "tendmem-file-hook", "timeout": 5 }
    ]
  }
]
```

If you already have a `PreToolUse` list, add the entry to it. With the plugin,
or wherever `TENDMEM_STORE` is not set, use
`tendmem-file-hook --store /path/to/store`.

- It shows each memory once per session, with its claim and read state. It
  shows one again if that changed or after the conversation is compacted. A
  subagent is shown its own copy.
- It says nothing when no memory cites the file. Sensitive memories are left
  out. One open shows about 2,400 characters at most and says how many more cite
  the file. The next open shows the next ones.
- Claude Code adds the text next to the tool's result, so it can shape what the
  agent does next, not the read or edit that caused it.
- It never blocks or approves a tool call. If it fails or runs out of time, the
  agent carries on without it.
- Each memory shown counts as loaded in your
  [read receipts](../../docs/READ_RECEIPTS.md). To remember what it showed, the
  hook keeps digests in `.local/shown/` in the store, outside Git.

On a Windows 11 laptop with 500 memories it added about 0.15 seconds to open a
file that no memory cites, and about 1 second for one that a memory does. We
have not yet measured whether it improves an agent's work.

## Commands

| Command | What it runs |
|---|---|
| `/tendmem-start` | Reloads the hot set, for example after a reviewed change was applied mid-session |
| `/tendmem-close` | Proposes captures at session close, with the transcript |
| `/tendmem-off` | Turns capture off for this store until a person deletes the switch file |
