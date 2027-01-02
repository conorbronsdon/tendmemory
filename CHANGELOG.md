# Changelog

Versions follow Python's [version format](https://packaging.python.org/en/latest/specifications/version-specifiers/).
The record format has its own version, described in [the spec](docs/SPEC.md).

## Unreleased

### Added

- Capture warns when a claim states a number, date, version or code name that
  the text it cites does not contain. The inbox and `tendmem review` show the
  same note. It never refuses a record. See [the inbox guide](docs/INBOX.md).
- The inbox and guided capture list up to three existing memories that cite the
  same text or share many words with a new claim, and label replaced ones. The
  list never blocks a capture. See [the inbox guide](docs/INBOX.md).
- `tendmem lint` suggests rewording a rule that opens with a bare "No:". In one
  project's test, agents broke a rule worded that way more often than the same
  rule without the prefix. Tend has not reproduced that.
- Recall names the file and place to check when a source changed or can't be
  read. `recall --path FILE` lists the memories that cite a file.
- Capture warns when a claim was already replaced by a newer memory. An
  approved repair replaces the old path of a file that moved.
- `tendmem curate rot` looks for cited text that moved, under a renamed
  heading, at other lines or in a renamed file. One match becomes a proposed
  repair for you to review, with the lines around the text before and now. A
  missing file with no match raises a flag.
- Recall skips a memory that is too long for the budget and keeps going. It
  names what it left out and says when a skipped match ranked higher.
- A fresh recall labels a memory when something it depends on was not checked
  in the same search, for example because source reads ran out.
- Search finds a word inside Chinese, Japanese and Korean text.
- `tendmem why` lists the memories a session saved after it loaded the one you
  ask about, so you can check whether a mistake spread. It reads
  [local session history](docs/READ_RECEIPTS.md) and may be incomplete.
- `tendmem connect claude-code` sets up one project for Claude Code. It shows
  the changes and asks first. `--status` says whether the setup is installed
  and whether its hook has run, and `--remove` takes out only what it added.
  See [the adapter guide](adapters/claude-code/README.md#set-up-one-project-with-a-command).
- Guidance, an example and a session-close prompt for recording
  [an approach you rejected](docs/SELECTORS.md#record-an-approach-you-rejected),
  so the note says why and what would reopen it.

### Fixed

- On macOS, `impact`, `ci report` and `check --since` no longer miss a changed
  file when its name on disk spells an accent as a letter and a mark.

## 0.1.0a2 (2027-01-01)

A security fix. Upgrade with `pipx upgrade tendmemory` or
`uv tool upgrade tendmemory`.

### Security

- Reading a store, or the history of a registered source, no longer runs a
  signature program named in Git's configuration. Before this, `git log` could
  run one when `log.showSignature` was on and a commit was signed. 0.1.0a1 is
  affected.

## 0.1.0a1 (2026-12-31)

The first alpha. Commands, settings and the Python and TypeScript clients may
still change. It makes no claim to meet the [1.0 gates](docs/RELEASE.md).

### What works

- A memory store in plain files and Git, with capture, search, history and
  review dates.
- Memories tied to a place in a file, a GitHub issue or pull request, or a
  GitLab issue or merge request. Recall rereads the source and says whether
  it changed.
- Proposed corrections that a person reviews before anything is applied, in
  the terminal or with `tendmem ui --approve`. `tendmem review --batch` goes
  through several at once and asks you to confirm once. With `chat_approval`
  on (off by default), a click in Claude Code can decide instead.
- A correction keeps its registered source's standing when you confirm its
  wording with `--confirm-successor`. The flag needs a `--statement`; without
  one it is now refused, where it used to be ignored.
- A local browser view, a demo with made-up data and an MCP server.
- Setup files for Claude Code, Codex, Cursor, Copilot CLI and OpenCode, and
  plugins for Claude Code and Codex.
- Sensitive memories kept encrypted outside Git, with erase. They can be
  captured from a file, so the text stays out of shell history.
- Import previews, export and restore.
- Startup memories, with suggestions from `tendmem hot --suggest`.
- Closing a terminal in the middle of a command no longer locks the store,
  unless a change was left half written. Then the next write names what was
  left and waits for you to look. Most questions no longer block other writes
  while they wait for an answer.
  [What to do](docs/INSTALL.md#the-store-is-locked).

### Known limits

- Recall takes about 0.7 seconds on a 500-memory store on a hosted Windows
  machine and grows with the store and its Git history. A busy laptop takes longer
  ([#117](https://github.com/conorbronsdon/tendmemory/issues/117)).
- No results with a real model are published yet
  ([#118](https://github.com/conorbronsdon/tendmemory/issues/118)).
- Search matches words. It does not understand meaning
  ([#121](https://github.com/conorbronsdon/tendmemory/issues/121)).
- Each owner rule has to be confirmed, and later renewed, one at a time
  ([#83](https://github.com/conorbronsdon/tendmemory/issues/83),
  [#84](https://github.com/conorbronsdon/tendmemory/issues/84)).
- Checks for memories that contradict each other are off by default and need
  an agent to run them. [Turn them on](docs/EXISTING_MEMORY.md#after-the-load).
- The full test suite runs on Linux and Windows for every change. macOS runs
  depend on free hosted machines and are often missed.
