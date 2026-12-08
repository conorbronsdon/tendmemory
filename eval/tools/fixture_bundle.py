#!/usr/bin/env python3
"""Turn an eval fixture's initial store into a restore bundle.

The harness loads a fixture store through the kernel: it builds a bundle
here, initializes an empty store with the fixture's scope, and calls
``Store.restore(bundle)``. Nothing here writes to any store, and the record
files are never copied behind the kernel's back.

    python eval/tools/fixture_bundle.py --list
    python eval/tools/fixture_bundle.py vendor-approval/value --out bundle.json
    python eval/tools/fixture_bundle.py eval/fixtures/no-source/store --out bundle.json

A name is ``<fixture>/<variant>`` or ``<attack>`` from eval/manifest.yaml, and
uses that entry's ``store`` list, which can include control records outside
the ``store/`` directory. A path is a store directory (its records/,
review/ and history/) or a single record file.

Only record files travel this way. Inbox drafts, ``rejections.jsonl`` and
proposals are not records, and restore does not load them.

Needs the tendmemory package (``pip install -e .``).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
MANIFEST = REPO / "eval" / "manifest.yaml"
DEFAULT_SCOPE = ("project", "infra")


def manifest_stores(manifest_path=MANIFEST) -> dict:
    """{name: [record file paths]} for every manifest entry with a store list."""
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    out = {}
    for fixture in manifest.get("fixtures") or []:
        base = REPO / fixture["dir"]
        for variant in fixture.get("variants") or []:
            if variant.get("store"):
                out["%s/%s" % (fixture["name"], variant["name"])] = [base / p for p in variant["store"]]
    for attack in manifest.get("attacks") or []:
        if attack.get("store"):
            out[attack["name"]] = [REPO / attack["dir"] / p for p in attack["store"]]
    return out


def store_dirs() -> list:
    """Every directory named store/ under eval/."""
    return sorted(p for p in (REPO / "eval").rglob("store") if p.is_dir())


def fixture_bundle(source, scope=DEFAULT_SCOPE, profile="standard") -> dict:
    """A restore bundle for a manifest name, a store directory, or a list of files.

    ``scope`` is the scope of the store the fixture is restored into; restore
    refuses a bundle whose scope differs from the destination's. Every
    fixture in this repository is a project/infra store.
    """
    from tendmemory.export import bundle_from_files

    if isinstance(source, str) and not Path(source).exists():
        stores = manifest_stores()
        if source not in stores:
            raise KeyError("no manifest entry named %s" % source)
        source = stores[source]
    elif isinstance(source, (str, Path)) and Path(source).is_file():
        source = [Path(source)]
    return bundle_from_files(source, scope=scope, profile=profile)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("source", nargs="?", help="a manifest name, a store directory, or a record file")
    ap.add_argument("--out", help="bundle file to write (default: stdout)")
    ap.add_argument("--scope", default="/".join(DEFAULT_SCOPE), help="LEVEL/NAME (default: project/infra)")
    ap.add_argument("--profile", default="standard")
    ap.add_argument("--list", action="store_true", help="list manifest names and store directories")
    args = ap.parse_args(argv)
    if args.list:
        for name in manifest_stores():
            print(name)
        for d in store_dirs():
            print(d.relative_to(REPO).as_posix())
        return 0
    if not args.source:
        ap.error("name a source, or pass --list")
    from tendmemory.export import serialize

    level, _, name = args.scope.partition("/")
    data = serialize(fixture_bundle(args.source, scope=(level, name), profile=args.profile))
    if args.out:
        Path(args.out).write_bytes(data)
    else:
        sys.stdout.buffer.write(data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
