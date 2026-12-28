# Have your agent set this up

Paste this into a coding agent that can run commands, from the project you
want it to remember.

```text
Set up tendmemory for this project by following https://tendmemory.com/docs/AGENT_SETUP. Ask me before you install anything, create the store, save a memory or change your own settings.
```

The rest of this page is written for the agent. It takes one project from
nothing to a store with a few checked memories, connected read-only.

## Rules for the agent

- **Ask first** at every step marked *Ask*. Show the exact command or edit.
- **Never confirm for the person.** Do not run `attest`, `registry approve`,
  `config confirm` or anything with `--confirm-as-person`. Print the command
  and let them run it.
- **Never save secrets or personal data.** No passwords, keys, tokens,
  addresses or private messages.
- If a command that installs, creates or saves something fails, show its
  message and stop. Do not work around a refusal. The checks in steps 1 and 2
  may fail; that only means something is missing.
- **Put every path in single quotes**, such as `'C:/Users/Sam Lee/project'`.
  They keep spaces and `$` as they are in POSIX shells and PowerShell. If a
  path contains a single quote, escape it the way your shell needs.

## 1. Check what is installed

Run `git --version`, `python3 --version` (`py -3 --version` on Windows) and
`uv --version` or `pipx --version`. It needs Git and Python 3.10 or newer.
If something is missing, tell the person and link its install page.

Run `git config --get user.name` and `git config --get user.email` outside
the project. The store records its changes in Git and needs both. If either
is missing, ask the person to set it. Do not make one up.

## 2. Install the command

If `tendmem --version` already prints a version, go to step 3. Otherwise
*ask*, then run one of these.

```sh
uv tool install git+https://github.com/conorbronsdon/tendmemory
pipx install git+https://github.com/conorbronsdon/tendmemory
```

Check it with `tendmem --version`. If the command is not found, see
[the install guide](INSTALL.md#quick-start-without-a-checkout).

## 3. Create the store

The store is its own Git repository, so it must sit **outside** every other
one. Suggest a folder beside the project, such as `../PROJECT-memory`.
*Ask*, then run this with absolute paths in place of `STORE` and `PROJECT`.

```sh
tendmem init 'STORE' --source-root 'PROJECT'
```

The files a memory cites are looked up inside `PROJECT`.

## 4. Save a few memories

Read the project's own files, such as its README, build file and
contributing guide. Pick three facts that a new session would need and that a
file states plainly, for example the command that runs the tests. For each
one, find the part of the file that says so. This writes nothing.

```sh
tendmem --store 'STORE' suggest --claim "Run the tests with npm test." --json
```

Show the person each fact, its file and the text that supports it. *Ask* which
to keep. If they keep none, skip to step 6. Save only those, with the
`--source` and `--select` values that `suggest` returned. Keep the quotes
around each value, since a file name can have a space in it.

```sh
tendmem --store 'STORE' capture --subject project/tests --claim "Run the tests with npm test." --source 'package.json' --select '{"kind":"json_path","path":"$.scripts.test"}' --invalidated-if "source_changed:The test script changes."
```

Windows PowerShell 5.1 drops the double quotes inside the JSON. There, put a
backslash before each one:
`'{\"kind\":\"json_path\",\"path\":\"$.scripts.test\"}'`.

If `suggest` finds nothing, choose a [selector](SELECTORS.md) for the exact
lines, or leave that fact out.

## 5. Show that it works

Recall one of the facts you saved, using a word from its claim or subject.

```sh
tendmem --store 'STORE' recall --fresh WORD
```

Show the person the answer. It should say `verified`. If the cited line
changes later, the same command holds the memory back.

## 6. Connect yourself

`tendmem --store 'STORE' mcp` serves the store over MCP with read tools only.
Show the entry for your own client from [the MCP guide](MCP.md), with the
absolute paths filled in. *Ask* before you add it. The person may need to
restart the client.

## 7. Hand over

Tell the person where the store is, what you saved and what you changed.
Then point them to these.

- `tendmem --store 'STORE' ui` opens the [explorer](EXPLORER.md) to read what
  is saved.
- `tendmem --store 'STORE' check` compares every memory with its source.
- To undo the setup, remove the MCP entry and delete the store folder. If you
  installed the command in step 2, also give them the one uninstall command
  that matches how you installed it: `uv tool uninstall tendmemory` or
  `pipx uninstall tendmemory`.
