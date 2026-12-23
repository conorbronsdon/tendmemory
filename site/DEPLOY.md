# Hosting the documentation site

The site is served at https://tendmemory.com by an assets-only Cloudflare
Worker, `tendmemory-site`, set up in `site/wrangler.jsonc`. The maintainer
deploys it by hand; CI builds the site and uploads it as a workflow artifact
named `site`, but deploys nothing.

## Deploy

From a clean checkout of `main`, with Python 3.11 or newer in a virtual
environment and signed in to Wrangler:

```sh
python -m pip install --require-hashes -r site/requirements.txt
python site/test_site.py
python site/build_site.py --out site/_build
npx wrangler deploy --config site/wrangler.jsonc
```

The two hostnames are Worker custom domains, so Cloudflare manages their DNS
records and certificates. `www` serves the same pages; the home page names
the bare domain as canonical. To go back to an earlier version, run
`npx wrangler rollback --config site/wrangler.jsonc`.

After a deploy, check that the home page loads and that
`https://tendmemory.com/schema/record-schema.json` returns the same bytes as
`docs/record-schema.json`.

## Read the site locally

From the checkout, with Python 3.11 or newer in a virtual environment, run

```sh
python -m pip install --require-hashes -r site/requirements.txt
python site/test_site.py
python site/build_site.py --out site/_build
```

Open `site/_build/overview.html` or copy the entire `_build` directory to
another device. The guides, navigation, page outlines, styles and schemas
work offline without JavaScript or a web server. On small screens, choose
**Browse guides**. **On this page** jumps between sections in longer guides.
Source files on GitHub and other external references require a connection.

## What gets served

`python site/build_site.py --out site/_build` writes a plain static tree:

```
index.html              from site/landing.html
overview.html           from README.md
SECURITY.html           from SECURITY.md
docs/<NAME>.html        from docs/<NAME>.md
<directory>/index.html  from selected adapter, SDK, launcher and reference READMEs
eval/RULES.html         from eval/RULES.md
npm/RELEASING.html      from npm/RELEASING.md
schema/*.json           every JSON file whose $id starts with https://tendmemory.com/
style.css, landing.css, favicon.svg, explorer.png, _headers
explorer/*              the recorded explorer screens
art/*                   the home page's pictures, made with an image model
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

## Recorded explorer

`site/explorer/` is a click-through copy of `tendmem ui --demo`, linked from
the home page. The pages are saved screens and run no script. After a change
to the explorer or its demo data, record them again with
`python site/record_explorer.py` and look at them before committing. It needs
`playwright` and Chrome.

## Headers

`site/_headers` is copied into the output and sets the response headers. The
pages use no scripts, so the content policy allows none. The CORS header lets
in-browser validators fetch the schemas.

Links from the site to files that are not pages go to GitHub at `main`. If
the site should instead match a release, change `GITHUB_REF` in
`site/build_site.py` to the tag at build time.
