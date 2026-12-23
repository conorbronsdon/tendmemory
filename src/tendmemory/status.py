"""Read-only maintenance counts. Never project claims, subjects, or source paths."""
from __future__ import annotations

import json

from . import access, checks, inbox, review_queue
from .credentials import credential_findings
from .eligibility import deadline
from .recordfile import parsed_file_errors, split_record_file
from .store import ACTIVE_DIRS, StoreError, refuses_unfinished_restore, unsafe_id, valid_id


# Below this, an agent can find a record without a reminder that it exists.
MANY_RECORDS = 50


def _records(store, result, days):
    cache = checks.completed_cache(store)
    root = store.source_root(remote_sources=False) if cache else None
    today = store.today()
    seen = set()
    details = result.get("deadline_details")
    parents = store._lookup(store._new_read_memo()) if details is not None else None
    access_memo = {}
    counts, dates, evidence = result["records"], result["deadlines"], result["evidence"]
    for directory in ACTIVE_DIRS:
        folder = store.root / directory
        if store._crosses_a_link(folder / ".gitkeep") or not folder.is_dir():
            raise StoreError("cannot read the active directories. Run tendmem doctor")
        for path in sorted(folder.iterdir()):
            if not path.match("*.md"):
                continue
            try:
                rid = path.stem
                record, body = split_record_file(store._read_record_text(path))
                if (not isinstance(record, dict) or not valid_id(rid) or unsafe_id(rid) or rid in seen or record.get("id") != rid
                        or record.get("status") != "active" or parsed_file_errors(record, body)
                        or store._declared_core_errors(record)):
                    raise ValueError
                seen.add(rid)
                if record.get("sensitive"):
                    counts["sensitive_skipped"] += 1
                    continue
                boundary = deadline(record, today)
                if not checks.checkable_sources(record):
                    state = "no_selector"
                else:
                    last = cache.last(rid, checks.source_key(record, root)) if cache else None
                    state = "no_result" if not last else "changed" if last["outcome"] == checks.CHANGED else "verified"
                evidence[state] += 1
                counts["active"] += 1
                counts["hot"] += (record.get("retrieval") or {}).get("hot") is True
                if boundary is None:
                    dates["missing"] += 1
                elif boundary["days_left"] <= 0:
                    dates["reached"] += 1
                elif boundary["days_left"] <= days:
                    dates["soon"] += 1
                if details is not None and (boundary is None or boundary["days_left"] <= days):
                    # This management view includes expired IDs. Never project
                    # a claim, query a source or unlock a sensitive sidecar.
                    if (store.config_warning or credential_findings(record, body)
                            or record.get("access", {}).get("readers") == []
                            or access.read_problem(store, record, lookup=parents, memo=access_memo)):
                        details["withheld"] += 1
                    else:
                        details["items"].append({
                            "id": rid, "boundary": boundary,
                            "hot": record.get("retrieval", {}).get("hot") is True,
                            "procedural": record.get("type") == "procedural",
                        })
            except (ValueError, OSError, KeyError, TypeError, RecursionError, OverflowError):
                result["unreadable"]["records"] += 1


@refuses_unfinished_restore
def overview(store, days=7, *, include_deadlines=False):
    """An inventory by status, including records past their review date."""
    if type(include_deadlines) is not bool:
        raise ValueError("include_deadlines must be a boolean")
    if type(days) is not int or not 0 <= days <= 365:
        raise ValueError("days must be a whole number from 0 to 365")
    result = {
        "as_of": store.today().isoformat(), "days": days,
        "records": {"active": 0, "hot": 0, "sensitive_skipped": 0},
        "deadlines": {"reached": 0, "soon": 0, "missing": 0},
        "evidence": {"verified": 0, "changed": 0, "no_result": 0, "no_selector": 0},
        "pending": {"drafts": len(inbox.pending(store)), "reviews": 0,
                    "config": len(store.config.get("pending", []))},
        "unreadable": {"records": 0, "runs": 0},
        "attention": [],
    }
    if include_deadlines:
        result["deadline_details"] = {"items": [], "withheld": 0}
    try:
        _records(store, result, days)
        if include_deadlines:
            result["deadline_details"]["items"].sort(key=lambda row: (
                (row["boundary"] or {}).get("days_left", -10_000_000), not row["hot"], row["id"]))
        # Use the same pinned decisions and counted receipts as review --queue.
        # Only undecided work belongs in pending.reviews.
        queue = review_queue.overview(store)
        result["unreadable"]["runs"] = queue["skipped_runs"]
        counts = queue["counts"]
        result["pending"]["reviews"] = review_queue.undecided(counts)
    except OSError:
        raise StoreError("cannot complete the maintenance scan. Run tendmem doctor") from None

    def add(count, reason, command):
        if count:
            result["attention"].append({"count": count, "reason": reason, "command": "tendmem " + command})

    add(int(bool(store.config_warning)), "configuration warning", "doctor")
    add(sum(result["unreadable"].values()), "unreadable records or runs", "lint")
    add(result["pending"]["config"], "configuration requests", "config get")
    add(result["pending"]["drafts"], "inbox drafts", "inbox list")
    if result["pending"]["reviews"]:
        first = next(row["run"] for row in queue["runs"] if review_queue.undecided(row["counts"]))
        add(result["pending"]["reviews"], "items awaiting review", "review " + first)
    add(counts["awaiting_apply"], "accepted without an apply", "review --queue")
    add(counts["stale"] + counts["refused"], "stale or refused at apply", "review --queue")
    add(counts["unknown_outcome"], "unknown apply outcomes", "doctor")
    add(queue["unverified_receipts"] + queue["unverified_applies"], "unverified review evidence", "doctor")
    add(result["evidence"]["changed"], "changed at last check", "check")
    add(result["deadlines"]["missing"], "missing deadlines", "lint")
    add(result["deadlines"]["reached"], "deadlines reached", "curate rot --plan")
    add(result["deadlines"]["soon"], "upcoming deadlines", "curate rot --plan")
    return result


def render(data):
    records, evidence, dates = data["records"], data["evidence"], data["deadlines"]
    lines = [
        "Memory status  " + data["as_of"],
        f'{records["active"]} ordinary active records, {records["hot"]} marked for startup, {records["sensitive_skipped"]} sensitive stubs skipped',
        f'Deadlines   {dates["reached"]} reached, {dates["soon"]} in the next {data["days"]} days',
        f'Last checks {evidence["verified"]} matched, {evidence["changed"]} changed, '
        f'{evidence["no_result"]} without a result, {evidence["no_selector"]} without a checkable source',
        "No sources read. Last checks may be out of date.",
    ]
    if records["active"] >= MANY_RECORDS and not records["hot"]:
        # A choice, not a task: it never counts as attention.
        lines.append("Nothing loads at session start. List records worth adding with tendmem hot --suggest")
    lines.append("")
    details = data.get("deadline_details")
    if details is not None:
        lines.append("Review schedule · record IDs only")
        for row in details["items"]:
            boundary = row["boundary"]
            when = "missing deadline"
            if boundary:
                label = {"review": "review before", "valid_to": "valid through", "date_reached": "expires"}
                when = label[boundary["kind"]] + " " + boundary["date"]
                left = boundary["days_left"]
                when += " (reached)" if left <= 0 else " (%dd left)" % left
            tags = (" · hot" if row["hot"] else "") + (" · procedural" if row["procedural"] else "")
            lines.append(f'  {row["id"]}{tags} · {when}')
        if details["withheld"]:
            lines.append(f'  {details["withheld"]} entries withheld')
        elif not details["items"]:
            lines.append("  No deadlines in this window for the ordinary records scanned.")
        lines.append("Hot marks a setting. A reached deadline excludes that record from default recall.")
        lines.append("")
    if data["attention"]:
        lines.append("Next steps from the store directory")
        lines.extend(f'  {row["count"]:>3}  {row["reason"]:<28}  {row["command"]}' for row in data["attention"])
    elif evidence["no_result"]:
        lines.append("Some sources have no completed comparison. Run tendmem check --json for details.")
    elif not records["active"] + records["sensitive_skipped"]:
        lines.append("Add your first memory with tendmem capture --help")
    elif evidence["no_selector"] and not evidence["verified"]:
        lines.append("No checkable sources found. Use tendmem suggest --help to select evidence.")
    else:
        lines.append("No pending tasks in this scan. Run tendmem check for fresh source comparisons.")
    return "\n".join(lines)


def _command(args):
    from .cli import _store

    result = overview(_store(args), args.days, include_deadlines=args.deadlines)
    print(json.dumps(result, indent=2) if args.json else render(result))
    return int(args.fail_on_attention and bool(result["attention"]))


def add_parser(sub):
    parser = sub.add_parser("status", help="show deadlines, pending reviews and last checks without reading sources")
    parser.add_argument("--days", type=int, default=7, help="look ahead 0 to 365 days (default 7)")
    parser.add_argument("--deadlines", action="store_true",
                        help="include private record IDs and first deadlines, including expired records")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--fail-on-attention", action="store_true", help="exit 1 if the report lists next steps")
    parser.set_defaults(func=_command)
