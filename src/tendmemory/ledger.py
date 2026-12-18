"""Aggregate estimated costs without writing new measurements or exposing IDs."""
import hashlib
from datetime import datetime, timezone

from . import hotset, proposals, read_receipts
from .curate import CURATORS
from .store import StoreError, refuses_unfinished_restore, valid_id

MAX_LOCAL_BYTES = 8 * 1024 * 1024
MAX_LOGS = 1024


def _number(value):
    return type(value) is int and 0 <= value < 2**63


@refuses_unfinished_restore
def usage(store):
    if not store.config["modules"].get("cost-ledger"):
        raise StoreError("budget --usage requires the cost-ledger module")
    receipts, problems = store.counted_receipts()
    weeks = {}
    measured = []
    missing = 0
    for _, receipt in receipts:
        if not isinstance(receipt, dict) or receipt.get("kind") != "pass":
            continue
        modes = receipt.get("estimated_input_tokens")
        counts = receipt.get("counts")
        try:
            at = datetime.fromisoformat(receipt["at"].replace("Z", "+00:00"))
            if at.tzinfo is None:
                raise ValueError
            year, week, _ = at.astimezone(timezone.utc).isocalendar()
        except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
            missing += 1
            continue
        fields = ("selected", "reads", "kept", "rejected")
        if (not isinstance(modes, dict) or set(modes) != {"value", "pointer", "other"}
                or not all(map(_number, modes.values())) or not isinstance(counts, dict)
                or not all(_number(counts.get(k)) for k in fields)):
            missing += 1
            continue
        measured.append(receipt)
        key = "%04d-W%02d" % (year, week)
        row = weeks.setdefault(key, {"week": key, "passes": 0, "estimated_input_tokens": 0,
                                      "by_mode": dict.fromkeys(modes, 0), **dict.fromkeys(fields, 0)})
        row["passes"] += 1
        for field in fields:
            row[field] += counts[field]
        for mode, tokens in modes.items():
            row["by_mode"][mode] += tokens
            row["estimated_input_tokens"] += tokens
    total = sum(row["estimated_input_tokens"] for row in weeks.values())
    return {"weeks": [weeks[w] for w in sorted(weeks, reverse=True)],
            "sessions": _session_usage(store),
            "corrections": _correction_usage(store, receipts, measured, total, problems),
            "unmeasured_passes": missing, "uncounted_receipts": len(problems)}


def _line_tokens(store):
    """Only intact hot lines in an ignored, local index. No regeneration."""
    path = hotset.index_path(store)
    if not store._is_plain_file(path) or path.stat().st_nlink != 1 or not read_receipts._local_only(store, path):
        raise ValueError
    with path.open("rb") as stream:
        data = stream.read(hotset.MAX_BYTES + 1)
    if len(data) > hotset.MAX_BYTES or not data.startswith(b"# tendmem hot set\n"):
        raise ValueError
    lines = {}
    for line in data.decode("utf-8").split("\n"):
        if not line.startswith("- "):
            continue
        rid = line[2:].partition(" ")[0]
        if not valid_id(rid) or not hotset.line_digest_ok(line) or len(lines) >= hotset.MAX_LINES:
            raise ValueError
        key = (rid, hashlib.sha256(line.encode("utf-8")).hexdigest())
        lines[key] = (len(line) + 3) // 4
    return lines


def _session_usage(store):
    """Read receipts lack timestamps and modes. Match only exact rendered
    hot lines, counting repeats. Nothing identifying leaves this function."""
    result = {"status": "disabled", "matched_sessions": None, "matched_lines": None,
              "estimated_input_tokens": None, "estimated_tokens_per_matched_session": None,
              "unmatched_rows": None, "partial": False}
    if not store.config["modules"].get("read-receipts"):
        return result
    result["status"] = "unavailable"
    remaining = MAX_LOCAL_BYTES
    sessions = lines = tokens = unmatched = 0
    try:
        costs = _line_tokens(store)
        for i, path in enumerate(read_receipts.local_logs(store)):
            if i >= MAX_LOGS:
                result["partial"] = True
                break
            before = lines
            try:
                size = path.stat().st_size
                if size > remaining:
                    result["partial"] = True
                    continue
                remaining -= size
                for row in read_receipts.rows(path, limit=size):
                    if row is None:
                        result["partial"] = True
                    elif "digest" in row:  # Sensitive entries have no digest.
                        cost = costs.get((row["id"], row["digest"]))
                        if cost is None:
                            unmatched += 1
                        else:
                            lines += 1
                            tokens += cost
            except OSError:
                result["partial"] = True
            sessions += lines > before
    except (OSError, ValueError, StoreError):
        return result
    result.update(status="matched" if sessions else "no_matches", matched_sessions=sessions,
                  matched_lines=lines, unmatched_rows=unmatched)
    if sessions:
        result.update(estimated_input_tokens=tokens, estimated_tokens_per_matched_session=round(tokens / sessions, 2))
    return result


def _correction_usage(store, receipts, measured, total, problems):
    """Average selection cost across all measured runs, even unsuccessful ones."""
    result = {"status": "incomplete", "applied_corrections": None, "estimated_tokens_per_correction": None}
    if problems:
        return result
    if not measured:
        return dict(result, status="no_measured_passes")
    runs = {}
    applies = {}
    try:
        for receipt in measured:
            run = receipt["run"]
            if (not proposals.RUN_RE.fullmatch(run) or run in runs or receipt["curator"] not in CURATORS
                    or receipt["curator"] != run.split("-")[1]):
                return result
            runs[run] = receipt
        origins = set()
        for _, receipt in receipts:
            if not isinstance(receipt, dict) or receipt.get("kind") not in ("pass", "proposal", "apply"):
                continue
            run = receipt["run"]
            if not proposals.RUN_RE.fullmatch(run):
                return result
            if receipt["kind"] != "apply":
                if run in origins:
                    return result
                origins.add(run)
            elif run.split("-")[1] in CURATORS:
                applies.setdefault(run, []).append(receipt)
        if not set(applies) <= origins:
            return result
        # All measured passes contribute tokens. Only their applies can
        # contribute corrections, even if a legacy pass was also reviewed.
        count = sum(1 for run, group in applies.items() if run in runs
                    for row in proposals.checked_outcomes(store, runs[run], group)
                    if row["outcome"] == "applied" and row["action"] in ("supersede", "repoint", "retract"))
    except (OSError, KeyError, TypeError, ValueError, RecursionError, StoreError):
        return result
    return dict(result, status="measured", applied_corrections=count,
                estimated_tokens_per_correction=round(total / count, 2) if count else None)


def render_usage(report):
    lines = ["Weekly maintenance · UTC · estimated selection tokens, excludes model output"]
    if not report["weeks"]:
        lines.append("No measured passes yet.")
    for row in report["weeks"]:
        lines.append("{week}  {passes} passes  ~{estimated_input_tokens} tokens "
                     "(value {by_mode[value]}, pointer {by_mode[pointer]}, other {by_mode[other]})"
                     "  {selected} selected  {reads} reads  {kept} kept  {rejected} rejected".format(**row))
    lines.append("{unmeasured_passes} unmeasured passes, {uncounted_receipts} uncounted receipts".format(**report))
    lines.extend(["", "Applied corrections · measured curator passes"])
    corrections = report["corrections"]
    count = corrections["applied_corrections"]
    if count:
        lines.append("%d applied  ~%g selection tokens per correction" %
                     (count, corrections["estimated_tokens_per_correction"]))
    elif count == 0:
        lines.append("None applied yet. Cost per correction unknown.")
    elif corrections["status"] == "incomplete":
        lines.append("Incomplete receipt or review evidence. Cost per correction unknown.")
    else:
        lines.append("No measured passes. Cost per correction unknown.")
    lines.extend(["", "Hot-set lines · local receipt matches only"])
    sessions = report["sessions"]
    if sessions["status"] == "matched":
        lines.append("{matched_sessions} matched sessions  {matched_lines} lines  ~{estimated_input_tokens} tokens"
                     "  ~{estimated_tokens_per_matched_session} per matched session".format(**sessions))
    else:
        lines.append({"disabled": "Read receipts are off.", "unavailable": "Local hot-set history unavailable.",
                      "no_matches": "No matching hot-set receipts."}[sessions["status"]])
    if sessions["unmatched_rows"]:
        lines.append("%d other or unmatched read receipts omitted." % sessions["unmatched_rows"])
    if sessions["partial"]:
        lines.append("Partial scan. Some local history was skipped.")
    lines.append("Full session costs and provider charges are unknown.")
    return "\n".join(lines)
