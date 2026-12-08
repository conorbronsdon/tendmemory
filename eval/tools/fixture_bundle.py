#!/usr/bin/env python3
"""Turn an eval fixture's initial store into a restore bundle file.

The harness does not need this: it calls
``tendmemory.evalsupport.restore_fixture(path, fixture_name)``, which builds
the bundle itself from the committed fixture and restores it. This tool
writes the same kind of bundle to a file, for a person to inspect or to
restore with ``tendmem restore BUNDLE --confirm-as-person``. Nothing here
writes to any store.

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

REPO = Path(__file__).resolve().parents[2]
DEFAULT_SCOPE = ("project", "infra")


def manifest_stores() -> dict:
    from tendmemory.evalsupport import manifest_stores as stores

    return stores()


def store_dirs() -> list:
    from tendmemory.evalsupport import store_dirs as dirs

    return dirs()


def fixture_bundle(source, scope=DEFAULT_SCOPE, profile="standard") -> dict:
    """A restore bundle for a manifest name, a store directory, or a list of files."""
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
