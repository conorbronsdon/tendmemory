# Releasing the npm launcher

The launcher is released with the Python package: merging a version bump
publishes both. See [docs/RELEASE.md](../docs/RELEASE.md).

The launcher pins one exact Python version, so the
[npm workflow](../.github/workflows/npm-publish.yml) runs last. The publish
workflow starts it on the release tag. It refuses any other branch or tag, and
a version that is not on PyPI. To run it again on its own:

```sh
gh workflow run npm-publish.yml --ref v0.1.0a2
```

In `npm/package.json`, set `tendmemory.pythonVersion` to the Python version and
`version` to its semver form (`python npm/check_version.py` prints the expected
value when they differ).

## Trusted publishing with provenance

npm trusted publishing lets a GitHub Actions job publish with a short-lived
OIDC token instead of a stored npm token, and npm then attaches a provenance
statement that links the package to the commit and workflow run that built
it. There is no long-lived secret to leak.

These settings are in place:

- **npm trusted publisher:** GitHub Actions, repository
  `conorbronsdon/tendmemory`, workflow file `npm-publish.yml`, environment
  `npm-publish`, allowed to run `npm publish`. npm does not check these values
  when you save them, and it drops a new trusted publisher that has not
  published within two days.
- **npm package access:** two-factor authentication is required and tokens that
  bypass it are not allowed.
- **GitHub environment `npm-publish`:** allows only tags that match `v*`. Adding
  a required reviewer makes every npm release wait for approval.

`0.1.0-alpha.1` was published by hand from the `v0.1.0a1` tag, so it has no
provenance.

Check the npm documentation on trusted publishing before you change these; the
required npm version and settings may have changed since this was written.
It needed npm 11.5.1 or later then, which Node 24 includes.

## Which version people get

`npx tendmemory` runs whatever npm's `latest` tag points at. Until the first
full release, the workflow publishes each prerelease as `latest`, so everyone
gets the newest one. After that, prereleases go to `next`, and `latest` stays on
the last full release. `npm dist-tag ls tendmemory` shows the tags.

npm also lists `0.0.0-stage`, a placeholder it created while it processed the
first version. Nothing points at it.

## Notes on the workflow

- `npm/LICENSE` and `npm/NOTICE` are copies of the repository's, listed in
  `files`. A launcher test fails if they drift from the root copies, and
  another checks with `npm pack --dry-run --json` that both are in the
  tarball.
- After publishing, check the package page on npmjs.com for the provenance
  badge, and run `npx tendmemory@<version> --help` on a machine with `uvx`.
