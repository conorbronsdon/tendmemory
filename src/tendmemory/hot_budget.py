"""Measure offline startup delivery and propose removing one startup line."""
from __future__ import annotations

import json

from . import hotset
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
def inspect(store, demote=None):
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
    return report


def _request(store, rid):
    from . import curate
    from .proposals import record_digest

    def build():
        expected = record_digest(store, rid)
        inspect(store, rid)
        return {"target": rid, "action": "amend", "base_sha256": expected, "evidence": [], "demote_hot": True}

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
    if args.propose:
        if not args.demote:
            raise StoreError("--propose requires --demote ID")
        result = _request(store, args.demote)
        data = {"run": result.run, "item": result.items[0]["id"]}
        if args.json:
            print(json.dumps(data))
        else:
            print("Proposal %s · startup is unchanged." % data["item"])
            print("Review from the store directory with tendmem review %s --format diff" % data["run"])
        return 0
    report = inspect(store, args.demote)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("Session startup · offline estimate · no records changed")
        for label, key in (("Now", "current"), ("After removing " + (args.demote or ""), "after")):
            if key in report:
                value, limits = report[key], report["limits"]
                print("%s · %d/%d lines · %d/%d bytes · %s" % (
                    label, value["lines"], limits["lines"], value["bytes"], limits["bytes"],
                    "fits" if value["fits"] else "over budget"))
        for row in report["items"]:
            print("  %5d bytes  %s  %s" % (row["bytes"], row["section"], row["id"]))
        if args.demote:
            print("Add --propose to request this change. A person must review it before apply.")
        elif report["items"]:
            print("Preview removing one startup line with tendmem hot --demote ID.")
    return 0 if report.get("after", report["current"])["fits"] else 1


def add_parser(sub):
    parser = sub.add_parser("hot", help="measure session startup size and preview removing a line")
    parser.add_argument("--demote", metavar="ID", help="preview removing this line from startup only")
    parser.add_argument("--propose", action="store_true", help="stage the demotion for review")
    parser.add_argument("--json", action="store_true", help="return metadata as JSON")
    parser.set_defaults(func=_command)
