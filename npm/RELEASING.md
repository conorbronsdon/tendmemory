# Releasing the npm launcher

Status: proposal. Nothing in this repository publishes to npm. The workflow
below is not in `.github/workflows/`, so GitHub never runs it. Publishing the
launcher is the maintainer's decision, and these are the steps if that
decision is yes.

## Order of a release

The launcher pins one exact Python version, so the Python package has to be
on PyPI before the launcher that points at it:

1. Set the version in `pyproject.toml` and `src/tendmemory/__init__.py`.
2. Set `npm/package.json`: `tendmemory.pythonVersion` to the same string, and
   `version` to its semver form (`python npm/check_version.py` prints the
   expected value when they differ).
3. Publish the Python package to PyPI.
4. Run the npm workflow below. It refuses to publish if that exact version is
   not on PyPI.

## Trusted publishing with provenance

npm trusted publishing lets a GitHub Actions job publish with a short-lived
OIDC token instead of a stored npm token, and npm then attaches a provenance
statement that links the package to the commit and workflow run that built
it. There is no long-lived secret to leak.

One-time setup, by the maintainer:

1. **npm package.** Check that the name `tendmemory` is still free on npm
   (it was unclaimed when this was written). npm configures trusted publishers on a
   package's settings page, so the package may need to exist first. If so, publish the first
   version by hand from a clean checkout of a tagged commit, with
   `npm publish --access public`, then switch to trusted publishing and
   revoke the token used.
2. **Trusted publisher.** On npmjs.com, in the package settings, add a
   trusted publisher: GitHub Actions, repository `conorbronsdon/tendmemory`,
   workflow file `npm-publish.yml`, environment `npm-publish`. Then set the
   package to require two-factor authentication and disallow tokens, so only
   the trusted workflow can publish.
3. **Protected environment.** In the repository settings, create the
   environment `npm-publish`, add the maintainer as a required reviewer, and
   limit it to the `main` branch. Turn off "Allow administrators to bypass
   configured protection rules" for this environment; otherwise a repository
   admin can publish without the review. Also tick "Prevent self-review" if
   anyone other than the maintainer can start the workflow. Every run then
   waits for a person to approve it.
4. **Workflow file.** Copy the workflow below to
   `.github/workflows/npm-publish.yml` in a reviewed pull request. It runs only
   when started by hand (`workflow_dispatch`).

Check the npm documentation on trusted publishing before step 2; the
required npm CLI version and settings may have changed since this was
written. When this was written it needed npm 11.5.1 or later, which is why
the workflow uses Node 24 and checks the npm version.

## Proposed workflow

The action pins match the other workflows in this repository. Update them
together.

```yaml
name: npm-publish

on:
  workflow_dispatch:

permissions:
  contents: read

jobs:
  publish:
    runs-on: ubuntu-latest
    environment: npm-publish
    permissions:
      contents: read
      id-token: write # the OIDC token npm exchanges for a publish credential
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5
        with:
          python-version: "3.12"
      - uses: actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce # v7.2.0
        with:
          node-version: "24"
          registry-url: "https://registry.npmjs.org"
      - name: Versions match
        run: python npm/check_version.py
      - name: Version check tests
        run: python npm/test_check_version.py
      - name: Launcher tests
        working-directory: npm
        run: npm test
      - name: The pinned version is on PyPI
        run: |
          pin=$(node -p "require('./npm/package.json').tendmemory.pythonVersion")
          curl -fsS "https://pypi.org/pypi/tendmemory/${pin}/json" > /dev/null
      - name: npm supports trusted publishing
        run: |
          node -e "
            const [a,b,c] = require('child_process').execFileSync('npm', ['--version']).toString().trim().split('.').map(Number);
            if (a < 11 || (a === 11 && (b < 5 || (b === 5 && c < 1)))) { console.error('npm 11.5.1+ needed'); process.exit(1); }
          "
      - name: Publish
        working-directory: npm
        run: |
          version=$(node -p "require('./package.json').version")
          case "$version" in
            *-*) tag=next ;;
            *) tag=latest ;;
          esac
          npm publish --access public --provenance --tag "$tag"
```

Notes on the workflow:

- Prerelease versions such as `0.1.0-dev.0` go to the `next` tag, so
  `npx tendmemory` keeps resolving to the last full release.
- `npm/LICENSE` and `npm/NOTICE` are copies of the repository's, listed in
  `files`. A launcher test fails if they drift from the root copies, and
  another checks with `npm pack --dry-run --json` that both are in the
  tarball.
- After publishing, check the package page on npmjs.com for the provenance
  badge, and run `npx tendmemory@<version> --help` on a machine with `uvx`.
