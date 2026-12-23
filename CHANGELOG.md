# Changelog

Versions follow Python's [version format](https://packaging.python.org/en/latest/specifications/version-specifiers/).
The record format has its own version, described in [the spec](docs/SPEC.md).

## 0.1.0a1 (unreleased)

The first alpha. Commands, settings and the Python and TypeScript clients may
still change. It makes no claim to meet the [1.0 gates](docs/RELEASE.md).

### What works

- A memory store in plain files and Git, with capture, search, history and
  review dates.
- Memories tied to a place in a file, a GitHub issue or pull request, or a
  GitLab issue or merge request. Recall rereads the source and says whether
  it changed.
- Proposed corrections that a person reviews before anything is applied, in
  the terminal or with `tendmem ui --approve`.
- A local browser view, a demo with made-up data and an MCP server.
- Setup files for Claude Code, Codex, Cursor, Copilot CLI and OpenCode.
- Sensitive memories kept encrypted outside Git, with erase.
- Import previews, export and restore.
- Startup memories, with suggestions from `tendmem hot --suggest`.

### Known limits

- Recall takes about two seconds on a 500-memory store on a Windows laptop
  ([#117](https://github.com/conorbronsdon/tendmemory/issues/117)).
- No results with a real model are published yet
  ([#118](https://github.com/conorbronsdon/tendmemory/issues/118)).
- Search matches words. It does not understand meaning
  ([#121](https://github.com/conorbronsdon/tendmemory/issues/121)).
- Each owner rule has to be confirmed, and later renewed, one at a time
  ([#83](https://github.com/conorbronsdon/tendmemory/issues/83),
  [#84](https://github.com/conorbronsdon/tendmemory/issues/84)).
- The standard profile does not look for memories that contradict each other
  ([#91](https://github.com/conorbronsdon/tendmemory/issues/91)).
- `capture --sensitive` takes its text on the command line, where shell
  history can keep it
  ([#101](https://github.com/conorbronsdon/tendmemory/issues/101)).
- The full test suite runs on Linux and Windows for every change. macOS runs
  depend on free hosted machines and are often missed.
