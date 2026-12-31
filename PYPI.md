# tendmemory

<!-- mcp-name: io.github.conorbronsdon/tendmemory -->

Agent memory that reads the source before it answers, and expires what it
cannot check.

A coding agent with persistent memory keeps repeating a note after the world
has changed. tendmemory stores each memory with the place it came from. When
the agent asks, the tool rereads that place and says whether the memory still
matches it. Nothing changes a saved memory without a review step.

**This is an alpha.** Commands and settings may change between releases. Keep
a backup of any store you care about, and read the
[changelog](https://github.com/conorbronsdon/tendmemory/blob/main/CHANGELOG.md)
before you upgrade.

## Try it

You need Python 3.10 or newer, Git and [uv](https://docs.astral.sh/uv/).

```sh
uvx tendmemory ui --demo
```

That opens a local demo with made-up data. It needs no model, API key or
account. To keep it, run `uv tool install tendmemory`, or `pipx install
tendmemory` without uv. The guides call the installed command `tendmem`;
`tendmemory` runs the same program.

## Next steps

- [Install and save a first memory](https://tendmemory.com/docs/INSTALL)
- [Have your coding agent set it up](https://tendmemory.com/docs/AGENT_SETUP)
- [Connect an agent over MCP](https://tendmemory.com/docs/MCP)
- [Playground in the browser](https://tendmemory.com/)
- [Security notes](https://tendmemory.com/SECURITY) and
  [how to report a problem](https://github.com/conorbronsdon/tendmemory/blob/main/SECURITY.md#reporting)

Apache License 2.0.
