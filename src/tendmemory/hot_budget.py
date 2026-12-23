"""Measure offline startup delivery, suggest lines and propose one change to them."""
from __future__ import annotations

import json
from collections import Counter

from . import hotset, read_receipts
from .store import Store, StoreError, refuses_unfinished_restore


class _Inspection(Store):
    def _queue_below_profile(self, rid):
        pass  # A preview never writes to the derived queues.

    def source_root(self, remote_sources=True):
        return super().source_root(remote_sources=False)


def _size(store, rules, facts):
    text = hotset.render(store, rules, facts)
    return {"lines": len(rules) + len(facts), "bytes": len(text.encode("utf-8")),
            "fits": hotset._over_budget(rules, facts, text) is None}


@refuses_unfinished_restore
def inspect(store, demote=None, promote=None):
    """Use the exact renderer, including headers and empty-section markers."""
    view = _Inspection(store.root, clock=store.clock, runtime=store.runtime)
    if view.config_warning:
        raise StoreError("check the store configuration with tendmem doctor first")
    served = []
    rules, facts = hotset.lines(view, served=served)
    if len({rid for rid, _ in served}) != len(served):
        raise StoreError("duplicate record IDs. Run tendmem lint")
    rule_lines = set(rules)
    rows = [{"id": rid, "bytes": len(line.encode("utf-8")) + 1, "section": "rule" if line in rule_lines else "fact"}
            for rid, line in served]
    report = {"limits": {"lines": hotset.MAX_LINES, "bytes": hotset.MAX_BYTES},
              "current": _size(view, rules, facts), "items": sorted(rows, key=lambda r: (-r["bytes"], r["id"]))}
    if demote is not None:
        match = dict(served).get(demote)
        if match is None:
            raise StoreError("choose the exact ID of a line shown by tendmem hot")
        report["demote"] = demote
        report["after"] = _size(view, [x for x in rules if x != match], [x for x in facts if x != match])
    if promote is not None:
        problem = hotset.promotion_problem(view, promote)
        if problem:
            raise StoreError(problem)
        found = view.eligible(promote, view._record_path(promote)[1])
        report["promote"] = promote
        report["after"] = _size(view, *hotset.lines(view, extra=(promote, found.record, found.authority, found.labels)))
    return report


MAX_SUGGESTIONS = 10


def _read_counts(store):
    """How many local sessions were served each record."""
    counts = Counter()
    try:
        for path in read_receipts.local_logs(store):
            try:
                counts.update({row["id"] for row in read_receipts.rows(path) if row})
            except (OSError, ValueError):
                continue
    except (OSError, StoreError, ValueError):
        pass  # Optional local history, as in read_receipts.sessions_for.
    return counts


@refuses_unfinished_restore
def suggest(store):
    """Records a person might want at startup, with the reason for each.
    Nothing is marked. Counts and hints say a record is used, never that it
    is true."""
    view = _Inspection(store.root, clock=store.clock, runtime=store.runtime)
    if view.config_warning:
        raise StoreError("check the store configuration with tendmem doctor first")
    counts, rows = _read_counts(view), []
    for rid, found in view.judge_record_files(include_sensitive=False):
        record = found.record
        if (not found.eligible or record.get("sensitive") or found.authority in ("untrusted", None)
                or hotset._is_hot(record) or view._validate_for_profile(record)):
            continue
        importance = (record.get("retrieval") or {}).get("importance") or 0
        sessions, rule, reasons = counts[rid], record.get("type") == "procedural", []
        if sessions > 1:
            reasons.append("served in %d local sessions" % sessions)
        if importance >= 4:
            reasons.append("importance %d of 5" % importance)
        if rule:
            reasons.append("a standing rule")
        if reasons:
            line = hotset.record_line(rid, record, found.authority, found.labels)
            rows.append(((-sessions if sessions > 1 else 0, -importance, not rule, rid),
                         {"id": rid, "reasons": reasons, "bytes": len(line.encode("utf-8")) + 1}))
    rows.sort(key=lambda row: row[0])
    return {"current": inspect(store)["current"], "limits": {"lines": hotset.MAX_LINES, "bytes": hotset.MAX_BYTES},
            "candidates": len(rows), "suggestions": [row for _, row in rows[:MAX_SUGGESTIONS]]}


def _render_suggestions(report):
    now, limits, shown = report["current"], report["limits"], report["suggestions"]
    out = ["Session startup · %d/%d lines · %d/%d bytes · no records changed" % (
        now["lines"], limits["lines"], now["bytes"], limits["bytes"])]
    if not shown:
        return "\n".join(out + ["No record stands out yet: none was served in two local sessions, has an importance",
                                "of 4 or 5, or is a standing rule. Add one you know with tendmem hot --promote ID."])
    out.append("Worth considering, %d of %d:" % (len(shown), report["candidates"]))
    out += ["  %5d bytes  %s  %s" % (row["bytes"], row["id"], ", ".join(row["reasons"])) for row in shown]
    return "\n".join(out + ["Read one with tendmem get ID. Preview its line with tendmem hot --promote ID.",
                            "Keep the list short: every session loads all of it."])


def _request(store, rid, change="demote_hot"):
    from . import curate
    from .proposals import record_digest

    def build():
        expected = record_digest(store, rid)
        inspect(store, **{change.removesuffix("_hot"): rid})
        return {"target": rid, "action": "amend", "base_sha256": expected, "evidence": [], change: True}

    return curate.write_request_run(store, "propose", build)


def estimate_restore(store, planned):
    """Estimate the footprint if every ordinary marked candidate were eligible.

    No live verification. Labels or a different effective class may also
    change the byte count when the kernel actually rebuilds the hot set.
    """
    rules, facts = [], []
    for item in planned:
        record = item.record
        if (record.get("status") != "active" or not hotset._is_hot(record)
                or record.get("sensitive") or record.get("authority") == "untrusted"):
            continue
        line = hotset.record_line(item.id, record, record.get("authority") or "agent_report")
        (rules if record.get("type") == "procedural" else facts).append(line)
    return _size(store, rules, facts)


def restore_warning(estimate):
    if estimate["fits"]:
        return ""
    return ("Startup estimate exceeds the hot set budget (%d lines, %d bytes). "
            "Restore keeps every record. If the eligible set is too large, sessions load no prefix. "
            "Run tendmem hot in the destination." % (estimate["lines"], estimate["bytes"]))


def _command(args):
    from .cli import _store

    store = _store(args)
    if args.suggest:
        if args.propose:
            raise StoreError("--suggest only lists records. Choose one with --promote ID")
        report = suggest(store)
        print(json.dumps(report, indent=2) if args.json else _render_suggestions(report))
        return 0
    if args.propose and not args.demote and not args.promote:
        raise StoreError("--propose requires --demote ID or --promote ID")
    if args.propose:
        result = _request(store, args.promote or args.demote, "promote_hot" if args.promote else "demote_hot")
        data = {"run": result.run, "item": result.items[0]["id"]}
        if args.json:
            print(json.dumps(data))
        else:
            print("Proposal %s · startup is unchanged." % data["item"])
            print("Review from the store directory with tendmem review %s --format diff" % data["run"])
        return 0
    report = inspect(store, args.demote, args.promote)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("Session startup · offline estimate · no records changed")
        for label, key in (("Now", "current"), ("After adding " + args.promote if args.promote else "After removing " + (args.demote or ""), "after")):
            if key in report:
                value, limits = report[key], report["limits"]
                print("%s · %d/%d lines · %d/%d bytes · %s" % (
                    label, value["lines"], limits["lines"], value["bytes"], limits["bytes"],
                    "fits" if value["fits"] else "over budget"))
        for row in report["items"]:
            print("  %5d bytes  %s  %s" % (row["bytes"], row["section"], row["id"]))
        if args.demote or args.promote:
            print("Add --propose to request this change. A person must review it before apply.")
        elif report["items"]:
            print("Preview removing one startup line with tendmem hot --demote ID.")
        else:
            print("Nothing loads at startup. List records worth considering with tendmem hot --suggest.")
    return 0 if report.get("after", report["current"])["fits"] else 1


def add_parser(sub):
    parser = sub.add_parser("hot", help="measure session startup size, suggest lines and change one")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--suggest", action="store_true", help="list records worth loading at startup, with reasons")
    choice.add_argument("--promote", metavar="ID", help="preview giving this record a startup line")
    choice.add_argument("--demote", metavar="ID", help="preview removing this line from startup only")
    parser.add_argument("--propose", action="store_true", help="stage the previewed change for review")
    parser.add_argument("--json", action="store_true", help="return metadata as JSON")
    parser.set_defaults(func=_command)
