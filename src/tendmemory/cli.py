"""The tendmem command line. Every other interface will call the same kernel."""
from __future__ import annotations

import argparse
import json
import os
import sys

import yaml

from . import __version__
from . import authority as auth
from . import config as cfg
from .person import PersonRequired
from .recordfile import render_record_file
from .store import CaptureInput, SourceInput, Store, StoreError, SubjectHeld, valid_id

EXIT_REFUSED = 1
EXIT_INELIGIBLE = 3
EXIT_PERSON = 4


class _SourceAction(argparse.Action):
    """--source and --external-source append a source; --quote attaches to the last one."""

    def __call__(self, parser, namespace, values, option_string=None):
        sources = getattr(namespace, "sources", None) or []
        if option_string == "--quote":
            if not sources:
                parser.error("--quote must follow a --source or --external-source")
            if sources[-1].quote is not None:
                parser.error("each source takes one --quote")
            sources[-1].quote = values
        else:
            channel = auth.CHANNEL_EXTERNAL if option_string == "--external-source" else auth.CHANNEL_AGENT
            sources.append(SourceInput(ref=values, channel=channel))
        namespace.sources = sources


def _invalidation(text: str) -> dict:
    kind, _, rest = text.partition(":")
    kind = kind.strip()
    if kind == "date_reached":
        date, _, detail = rest.strip().partition(" ")
        cond = {"kind": kind, "date": date}
        if detail.strip():
            cond["detail"] = detail.strip()
        return cond
    cond = {"kind": kind}
    if rest.strip():
        cond["detail"] = rest.strip()
    return cond


def _store(args) -> Store:
    root = args.store or os.environ.get("TENDMEM_STORE") or os.getcwd()
    store = Store(root, runtime=args.runtime)
    if store.config_warning:
        print("warning: " + store.config_warning, file=sys.stderr)
    return store


def cmd_init(args) -> int:
    store, pending = Store.init(
        args.path, profile=args.profile, import_mode=args.import_mode, scope_level=args.scope,
        scope_name=args.scope_name, principal=args.principal, writers=args.writers,
        runtime=args.runtime,
    )
    print("initialized %s store at %s" % (args.profile, store.root))
    for warning in getattr(store, "init_warnings", []):
        print("warning: " + warning, file=sys.stderr)
    for rid in pending:
        print("import.mode=active_labeled is pending as %s; the store stays in propose until a "
              "person runs: tendmem config confirm %s --confirm-as-person" % (rid, rid))
    return 0


def cmd_capture(args) -> int:
    store = _store(args)
    inp = CaptureInput(
        claim=args.claim, subject=args.subject, sources=args.sources or [], id=args.id,
        mode=args.mode, status=args.status, type=args.type, stance=args.stance,
        event_stage=args.event_stage, valid_from=args.valid_from,
        invalidated_if=[_invalidation(t) for t in args.invalidated_if or []],
        volatility=args.volatility, consequence=args.consequence,
        readers=args.reader, entities=args.entity or [],
        body=args.body or "", run_id=args.run_id,
    )
    try:
        result = store.capture(inp)
    except SubjectHeld as exc:
        print(str(exc), file=sys.stderr)
        print(exc.existing_id)
        return EXIT_REFUSED
    for w in result.warnings:
        print("warning: " + w, file=sys.stderr)
    where = "inbox proposal" if result.inbox else "record"
    print("captured %s %s" % (where, result.id))
    return 0


def cmd_get(args) -> int:
    store = _store(args)
    result = store.get(args.id)
    shown = args.id if valid_id(args.id) else "the requested id"
    if result.record is None:
        print("no content for %s: %s" % (shown, "; ".join(result.reasons)), file=sys.stderr)
        return EXIT_INELIGIBLE
    if result.id != args.id:
        print("%s is not current; showing its eligible successor %s" % (shown, result.id), file=sys.stderr)
    if args.json:
        print(json.dumps({"id": result.id, "labels": result.labels, "authority": result.authority,
                          "record": result.record, "body": result.body},
                         indent=2, ensure_ascii=False))
    else:
        if result.labels:
            sys.stdout.write("[labels: %s]\n" % ", ".join(result.labels))
        sys.stdout.write(render_record_file(result.record, result.body))
    return 0


def _print_report(report, name) -> int:
    for e in report.errors:
        print("error: " + e)
    for w in report.warnings:
        print("warning: " + w)
    for i in report.info:
        print(i)
    print("%s: %d errors, %d warnings" % (name, len(report.errors), len(report.warnings)))
    return 1 if report.errors else 0


def cmd_lint(args) -> int:
    return _print_report(_store(args).lint(), "lint")


def cmd_doctor(args) -> int:
    return _print_report(_store(args).doctor(), "doctor")


def _print_change(result) -> int:
    for n in result.get("notes", []):
        print(n)
    if result["status"] == "pending":
        print("pending, needs a person: %s" % "; ".join(result["reasons"]))
        print("request %s. A person confirms it with: tendmem config confirm %s --confirm-as-person"
              % (result["request_id"], result["request_id"]))
    else:
        print(result["status"])
    return 0


def cmd_config(args) -> int:
    store = _store(args)
    if args.config_cmd == "get":
        value = cfg.get_key(store.config, args.key) if args.key else cfg.effective(store.config)
        if isinstance(value, (dict, list)):
            sys.stdout.write(yaml.safe_dump(value, sort_keys=False))
        else:
            print(value)
        if not args.key:
            for req in store.config.get("pending", []):
                print("# pending %s: %s=%s" % (req["id"], req["key"], req["value"]))
        return 0
    if args.config_cmd == "set":
        return _print_change(store.config_change(args.key, args.value))
    if args.config_cmd == "profile":
        return _print_change(store.config_change("profile", args.name))
    if args.config_cmd == "confirm":
        if args.accept_hand_edit:
            store.accept_hand_edit(args.confirm_as_person)
            print("accepted the hand-edited config.yaml")
            return 0
        if not args.request_id:
            print("name a pending request id, or pass --accept-hand-edit", file=sys.stderr)
            return EXIT_REFUSED
        result = store.config_confirm(args.request_id, args.confirm_as_person)
        for n in result.get("notes", []):
            print(n)
        print("confirmed %s" % args.request_id)
        return 0
    raise AssertionError(args.config_cmd)


def cmd_export(args) -> int:
    store = _store(args)
    data = store.export()
    if args.out:
        try:
            with open(args.out, "xb") as fh:
                fh.write(data)
        except FileExistsError:
            raise StoreError("%s already exists; export never overwrites a file" % args.out) from None
        print("exported %s to %s" % (store.root, args.out), file=sys.stderr)
    else:
        sys.stdout.flush()
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    return 0


def cmd_restore(args) -> int:
    store = _store(args)
    # Restore is tier 3 (DESIGN section 5): a person, shown the scopes
    # involved, types the confirmation.
    result = store.restore(args.bundle, confirm_as_person=args.confirm_as_person)
    print("restored %d records in one commit %s" % (len(result.restored), result.commit[:12]))
    print("checked against the bundle's evidence (basis: export): %d" % len(result.checked))
    if result.not_checked:
        print("not checked, no digest restore can recompute: %s" % ", ".join(result.not_checked))
    if result.sensitive_unchecked:
        print("sensitive stubs, basis: unchecked: %s" % ", ".join(result.sensitive_unchecked))
    if result.below_profile:
        print("below the %s profile: %s" % (store.config["profile"], ", ".join(result.below_profile)))
    if result.inert_confirmations:
        print("confirmations held in the restore receipt, not in the records, until a person "
              "confirms each one here (tendmem restore-confirm ID): %s"
              % ", ".join(result.inert_confirmations))
    for rid, reasons in sorted(result.withheld().items()):
        print("withheld at read now: %s: %s" % (rid, "; ".join(reasons)))
    return 0


def cmd_restore_confirm(args) -> int:
    store = _store(args)
    store.confirm_restored(args.id, args.confirm_as_person)
    print("confirmed the restored confirmation on %s" % args.id)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tendmem", description="Agent memory that stays true.")
    p.add_argument("--version", action="version", version="tendmem " + __version__)
    p.add_argument("--store", help="store directory (default: $TENDMEM_STORE or the current directory)")
    p.add_argument("--runtime", help="runtime name for created_by and receipts (default: $TENDMEM_RUNTIME or cli)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create a store")
    s.add_argument("path", nargs="?", default=".")
    s.add_argument("--profile", choices=cfg.PROFILES, default="standard")
    s.add_argument("--import-mode", choices=cfg.IMPORT_MODES, default="propose")
    s.add_argument("--scope", choices=cfg.SCOPE_LEVELS, default="private")
    s.add_argument("--scope-name", help="default: owner for private, the directory name for project")
    s.add_argument("--principal", default="owner", help="the store owner's principal name")
    s.add_argument("--writers", choices=cfg.WRITERS, default="one",
                   help="several: captures go to inbox/ for a separate apply")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("capture", help="capture one record")
    s.add_argument("--claim", required=True)
    s.add_argument("--subject", required=True)
    s.add_argument("--source", action=_SourceAction, dest="sources", metavar="REF",
                   help="a source from the agent's own work (repeatable)")
    s.add_argument("--external-source", action=_SourceAction, dest="sources", metavar="REF",
                   help="a source that came through an external channel; stamped untrusted")
    s.add_argument("--quote", action=_SourceAction, dest="sources", metavar="TEXT",
                   help="verbatim quote for the preceding source")
    s.add_argument("--id", help="record id (default: generated from the subject)")
    s.add_argument("--mode", choices=("value",), default="value",
                   help="value records only in this version")
    s.add_argument("--status", choices=("active",), default="active")
    s.add_argument("--type", choices=("episodic", "semantic", "procedural"))
    s.add_argument("--stance", choices=("asserted", "reported"))
    s.add_argument("--event-stage", choices=("considered", "planned", "done", "cancelled"))
    s.add_argument("--valid-from", metavar="YYYY-MM-DD")
    s.add_argument("--invalidated-if", action="append", metavar="KIND:DETAIL",
                   help="e.g. \"event:The target is renamed\" or \"date_reached:2027-01-31 Why it expires\" (repeatable)")
    s.add_argument("--volatility", choices=cfg.VOLATILITY)
    s.add_argument("--consequence", choices=cfg.CONSEQUENCE)
    s.add_argument("--reader", action="append", help="access.readers entry (repeatable)")
    s.add_argument("--entity", action="append")
    s.add_argument("--body", help="markdown body for people")
    s.add_argument("--run-id")
    s.set_defaults(func=cmd_capture)

    s = sub.add_parser("get", help="read one eligible record by id")
    s.add_argument("id")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_get)

    s = sub.add_parser("lint", help="check every record against the schema and file rules")
    s.set_defaults(func=cmd_lint)
    s = sub.add_parser("doctor", help="check the store's layout, git and configuration")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("export", help="write the store as one bundle")
    s.add_argument("--out", metavar="FILE", help="write to FILE, which must not exist (default: stdout)")
    s.set_defaults(func=cmd_export)
    s = sub.add_parser("restore", help="restore a bundle into an empty store (a person confirms)")
    s.add_argument("bundle", metavar="BUNDLE")
    s.add_argument("--confirm-as-person", action="store_true")
    s.set_defaults(func=cmd_restore)
    s = sub.add_parser("restore-confirm", help="a person confirms a restored record's confirmation here")
    s.add_argument("id")
    s.add_argument("--confirm-as-person", action="store_true")
    s.set_defaults(func=cmd_restore_confirm)

    s = sub.add_parser("config", help="read or change configuration")
    csub = s.add_subparsers(dest="config_cmd", required=True)
    c = csub.add_parser("get")
    c.add_argument("key", nargs="?")
    c = csub.add_parser("set")
    c.add_argument("key")
    c.add_argument("value")
    c = csub.add_parser("profile")
    c.add_argument("name", choices=cfg.PROFILES)
    c = csub.add_parser("confirm", help="a person confirms a pending change")
    c.add_argument("request_id", nargs="?")
    c.add_argument("--confirm-as-person", action="store_true")
    c.add_argument("--accept-hand-edit", action="store_true")
    s.set_defaults(func=cmd_config)
    return p


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except PersonRequired as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return EXIT_PERSON
    except (StoreError, cfg.ConfigError, ValueError) as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
