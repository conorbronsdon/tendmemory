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

## Set up one project with a command

`tendmem connect` makes the changes in [Install by hand](#install-by-hand)
for you, in one project. It needs a version of Tend after 0.1.0a2. Use it or
the plugin, not both.

1. [Install the CLI](../../docs/INSTALL.md) and create a store outside your
   project's repository, as in step 1 below.
2. From your project, look at the changes, then make them:

   ```
   tendmem --store ~/memory/myproject connect claude-code --dry-run
   tendmem --store ~/memory/myproject connect claude-code
   ```

3. Start a new Claude Code session in the project, then check it:

   ```
   tendmem connect claude-code --status
   ```

   It says whether the setup is installed, and separately whether the start
   hook has run since you connected.

To undo it, run `tendmem connect claude-code --remove`.

- It prints every change and asks before writing. With no terminal to ask in,
  it writes nothing unless you add `--yes`.
- The commands go in `.claude/commands/`. The rest goes in
  `.claude/settings.local.json`, because your store's path belongs to this
  machine. It tells you if Git would commit that file.
- It stops without writing if a command file differs, a setting already has
  another value, or Tend is already set up in your other Claude Code settings.
  It leaves a settings file alone if that is not plain JSON.
- It keeps a copy of a settings file it edits in `.claude/tendmem/`, which Git
  ignores. Delete that folder when you no longer want the copies.
- Removing takes out only what it added. Anything you changed since stays, and
  it tells you what.
- To show whether the hook ran, each start writes the time to a small file in
  the store's `.local/` folder, outside Git. Nothing is sent anywhere.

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

## Commands

| Command | What it runs |
|---|---|
| `/tendmem-start` | Reloads the hot set, for example after a reviewed change was applied mid-session |
| `/tendmem-close` | Proposes captures at session close, with the transcript |
| `/tendmem-off` | Turns capture off for this store until a person deletes the switch file |
