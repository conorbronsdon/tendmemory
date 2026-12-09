"""`tendmem ci`: the ci module's commands (ci.py, docs/CI.md)."""
from __future__ import annotations

import sys
from pathlib import Path

from . import ci
from .store import StoreError


def cmd_ci_report(args, open_store) -> int:
    store = open_store(args)
    if not args.base:
        report = ci.Report(exit_code=ci.EXIT_CONFIG, error="no base ref was given")
    else:
        report = ci.report(store, args.base, "HEAD", args.repo)
    text = report.markdown(with_text=args.with_text)
    if args.out:
        try:
            ci.replace_file(Path(args.out), text, "the report path")
        except (StoreError, OSError) as exc:
            print("refused: %s" % (exc if isinstance(exc, StoreError) else type(exc).__name__), file=sys.stderr)
            return ci.EXIT_CONFIG
    else:
        sys.stdout.write(text)
    if report.error:
        print("configuration error: %s" % report.error, file=sys.stderr)
    return report.exit_code


def cmd_ci_pre_push(args, open_store) -> int:
    try:
        store = open_store(args)
    except StoreError as exc:
        print("tendmem pre-push: configuration error: %s" % exc, file=sys.stderr)
        return ci.EXIT_CONFIG
    code, reports = ci.pre_push(store, sys.stdin.read().splitlines(), remote=args.remote or "origin")
    for r in reports:
        sys.stderr.write(r.markdown())
    if code == ci.EXIT_AFFECTED:
        print("tendmem pre-push: this push changes spans that memory records select; review them "
              "(tendmem why ID) before pushing", file=sys.stderr)
    return code


def cmd_ci_install_hook(args, open_store) -> int:
    path = ci.install_hook(open_store(args), repo=args.repo, force=args.force)
    print("installed the pre-push hook at %s" % path)
    return 0


def add_parsers(sub, open_store) -> None:
    s = sub.add_parser("ci", help="memory impact as a pre-push hook and a CI report (the ci module)")
    csub = s.add_subparsers(dest="ci_cmd", required=True)
    c = csub.add_parser("report", help="markdown report of records a diff changes; exit 0, 1 or 2")
    c.add_argument("--base", metavar="REF")
    c.add_argument("--repo", metavar="PATH", help="source repository (default: source_root)")
    c.add_argument("--out", metavar="FILE")
    c.add_argument("--with-text", action="store_true", help="add proposal diffs, for audiences that may read the store")
    c.set_defaults(func=lambda a: cmd_ci_report(a, open_store))
    c = csub.add_parser("pre-push", help="what the pre-push hook runs; reads git's pre-push lines on stdin")
    c.add_argument("--remote", metavar="NAME")
    c.set_defaults(func=lambda a: cmd_ci_pre_push(a, open_store))
    c = csub.add_parser("install-hook", help="write the pre-push hook into the source repository")
    c.add_argument("--repo", metavar="PATH", help="source repository (default: source_root)")
    c.add_argument("--force", action="store_true", help="replace a pre-push hook tendmem did not write")
    c.set_defaults(func=lambda a: cmd_ci_install_hook(a, open_store))
