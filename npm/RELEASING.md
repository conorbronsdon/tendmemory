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
4. If npm has no trusted publisher for the package yet, add it now (see
   below).
5. Start the npm workflow on the release tag, for example
   `gh workflow run npm-publish.yml --ref v0.1.0a2`. It refuses any other
   branch or tag, and a version that is not on PyPI.
6. Until the first full release, move the `latest` tag by hand (see
   [which version people get](#which-version-people-get)).

## Trusted publishing with provenance

npm trusted publishing lets a GitHub Actions job publish with a short-lived
OIDC token instead of a stored npm token, and npm then attaches a provenance
statement that links the package to the commit and workflow run that built
it. There is no long-lived secret to leak.

One-time setup, by the maintainer:

1. **npm package (done).** npm needs the package to exist before it accepts a
   trusted publisher, so `0.1.0-alpha.1` was published by hand from the
   `v0.1.0a1` tag. It has no provenance. npm accepts a version only once, so
   do not run the workflow for that version.
2. **Trusted publisher (at the next release).** Add it just before you start
   the workflow: npm drops a new trusted publisher that has not published
   within two days, and you then have to delete it and add it again. On
   npmjs.com, in the package settings, choose GitHub Actions, repository
   `conorbronsdon/tendmemory`, workflow file `npm-publish.yml`, environment
   `npm-publish`. Allow `npm publish`; a new trusted publisher allows only
   `npm stage publish` by default, which the workflow does not use. npm does
   not check these values when you save them, so read them back. After the
   workflow has published once, set the package to require two-factor
   authentication and disallow tokens, so only the trusted workflow can
   publish.
3. **Protected environment (done).** To recreate it, open the repository
   settings, create the environment `npm-publish`, add the maintainer as a
   required reviewer, and allow only tags that match `v*`. Turn off "Allow
   administrators to bypass configured protection rules" for this environment;
   otherwise a repository admin can publish without the review. Also tick
   "Prevent self-review" if anyone other than the maintainer can start the
   workflow. Every run then waits for a person to approve it.

Check the npm documentation on trusted publishing before step 2; the
required npm version and settings may have changed since this was written.
It needed npm 11.5.1 or later then, which Node 24 includes.

## Which version people get

`npx tendmemory` runs whatever npm's `latest` tag points at. The workflow
publishes prereleases to `next` and leaves `latest` alone, so that
`npx tendmemory` keeps resolving to the last full release.

There is no full release yet. npm pointed `latest` at `0.1.0-alpha.1`, the
first version, and it stays there until someone moves it. After each
prerelease before the first full release, run this while signed in to npm,
with the new version:

```sh
npm dist-tag add tendmemory@0.1.0-alpha.2 latest
```

Stop once a full release is out. `npm dist-tag ls tendmemory` shows both tags.

npm also lists `0.0.0-stage`, a placeholder it created while it processed the
first version. Nothing points at it.

## Notes on the workflow

- `npm/LICENSE` and `npm/NOTICE` are copies of the repository's, listed in
  `files`. A launcher test fails if they drift from the root copies, and
  another checks with `npm pack --dry-run --json` that both are in the
  tarball.
- After publishing, check the package page on npmjs.com for the provenance
  badge, and run `npx tendmemory@<version> --help` on a machine with `uvx`.
