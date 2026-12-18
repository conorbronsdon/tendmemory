# Find definitions in one subproject

When several projects share a repository, the top-level test command may
do something different from the one you run in `apps/web`. Pass the
project directory explicitly to [suggest](SELECTORS.md) to check that
project's definitions.

```sh
tendmem suggest --directory apps/web --claim "Run npm test." --json
tendmem suggest --directory apps/web --claim "Use make -C apps/web fast."
tendmem suggest --directory apps/web --claim "See Setup in docs/start.md."
tendmem suggest --directory apps/web --claim "Set TEST_MODE for the preview."
```

| Mention | Candidate inside `apps/web` |
| --- | --- |
| `npm test` | `package.json`, field `$.scripts.test` |
| `make -C apps/web fast` | `Makefile`, target `fast` and its tabbed recipe |
| `Setup in docs/start.md` | `docs/start.md`, heading `Setup` |
| `TEST_MODE` | An assignment in `.env.example`, `.env.sample` or `.env.template` |

Use a simple directory relative to the configured source root, with
forward slashes and no spaces, leading `./` or trailing slash. Paths in
the claim are relative to that directory. Returned references include
the directory, so a suggestion for `apps/web/package.json` can be used
directly with `capture --source` after you inspect the selected span.

For simple commands, Tend also recognizes an immediate `-C` or
`--directory` after `make` or `gmake`, `--prefix` after `npm`, `-C` after
`pnpm`, and `--cwd` after `yarn` or `bun`. Use the same path in the
command and in `--directory`. Tend never runs these commands.

This mode is read-only. It checks up to eight candidate files and
twelve selectors and never retries a missing definition at the repository
root. To check one specific file or use interactive capture, omit
`--directory` and pass the full source-root-relative `--source` path.
