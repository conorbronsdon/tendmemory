# tendmemory (npm launcher)

This package lets you run the tendmemory CLI with `npx`:

```sh
npx tendmemory --help
npx tendmemory init
```

It holds no tendmemory code. It runs the published Python package
`tendmemory`, at the version pinned in this package, through `uvx`, which
comes with [uv](https://docs.astral.sh/uv/getting-started/installation/):

```sh
uvx --no-config --from tendmemory==<version> tendmem <args>
```

If `uvx` is not found, it prints install instructions for uv and exits with
code 127. It never installs anything for you, and it has no npm dependencies
and no install scripts. Arguments, stdin, stdout, stderr and the exit code
pass through the launcher unchanged. On macOS and Linux, signals sent to the
launcher are forwarded to the CLI, and if the CLI dies from a signal the
launcher dies from the same one.

## What it will and will not run

You may run `npx` from inside a project you do not trust, so the launcher is
careful about which `uvx` it runs:

- It only searches absolute PATH entries. It skips empty and relative ones
  such as `.`.
- It skips every `node_modules/.bin` directory. npx puts the project's own on
  PATH.
- It skips the current directory, its parents, anything inside the current
  directory, and anything inside the git checkout the current directory is in.
  Your home directory and the filesystem root are exempt from the "anything
  inside" rules, so `~/.local/bin` and `/usr/bin` still work.
- It passes `--no-config`, so a `uv.toml` or `pyproject.toml` in the project
  cannot point uv at another package index. `UV_*` environment variables
  still apply.
- On Windows it runs only `uvx.exe`. A `uvx.cmd` or `uvx.bat` would run
  through `cmd.exe`, which rewrites arguments such as `%PATH%`, `^` and `&`.

If the only `uvx` it finds is in one of those places, the error lists each one
and why it was skipped.

### What the launcher does not protect against

- **Your environment.** The launcher passes your environment through
  unchanged, so `UV_*` variables (for example `UV_INDEX` or
  `UV_CONFIG_FILE`) and uv's global Python pin still apply. That is
  deliberate: people with a private package index rely on them. But a tool
  such as direnv that sets them when you enter a checkout you do not trust can
  redirect where uv resolves `tendmemory` from.
- **Your home directory and the filesystem root.** PATH directories under
  either one are trusted. If you run `npx tendmemory` from `~` or `/`, the
  "inside the current directory" rule does not filter them.
- **Newlines on Windows.** Through npx on Windows, an argument containing a
  newline is cut at the newline (see below).

There is no `pipx` fallback. `pipx run` runs a `tendmem` it finds in a
`__pypackages__` directory under the current directory before it looks at the
requested version, and pipx has no option to turn that off.

## Windows: arguments pass through a shell before the launcher

On Windows, `npx` starts the launcher through a `.cmd` file that npm
generates, so `cmd.exe` reads the arguments before Node does. The launcher
cannot undo what happens there. The launcher's tests run the real `npx`
against a packed copy of this package and record what arrives:

- An argument containing a newline is cut at the newline, and every argument
  after it is lost.
- Quotes, `%PATH%`, `!x!`, `&|<>^()`, tabs, `$HOME` and empty arguments
  arrived unchanged in those tests. Your own shell (PowerShell or `cmd.exe`)
  applies its own quoting rules first.

For multiline text on Windows, give `tendmem capture` the text from a file
or from stdin: `--body-file PATH` and `--quote-file PATH`, with `-` for
stdin. The launcher passes stdin through to the Python process. A Python
release older than these flags does not have them; with one, run the Python
package directly instead: `uvx --from tendmemory tendmem ...`.

On macOS and Linux the same tests show every argument arriving unchanged.

## Versions

The npm version is the Python version written as semver: Python `0.1.0` is
npm `0.1.0`, and Python `0.1.0.dev0` is npm `0.1.0-dev.0`. The Python version
the launcher runs is in `package.json` under `tendmemory.pythonVersion`.
`npm/check_version.py` fails CI if either differs from `pyproject.toml` or
from `tendmemory.__version__`.

## Tests

```sh
cd npm
npm test
python test_check_version.py
```

The launcher tests use Node's built-in test runner. They put fake `uvx`
programs on an otherwise empty PATH, plus planted copies in the places a
project controls. The fakes are small Python scripts, so Python 3 must be
installed; set `TENDMEM_TEST_PYTHON` to choose which one. `LICENSE` and
`NOTICE` here are copies of the repository's, and a test fails if they drift.
