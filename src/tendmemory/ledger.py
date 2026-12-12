"""Report selection costs from counted pass receipts only."""
from datetime import datetime, timezone

from .store import StoreError, refuses_unfinished_restore


def _number(value):
    return type(value) is int and 0 <= value < 2**63


@refuses_unfinished_restore
def usage(store):
    if not store.config["modules"].get("cost-ledger"):
        raise StoreError("budget --usage requires the cost-ledger module")
    receipts, problems = store.counted_receipts()
    weeks = {}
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
        key = "%04d-W%02d" % (year, week)
        row = weeks.setdefault(key, {"week": key, "passes": 0, "estimated_input_tokens": 0,
                                      "by_mode": dict.fromkeys(modes, 0), **dict.fromkeys(fields, 0)})
        row["passes"] += 1
        for field in fields:
            row[field] += counts[field]
        for mode, tokens in modes.items():
            row["by_mode"][mode] += tokens
            row["estimated_input_tokens"] += tokens
    return {"weeks": [weeks[w] for w in sorted(weeks, reverse=True)],
            "unmeasured_passes": missing, "uncounted_receipts": len(problems)}
