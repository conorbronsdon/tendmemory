# tendmemory (npm launcher)

This package lets you run the tendmemory CLI with `npx`:

```sh
npx tendmemory --help
npx tendmemory recall "release blockers"
```

It holds no tendmemory code. It runs the published Python package
`tendmemory`, at the version pinned in this package, through a Python tool
runner you already have:

1. `uvx --from tendmemory==<version> tendmem <args>`, if `uvx` is on PATH;
2. otherwise `pipx run --spec tendmemory==<version> tendmem <args>`, if
   `pipx` is on PATH;
3. otherwise it prints install instructions and exits with code 127.

It never installs anything for you, and it has no npm dependencies and no
install scripts. Arguments, stdin, stdout, stderr and the exit code pass
through unchanged. On macOS and Linux, signals sent to the launcher are
forwarded to the CLI, and if the CLI dies from a signal the launcher dies from
the same one.

On Windows the launcher runs only `uvx.exe` or `pipx.exe`. A `uvx.cmd` or
`pipx.bat` wrapper would run through `cmd.exe`, which rewrites arguments such
as `%PATH%`, `^` and `&`, so the launcher lists such files in its error
message and does not run them.

Install uv from <https://docs.astral.sh/uv/getting-started/installation/> or
pipx from <https://pipx.pypa.io/stable/installation/>. You can also skip this
package and run `uvx --from tendmemory tendmem` or `pipx install tendmemory`
directly.

## Versions

The npm version is the Python version written as semver: Python `0.1.0` is
npm `0.1.0`, and Python `0.1.0.dev0` is npm `0.1.0-dev.0`. The Python version
the launcher runs is in `package.json` under `tendmemory.pythonVersion`.
`npm/check_version.py` fails CI if either differs from `pyproject.toml`.

## Tests

```sh
cd npm
npm test
```

The tests use Node's built-in test runner and put fake `uvx` and `pipx`
programs on an otherwise empty PATH. The fakes are small Python scripts, so
Python 3 must be installed; set `TENDMEM_TEST_PYTHON` to choose which one.
