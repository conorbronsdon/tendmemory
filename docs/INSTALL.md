# Install Tend and check your first memory

You need Python 3.10 or newer and Git. The Python package is `tendmemory`.
The command it installs is **`tendmem`**; `tendmemory` runs the same
program. Releases are on [PyPI](https://pypi.org/project/tendmemory/).

To have a coding agent do the setup and ask you at each step, give it
[this prompt](AGENT_SETUP.md).

## Quick start without a checkout

With pipx:

```sh
pipx install tendmemory
tendmem --version
```

With uv, `uv tool install tendmemory` does the same. If `tendmem` is not
found afterwards, run `pipx ensurepath` or `uv tool update-shell` and open a
new terminal. For a one-off run that leaves nothing on your PATH, use
`uvx tendmemory ui --demo`.

To pin a version, add it to the name, as in `tendmemory==0.1.0a1`. To follow
unreleased work on `main`, install
`git+https://github.com/conorbronsdon/tendmemory` instead. Add `@` and a commit
to that URL to pin a revision. If you already installed Tend from GitHub,
[switch to the released package](UPGRADE.md#switch-from-github-to-pypi).

The rest of this guide uses a checkout of
[tendmemory](https://github.com/conorbronsdon/tendmemory).

```sh
git clone https://github.com/conorbronsdon/tendmemory.git
cd tendmemory
```

## Quick start with pipx or uvx

From the checkout root, use either launcher if you already have it.
Both can download dependencies. Neither needs an API key.

- To keep the command available, run `pipx install .` and then
  `tendmem --version`. If the command is missing, add the bin directory
  printed by pipx to your PATH.
- For a one-off run, use `uvx --from . tendmem --version`. Keep the
  `uvx --from .` prefix when running from the checkout, for example
  `uvx --from . tendmem ui --demo`.

You can run `tendmem ui --demo` with Git installed and no name or email
configured. Only the temporary demo uses a sample identity. It never
changes your Git settings. To set up a project-specific virtual
environment, follow steps 1 and 2.

## 1. Create a virtual environment

On macOS or Linux, run these commands from the repository root.

```sh
python3 --version
git --version
python3 -m venv .venv
. .venv/bin/activate
```

On Windows, use PowerShell.

```powershell
py -3 --version
git --version
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If activation is unavailable, use the full paths to `python` and `tendmem`
under `.venv/bin` or `.venv\Scripts` for the remaining steps.

## 2. Install from the checkout

```sh
python -m pip install .
python -m pip check
tendmem --version
tendmem --help
```

The dot names the current directory. Pip may download build and runtime
dependencies. To install without a network connection, see the
[offline wheel instructions](#verify-a-wheel-offline).

Tend stores committed changes in Git. Check that Git has your name and
email configured before creating a persistent store, including `init --demo`.

```sh
git config --get user.name
git config --get user.email
```

A name or email set only on the checkout might be missing in the separate
store. If needed, set `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`,
`GIT_COMMITTER_NAME` and `GIT_COMMITTER_EMAIL` in this terminal using the
identity you want recorded. No change to global Git settings is required.

## 3. See a memory go stale

```sh
tendmem ui --demo
```

Open the local address printed in the terminal. Under **Source changed**,
compare the saved Corvane Hosting approval with the updated register. The
demo runs without a model, an API key or a hosted service. Press Ctrl-C
to stop the explorer and remove its temporary demo.

For a terminal walkthrough, choose a new empty directory **outside any Git
checkout**. Keep the virtual environment active. The following commands
leave a local `demo` directory you can inspect.

```sh
tendmem init demo --demo
tendmem --store demo/store recall Corvane
tendmem --store demo/pointer-store recall Corvane --resolve
```

The saved value reports `source changed`. The pointer reads the current
register and returns `Approved`. Continue with [your own store](EXPLORER.md),
[import local notes](IMPORT.md) or [connect an agent](ADAPTERS.md).

If the command is missing, reopen the virtual environment and run
`python -m pip show tendmemory`. Confirm its location is inside that
environment. If `init --demo` refuses to create a store, check the Git
identity and choose a fresh path outside your repositories.

## The store is locked

Only one command writes to a store at a time. If you see `store is locked`,
the message says which command has it and what to do.

- **Another command is running.** Wait for it, or answer the question it is
  asking in its terminal. Closing that terminal also ends it.
- **The last write stopped partway.** Tend lists the files with changes that
  are not committed. In the store folder, look at them with `git status`,
  `git diff --cached` (staged) and `git diff` (not staged). If the change is
  right, commit it. To undo it, first copy anything you want to keep, since
  this discards staged text too. Run `git reset -q`, put each changed file
  back with `git checkout -- PATH`, and delete each new file listed under
  "Untracked files". If `git status` does not list a file Tend names, an
  ignore rule or an index flag hides it. If `git status --ignored` lists it
  or its folder, it is a new file: copy it if you want to keep it, then
  delete it. If not, run `git update-index --no-skip-worktree -- PATH` and
  then `git update-index --no-assume-unchanged -- PATH`, as two commands.
  `git status` then shows it, and you can commit it or put it back as above.
  Then run your command again. An interrupted `tendmem erase` is the
  exception: run the same erase again to finish it.
- **A scrub stopped after it began to rewrite history.** Check the store with
  `git count-objects -v` and `tendmem doctor` before you push anything, then
  remove `.git/tendmem.lock`.
- **Git left a lock.** If no Git command is running in the store, remove the
  file the message names, then run your command again.
- **Tend cannot tell.** The lock came from an older version, from another
  computer or container, from another copy of the store, from the other side
  of Windows and WSL, or from before this computer restarted. Check that
  nothing is writing to the store there, then remove `.git/tendmem.lock`.

Leave `.git/tendmem.oslock` alone. It stays there between commands, and does
not mean the store is locked.

## Verify a wheel offline

For release testing, prepare **an empty wheel directory** on a connected
build machine with the same Python version, operating system and CPU
architecture as the test machine. This build step can download dependencies.

```sh
python -m pip wheel --wheel-dir wheelhouse .
```

Transfer `wheelhouse` and `ci/installed.py` together. The package source
is unnecessary for the remaining steps. In a **new virtual environment**
on the test machine, use only the local wheel files.

```sh
python -m pip --disable-pip-version-check install --no-index --no-cache-dir --only-binary=:all: --find-links=wheelhouse tendmemory
python -m pip --disable-pip-version-check check
python -I -B ci/installed.py
```

The last command checks the installed console entry point and version,
help, packaged explorer assets, demo, review counts, stale recall, live
pointer resolution, a missing register after a successful read and the
`session-start` and `claude-code-start` adapters. It also rehearses the
[four-week pilot](PILOT.md) with a fictional schedule. It checks that
batch recall and MCP show stale evidence, staged drafts stay out of recall,
and import and restore previews leave Git history unchanged. It checks
the basic support report and refuses editable installs.

It uses a temporary home, Git identity, stores and hook export
file, disables remote reads and removes its scratch directory on exit.
It starts no browser or server. A passing run prints the package and Python
versions and exits with status 0.

A missing dependency during offline installation usually means the wheel
directory lacks a compatible file. Rebuild that directory for the target
interpreter and platform. A missing explorer asset or demo file means the
wheel itself needs attention.

## Verify pipx and uvx offline

Use a disposable CI runner with Git, Python, pipx and uvx on PATH. The
launcher check uses the pip backend of pipx and requires its `--backend`
and `--fetch-python` options. On a connected build machine, add a wheel
for pip itself to the [offline wheel directory](#verify-a-wheel-offline).
Pipx needs it for its shared environment.

```sh
python -m pip download --only-binary=:all: --dest wheelhouse pip
```

Transfer the wheels, `ci/check_install.py` and `ci/installed.py` together.
Run the following on the test machine, from outside the source checkout.

```sh
python -I -B ci/check_install.py wheelhouse
```

If pipx reports that another account can change a directory, choose a
private temporary location under a trusted parent. On macOS or Linux with
a private home directory, use
`TMPDIR="$HOME" python -I -B ci/check_install.py wheelhouse`. On Windows,
set `TEMP` and `TMP` to a private directory for the job.

The check requires one Tend wheel. Each launcher receives a fresh home
and a local dependency source. The checker disables package indexes and
Python downloads, runs `pipx runpip tendmemory check`, and exercises
version, help, demo, stale and live recall, and both adapter entry points
with each launcher. The separate wheel check above verifies the explorer
assets. Keep the JSON output with the candidate's test results. It
includes the exact wheel digest, platform, Python and tool versions.

On 2026-12-12 the local `0.1.0.dev0` wheel passed on Linux x86_64 with
Python 3.12.14, pipx 1.17.12 and 1.21.2, and uvx 0.13.9. The tested
wheel SHA-256 was
`0d1c76a271de0849a1600ec5c0aecbc98d354dc5a56521952dfb5eb536c733bb`.
Repeat this check on each target platform and candidate wheel.
