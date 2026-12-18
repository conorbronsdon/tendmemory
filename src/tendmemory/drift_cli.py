"""`tendmem drift`: the context-drift integration's commands (drift.py)."""
from __future__ import annotations

import sys
from pathlib import Path

from . import drift
from .store import _ts


def _root(store):
    root = store.source_root(remote_sources=False).root
    return Path(root) if root is not None else None


def cmd_sources(args, open_store) -> int:
    store = open_store(args)
    root = _root(store)
    manifest = Path(args.manifest) if args.manifest else (root / ".ssot.yaml" if root else None)
    if manifest is None or root is None:
        print("refused: no source_root is configured, and no --manifest was given", file=sys.stderr)
        return 2
    try:
        found = drift.candidates(drift.load_manifest(manifest), root)
    except drift.DriftError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return 2
    sys.stdout.write(found.yaml())
    for s in found.skipped:
        print("skipped %s: %s" % (s["fact"], s["reason"]), file=sys.stderr)
    print("note: these are candidates. Add the ones you want to sources.yaml yourself, then "
          "`tendmem registry approve` and a person's `config confirm`.", file=sys.stderr)
    return 0


def cmd_events(args, open_store) -> int:
    store = open_store(args)
    try:
        found = drift.events(store, drift.read_report(args.report), _ts(store.clock()))
    except drift.DriftError as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return 2
    for rid, marks in sorted(found.marked.items()):
        print("%s: %s" % (rid, "; ".join("%s %s" % (m["fact"], m["status"]) for m in marks)))
    print("drift events: %d facts moved or drifted, %d records marked" % (len(found.facts), len(found.marked)))
    return found.exit_code


def cmd_budget(args, open_store) -> int:
    store = open_store(args)
    checker = drift.find_checker(args.checker)
    root = _root(store)
    if checker is None or root is None:
        print("refused: %s" % ("no context-drift checker found (--checker or $%s)" % drift.CHECKER_ENV
                                if checker is None else "no source_root is configured"), file=sys.stderr)
        return 2
    code, data, problem = drift.run_checker(checker, ["budget", "--json", "--root", str(root)])
    if problem:
        print("refused: %s" % problem, file=sys.stderr)
        return 2
    for line in drift.budget_lines(data):
        print(line)
    return 1 if code else 0


def lint_lines(store) -> list:
    checker = drift.find_checker()
    root = _root(store)
    if checker is None:
        return ["context-drift: no checker found ($%s); instruction files were not checked" % drift.CHECKER_ENV]
    if root is None or not (root / ".ssot.yaml").is_file():
        return ["context-drift: no .ssot.yaml in the source root; instruction files were not checked"]
    _, data, problem = drift.run_checker(checker, ["check", "--json", "--root", str(root), "-f",
                                                   str(root / ".ssot.yaml")])
    if problem:
        return ["context-drift: %s" % problem]
    return ["context-drift: %s" % line for line in drift.check_lines(data)]


def add_parsers(sub, open_store) -> None:
    s = sub.add_parser("drift", help="context-drift integration: source candidates, change events, budgets")
    dsub = s.add_subparsers(dest="drift_cmd", required=True)
    c = dsub.add_parser("sources", help="print sources.yaml entries for the manifest's canonicals")
    c.add_argument("--manifest", metavar="FILE", help="default: .ssot.yaml in the source root")
    c.set_defaults(func=lambda a: cmd_sources(a, open_store))
    c = dsub.add_parser("events", help="mark records that cite a moved or drifted canonical")
    c.add_argument("--report", required=True, metavar="FILE", help="the checker's check --json output")
    c.set_defaults(func=lambda a: cmd_events(a, open_store))
    c = dsub.add_parser("budget", help="run the checker's budget over the source root")
    c.add_argument("--checker", metavar="PATH", help="ssot_check.py (default: $%s)" % drift.CHECKER_ENV)
    c.set_defaults(func=lambda a: cmd_budget(a, open_store))
