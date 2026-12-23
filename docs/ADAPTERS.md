# Cursor, Copilot CLI and OpenCode

Install five project skills from the same Python environment as
`tendmem`. Each skill calls the CLI. You choose when to load memory,
which records to capture and when to review a proposed change.

## Install

1. [Install tendmemory](../README.md) and run `tendmem init --demo`
   for a trial. Set `TENDMEM_STORE` to the absolute **Value store** path
   printed by the demo. Use an existing store outside the project if you
   prefer. Keep the store path private to your shell.
2. From the **project** root, run the install command for your runtime.
   It creates only missing skill files. A different file at a destination
   stops the install before any skills are written. Add `--check` to verify
   an installation without writing.
3. Launch the runtime with the trusted `tendmem` executable on PATH and
   `TENDMEM_STORE` set in the environment its tools use. Restart an
   already running editor if necessary. Ask the agent to run
   `tendmem session status` and check the expected capture state.

| Runtime | Install command | Project directory | Load memory |
| --- | --- | --- | --- |
| [Cursor](https://cursor.com/docs/context/skills) | `python -m tendmemory.install_skills cursor .` | `.cursor/skills/` | Enter `/tendmem-start` in Agent chat. |
| [Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-skills) | `python -m tendmemory.install_skills copilot-cli .` | `.github/skills/` | Run `/skills reload` and enter `/tendmem-start`. Check discovery with `/skills get tendmem-start`. |
| [OpenCode](https://opencode.ai/docs/skills/) | `python -m tendmemory.install_skills opencode .` | `.opencode/skills/` | Mention `@tendmem-start` in OpenCode v2. |

For example, in a POSIX shell in your project directory, replace the
example path with the store's actual absolute path.

```sh
export TENDMEM_STORE="/path/to/demo/store"
python -m tendmemory.install_skills copilot-cli .
python -m tendmemory.install_skills copilot-cli . --check
tendmem session status
```

In PowerShell, set `$env:TENDMEM_STORE = 'C:\path\to\demo\store'` and
run the same Python and CLI commands. These skills do not change the
agent's permissions or register background hooks. The installer writes
the runtime name into each command, so captures identify their origin.
Remove the five installed `tendmem-*` skill directories listed below to
uninstall. Keep other project skills and runtime settings intact.

## Try a session

- **tendmem-start** runs `adapter session-start`. In the demo, ask whether Corvane
  Hosting has approval. The agent should use `recall --resolve` and
  report the change in the register. The hot set is a starting point.
  If regeneration fails the agent should continue without it. Invoke
  the skill again to refresh after changes.
- **tendmem-close** checks capture status and existing memories before
  proposing durable facts. Confirm each one before capture. These three
  adapters do not supply a native session transcript, so automatic
  restatement matching is unavailable. External claims must be reported
  with a quote and the external source identified.
- **tendmem-curate** runs `curate rot` on request. This writes a proposal
  run and receipt. Give its run ID to **tendmem-review** to inspect the
  evidence and proposed changes. A person makes decisions and applies
  them separately in the terminal.
- **tendmem-off** blocks capture and proposal passes across every session
  using this store until a person removes `.local/capture-off.json`.
  Recall continues. For only one session, launch the runtime with
  `TENDMEM_CAPTURE=off` instead.

## Session-start source check

Run `python -m tendmemory.rehearse` to [test the cue and pointer recovery](STARTUP_PAIR.md) on a disposable example.

The Claude Code hook, Codex start prompt and all three skills load the
hot set through the kernel. They also check for changes to committed
local evidence. Run `tendmem --store PATH adapter session-start` from a
terminal to try the same load. A source check requires a Git working
tree configured as the store's `source_root`.

If `source_root` is a folder that holds other Git checkouts, this check
cannot run yet, and each start says so. (It looks for a `.git` entry in the
first 1,000 entries and does not open it. Past that, the message is `source Git history unavailable`.)
Recall and `tendmem check` still read each
memory's sources in that layout.

On the first load, tendmem saves the source commit as a baseline. Commit
a change to a selected row or section, then start or reload again. The
next load adds a line like this to the hot set output.

```text
[source check | committed spans changed for build-command | verify with tendmem recall --resolve SUBJECT]
```

Only changed selections matter. Editing another row of the same table
leaves the cue quiet. For a pointer, the evidence identifying a source
can stay unchanged while the answer it points to changes. Always resolve
the pointer. The cue can include memories outside the hot set.
It excludes expired, ineligible, ambiguous, sensitive and untrusted IDs.
It displays at most five IDs and a count for any remaining matches.
The comparison reserves up to 32 Git blob reads, prioritizing hot
memories, and reports partial or unavailable comparisons. This cue gives
no verdict on truth. It misses uncommitted work and remote changes.
Session starts use local readers only, even when a remote reader is
configured. A memory requiring live remote verification may be withheld
or carry an unreadable-source label. Run
`tendmem recall --resolve SUBJECT` for a fresh read before acting.

All runtimes using a store share one baseline. Each successful start or
explicit reload advances it, including a partial check. The file
`.derived/session-start` holds only a source-root digest and the commit ID.
It is untracked, disposable and excluded from exports. If the file is
damaged, inspect it and move it aside to start a new baseline. An
unavailable comparison leaves the hot set usable. The cue never updates
last-check results or changes records.

With capture off, the adapter can still compare against an existing
baseline but leaves it in place. Set `TENDMEM_SESSION_CHECK=off` to skip
the comparison and baseline entirely. Plain `tendmem recall --hot` also
leaves the baseline alone.

## Keep history out of working context

Keep the store outside your workspace and use the CLI to read it. Skills
instruct the agent to avoid direct file reads. When the editor also opens
a store as a project, add `/history/` to its
[Cursor ignore file](https://cursor.com/docs/context/ignore-files).
In OpenCode v2 append the following rule to the existing
[permissions](https://opencode.ai/docs/permissions/) array, replacing the
path with the absolute path to the store. Place it after broader rules.

```json
{"action":"read","resource":"/path/to/store/history/*","effect":"deny"}
```

Editor ignore files and read-tool rules cannot prevent shell access.
The Copilot CLI skill installs no directory-specific read policy. Treat every
agent with shell access as able to read store files. Use only a trusted
runtime and check which model provider can receive the returned data.
