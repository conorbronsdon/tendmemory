# Contributing

Thanks for trying tendmemory. The project is pre-release, so reports from
real use are the most useful thing you can send.

## Report a problem

Open an [issue](https://github.com/conorbronsdon/tendmemory/issues/new/choose).
Say what you ran, what you expected and what happened, with the output of
`tendmem --version`.

**Never attach a store, an export, a terminal transcript or a real source
file.** A store's records and Git history can hold private text. Rebuild the
problem with made-up data instead. With a
[Git name and email configured](docs/INSTALL.md#2-install-from-the-checkout)
and outside any Git checkout, `tendmem init --demo NAME` gives you scratch stores at `NAME/store` and
`NAME/pointer-store` to start from. If you need installation details, run
`tendmem --store NAME/store doctor --support` against that scratch store,
read its JSON and remove anything you would not post publicly.

Report security problems privately, as [SECURITY.md](SECURITY.md) describes.
Do not open a public issue for them.

Disagreeing with the design is welcome. Open an issue that names the
section of [docs/DESIGN.md](docs/DESIGN.md) you think is wrong.

## Set up a checkout

You need Python 3.10 or newer and Git.

```sh
git clone https://github.com/conorbronsdon/tendmemory.git
cd tendmemory
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[test]"
```

On Windows, in PowerShell:

```powershell
git clone https://github.com/conorbronsdon/tendmemory.git
cd tendmemory
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[test]"
```

## Run the checks

CI runs three checks on every pull request, on Linux, macOS and Windows.

```sh
python conformance/check.py           # after a schema, example or conformance case change
python eval/tools/check_fixtures.py   # after any change under eval/
pytest -q                             # after any code change
```

The full test suite is large and can take over an hour on one core. While
you work, run the test files for the area you changed, for example
`pytest -q tests/test_recall.py`, and let CI run the rest. If you edit the
documentation site or a guide it publishes, also run
`python site/test_site.py`. If you change its styles, also run
`python site/test_browser.py`, which needs Chrome or Chromium.

## Send a change

- Keep a pull request to one change, and explain the problem it solves.
- Change the spec or schema first, then the docs and examples that
  describe it. [AGENTS.md](AGENTS.md) lists the repository's rules, and
  they apply to people too.
- Decisions and conformance tests in `docs/DESIGN.md` are numbered.
  Append new ones and never renumber.
- Sign off each commit with the
  [Developer Certificate of Origin](https://developercertificate.org/):
  `git commit -s`. Contributions are accepted under the
  [Apache License 2.0](LICENSE).

For a large change, open an issue first so we can agree on the approach
before you write it.
