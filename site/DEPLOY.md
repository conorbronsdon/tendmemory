# Hosting the documentation site

Status: proposal, written from memory of the Cloudflare Pages settings and
not checked against current Cloudflare documentation. Check the build image's
Python version setting and the `_headers` rules there before relying on them.

CI builds the site and uploads it as a workflow artifact
named `site`. Nothing deploys it. This file describes how the maintainer could
serve it on tendmemory.com with Cloudflare Pages, if that is the decision.

## Read the site locally

From the checkout, with Python 3.11 or newer in a virtual environment, run

```sh
python -m pip install --require-hashes -r site/requirements.txt
python site/test_site.py
python site/build_site.py --out site/_build
```

Open `site/_build/index.html` or copy the entire `_build` directory to
another device. The guides, navigation, page outlines, styles and schemas
work offline without JavaScript or a web server. On small screens, choose
**Browse guides**. **On this page** jumps between sections in longer guides.
Source files on GitHub and other external references require a connection.

## What gets served

`python site/build_site.py --out site/_build` writes a plain static tree:

```
index.html              from README.md
SECURITY.html           from SECURITY.md
docs/<NAME>.html        from docs/<NAME>.md
<directory>/index.html  from selected adapter, SDK, launcher and reference READMEs
eval/RULES.html         from eval/RULES.md
npm/RELEASING.html      from npm/RELEASING.md
schema/*.json           every JSON file whose $id starts with https://tendmemory.com/
style.css
```

Add a guide to `GUIDES` in `site/build_site.py` to choose its navigation
group and link text. New top-level Markdown files in `docs/` appear in
**More guides** until assigned. Other directories publish only listed guides.
Update the page inventory in `site/test_site.py` when adding a guide outside
`docs/`.

The schema files have to stay at those paths: the record and sidecar schemas
declare `$id`s `https://tendmemory.com/schema/record-schema.json` and
`https://tendmemory.com/schema/sidecar-schema.json`, and a validator that
fetches a `$id` expects the schema there. So the site must be served at the
root of `tendmemory.com`, not under a subpath.

## Option A: Cloudflare Pages builds from the repository

1. In the Cloudflare dashboard, create a Pages project connected to
   `conorbronsdon/tendmemory`, production branch `main`.
2. Build settings:
   - Build command:
     `pip install --require-hashes -r site/requirements.txt && python site/build_site.py --out site/_build`
   - Build output directory: `site/_build`
   - Environment variable `PYTHON_VERSION` = `3.12` (the build needs 3.11 or later).
3. Turn off preview deployments for pull requests from forks, or for all
   branches, so that unreviewed changes are never published under a
   `*.pages.dev` address.
4. Add the custom domain `tendmemory.com` (and `www.tendmemory.com` with a
   redirect to the apex) under the project's Custom domains. With the zone on
   Cloudflare, the DNS records are created for you.

This gives Cloudflare's GitHub app read access to the repository.

## Option B: GitHub Actions uploads a built artifact

Keep Cloudflare out of the repository and have a workflow deploy the output
that CI already builds, with Wrangler (`wrangler pages deploy site/_build
--project-name tendmemory`). That needs a Cloudflare API token, scoped to
Pages edit on one account, stored as a secret in a protected GitHub
environment with the maintainer as required reviewer. It is more moving
parts than Option A and a long-lived secret, so Option A is the suggestion.

## Headers

A `_headers` file in the output root sets response headers on Pages. A
reasonable start, if added to the build later:

```
/*
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin
  Content-Security-Policy: default-src 'none'; style-src 'self'; img-src 'self' https:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'

/schema/*
  Access-Control-Allow-Origin: *
  Content-Type: application/schema+json
```

The CORS header lets in-browser validators fetch the schemas. The pages use
no scripts, so the policy allows none.

## Before going live

- Decide the `tendmemory.com` DNS and whether email or anything else already
  uses the zone.
- Check that `https://tendmemory.com/schema/record-schema.json` returns the
  same bytes as `docs/record-schema.json` on `main`.
- Links from the site to files that are not pages go to GitHub at `main`.
  If the site should instead match a release, change `GITHUB_REF` in
  `site/build_site.py` to the tag at build time.
