"""Read-only impact check for the pre-commit framework's pre-push stage."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from . import ci
from .store import Store, StoreError
from .textsafe import visible


def _error(reason: str) -> int:
    print("tendmem-impact: configuration error: " + reason, file=sys.stderr)
    return ci.EXIT_CONFIG


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--store", default=os.environ.get("TENDMEM_STORE"),
                        help="store path, relative to the source checkout or absolute")
    args = parser.parse_args(argv)
    base = os.environ.get("PRE_COMMIT_FROM_REF", "")
    head = os.environ.get("PRE_COMMIT_TO_REF", "")
    if not base.strip() or not head.strip():
        return _error("pre-push needs PRE_COMMIT_FROM_REF and PRE_COMMIT_TO_REF. "
                      "For a manual run supply --from-ref and --to-ref")
    if not args.store or not args.store.strip():
        return _error("set TENDMEM_STORE or pass --store PATH")
    try:
        store = Store(args.store, runtime="pre-commit")
        store._require_receipted_config()
        if not store.config["modules"].get("ci"):
            return _error("enable modules.ci in the selected store")
        root = store.source_root(remote_sources=False)
        if root.problem():
            return _error("check the store's configured source_root")
        # The framework runs from the checkout root. A source_root below
        # it is fine, but an unrelated clone can resolve the same refs.
        top = ci._git(root.root, "rev-parse", "--show-toplevel")
        checkout = Path(os.fsdecode(top.stdout.rstrip(b"\r\n")))
        if top.returncode or not checkout.is_absolute() or not checkout.samefile(Path.cwd()):
            return _error("source_root must belong to the checkout being pushed")
        # The pushed commit can differ from HEAD. ci.pre_push also updates
        # the disposable check cache, so use the read-only comparison here.
        report = ci.report(store, base, head)
    except (StoreError, OSError, ValueError, RecursionError):
        return _error("check the store, approved configuration and source checkout")
    if report.exit_code == ci.EXIT_CONFIG:
        # Git's diagnostic can contain a private path or the supplied ref.
        return _error("check that both refs resolve to commits locally and the store is readable")
    sys.stdout.write(visible(report.markdown()))
    if report.exit_code == ci.EXIT_AFFECTED:
        print("Review affected records with tendmem --store STORE why ID before pushing.")
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
