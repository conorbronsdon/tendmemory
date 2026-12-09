# Memory impact in CI

Status: the `ci` module (stage 3, release 0.2). It is off in every preset;
turn it on with `tendmem config set modules.ci on`. [MODULES.md section 17](MODULES.md#17-read-receipts-ci-dependencies-ablation)
says what it is for, and [DESIGN.md section 5](DESIGN.md#memory-impact-in-code-review)
defines `impact`.

A code change is the most common reason a record's source span moves. The
`ci` module runs `impact` and `check --since` where changes are pushed and
reviewed: a pre-push hook on the developer's machine, and a GitHub Action on
the pull request. Both use the exit codes of `impact --ci`:

| Exit | Meaning |
|---|---|
| 0 | No record's selected span differs between the base and the head |
| 1 | At least one record's span differs, and it has no accepted proposal |
| 2 | A configuration error: no source root, not a git work tree, a base ref that names no commit |

Neither applies anything or changes a record. The report holds record ids,
read states, whether a proposal is open, and counts. It holds no claim text,
locator or quote, because the people who can read a pull request are not
always the people who can read the store. `--with-text` adds proposal diffs
for teams where the two audiences match. No proposal can be open until the
curator and apply path lands, so in this version every affected record
counts toward exit 1, and `--with-text` says so.

## The report

```
tendmem ci report --base REF [--out FILE] [--with-text]
```

Compares the base with the source repository's `HEAD`, prints the markdown
report (or writes it to `--out`), and exits 0, 1 or 2.

## The pre-push hook

```
tendmem ci install-hook [--force]
```

Writes `pre-push` into the hooks directory git uses for the store's source
repository (the `source_root` in `config.yaml`). The hook lives with the
code, never in the store, and `install-hook` refuses a source repository
inside the store. It will not replace a `pre-push` hook it did not write
unless you pass `--force`.

On each push, git hands the hook one line per ref. For each ref the hook
compares what the remote already has with what is being pushed:

- an updated ref: the remote's commit to the pushed commit;
- a new ref: the one commit where the pushed history leaves what the remote
  already has (from the remote-tracking refs); with no such single commit
  there is nothing to compare, and the ref passes;
- a deleted ref: nothing to compare, and it passes.

For the ref at `HEAD` it also runs `check --since` from that base, which
records the last check of exactly the records whose span changed. The push
stops with the worst exit code of its refs, so a push that changes a span
some record selects stops with 1 until someone looks at the records it
names. The hook runs `tendmem`, which must be on `PATH`.

## The GitHub Action

[`ci/github-action/action.yml`](../ci/github-action/action.yml) is a
composite action. Check out the code and the store first, with full history:
`impact` needs the base commit, and a store's receipts count only with the
commits that added them, so a shallow clone runs the store on its safest
configuration (no source root, no registry).

```yaml
on: pull_request
jobs:
  memory-impact:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: actions/checkout@v4
        with:
          repository: example-org/infra-memory
          path: .memory
          fetch-depth: 0
          persist-credentials: false
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - uses: conorbronsdon/tendmemory/ci/github-action@main
        with:
          store: .memory
```

The store's `source_root` must name the code checkout relative to the store
(`..` in this layout), and a person must have approved it, as for any
store. `persist-credentials: false` keeps the checkout from leaving the
job's token in `.git/config`, where anything that runs later in the job
could read it; the action needs no token.

Inputs:

| Input | Default | Meaning |
|---|---|---|
| `store` | required | The store directory, relative to the workspace |
| `base` | the pull request's base commit | The commit or ref to compare with |
| `with-text` | `false` | Add proposal diffs to the report |
| `install` | `true` | Install tendmemory with pip first; `false` when the `python` on `PATH` already has it |
| `package` | `tendmemory` (PyPI) | The pip requirement to install, passed to pip as given |

Outputs: `exit-code` and `report-file`. The report is written to a fresh
file under the runner's temp directory, never to a path in the checkout,
which the pull request controls; `report-file` names it. Only a report
tendmem wrote in that run reaches the job summary and `report-file`: when
tendmem did not run or wrote nothing, both stay empty and the job fails
with its exit code. The action needs no secret and no write permission, and it posts no
comment; a workflow that wants a comment can post the report file with its
own step and token.

Inputs reach the action's script only through environment variables, never
by substitution into the script, so a branch name or ref cannot run as
shell. The checkout is the pull request's, so no Python step runs from it:
the install and the report both run from `$RUNNER_TEMP` with `python -I`,
which keeps the working directory and `PYTHONPATH` off `sys.path`, so a
`pip` or `tendmemory` package planted in the checkout never runs. The
`package` input is not checked: pip takes it as given, a path or URL
included, so it is trusted as the workflow author's choice. Keep it a
fixed value in the workflow file, never one the pull request can set. `tests/test_ci_module.py` runs the action's steps through a local
harness, as a runner would, and pushes to a local bare repository through
the hook; CI never calls GitHub for either.
