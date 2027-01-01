# Releasing the npm launcher

Publishing is the maintainer's decision. The
[workflow](../.github/workflows/npm-publish.yml) runs only when someone starts
it by hand.

## Order of a release

The launcher pins one exact Python version, so the Python package has to be
on PyPI before the launcher that points at it:

1. Set the version in `pyproject.toml` and `src/tendmemory/__init__.py`.
2. Set `npm/package.json`: `tendmemory.pythonVersion` to the same string, and
   `version` to its semver form (`python npm/check_version.py` prints the
   expected value when they differ).
3. Publish the Python package to PyPI.
4. Start the npm workflow on the release tag, for example
   `gh workflow run npm-publish.yml --ref v0.1.0a1`. It refuses any other
   branch or tag, and a version that is not on PyPI.

## Trusted publishing with provenance

npm trusted publishing lets a GitHub Actions job publish with a short-lived
OIDC token instead of a stored npm token, and npm then attaches a provenance
statement that links the package to the commit and workflow run that built
it. There is no long-lived secret to leak.

One-time setup, by the maintainer:

1. **npm package.** Check that the name `tendmemory` is still free on npm.
   npm configures trusted publishers on a package's settings page, so the
   package may need to exist first. If so, publish the first version by hand
   once its Python version is on PyPI. From the root of a clean checkout of
   the release tag, run `npm publish ./npm --access public --tag next`.
   npm accepts a version only once, so do not run the workflow for that
   version. It has no provenance; the workflow takes over with the next one.
2. **Trusted publisher.** On npmjs.com, in the package settings, add a
   trusted publisher: GitHub Actions, repository `conorbronsdon/tendmemory`,
   workflow file `npm-publish.yml`, environment `npm-publish`. Then set the
   package to require two-factor authentication and disallow tokens, so only
   the trusted workflow can publish.
3. **Protected environment.** In the repository settings, create the
   environment `npm-publish`, add the maintainer as a required reviewer, and
   allow only tags that match `v*`. Turn off "Allow administrators to bypass
   configured protection rules" for this environment; otherwise a repository
   admin can publish without the review. Also tick "Prevent self-review" if
   anyone other than the maintainer can start the workflow. Every run then
   waits for a person to approve it.

Check the npm documentation on trusted publishing before step 2; the
required npm version and settings may have changed since this was written.
It needed npm 11.5.1 or later then, which Node 24 includes.

## Notes on the workflow

- Prerelease versions such as `0.1.0-alpha.1` go to the `next` tag, so
  `npx tendmemory` keeps resolving to the last full release.
- `npm/LICENSE` and `npm/NOTICE` are copies of the repository's, listed in
  `files`. A launcher test fails if they drift from the root copies, and
  another checks with `npm pack --dry-run --json` that both are in the
  tarball.
- After publishing, check the package page on npmjs.com for the provenance
  badge, and run `npx tendmemory@<version> --help` on a machine with `uvx`.
