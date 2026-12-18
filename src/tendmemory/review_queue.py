"""A private, read-only review worklist. Counts and checked run IDs only."""
from __future__ import annotations

import hashlib
import os
from collections import Counter, defaultdict
from typing import NamedTuple

from . import proposals, review
from .store import StoreError, _git, _is_blob, refuses_unfinished_restore

_LABELS = {
    "proposals": "awaiting decision",
    "open_flags": "open flags",
    "needs_recheck": "flags needing recheck",
    "recheck_escalated": "flags escalated to a person",
    "awaiting_apply": "accepted, no apply recorded",
    "stale": "stale at apply",
    "refused": "refused at apply",
    "unknown_outcome": "accepted, outcome unknown",
}
_ERROR = "cannot verify the review queue. Run tendmem doctor"


def safe_run(run):
    return (isinstance(run, str) and run.isascii() and proposals.RUN_RE.fullmatch(run)
            and run.split("-")[1] in proposals.RUN_CURATORS)


def undecided(counts):
    """Count open decisions in either a complete total or a sparse run row."""
    return sum(counts.get(k, 0) for k in ("proposals", "open_flags", "needs_recheck", "recheck_escalated"))


def pending(store, run, data, attempts):
    """Undecided actions only."""
    counts = Counter()
    done = data.decisions if isinstance(data, proposals.CheckedRun) else proposals.decided(store, run, data)
    for item in data["items"]:
        if item["id"] in done:
            continue
        if item["action"] != "flag" or "report_for" in item:
            counts["proposals"] += 1
            continue
        state, _ = proposals.flag_state(store, run, item, attempts=attempts)
        if state != "closed":
            counts["open_flags" if state == "open" else state] += 1
    return counts


def _decisions_at_head(store):
    # Decisions do not have receipts until apply. Pin them to the committed
    # files so a missing decision cannot make a closed item appear open.
    commits = defaultdict(dict)
    tree = _git(store.root, "ls-tree", "-r", "-z", "HEAD", "--", "proposals").stdout
    for row in tree.split("\0"):
        meta, _, path = row.partition("\t")
        parts = path.split("/")
        if len(parts) == 4 and parts[2] == "decisions" and safe_run(parts[1]):
            commits[parts[1]]["decisions/" + parts[3]] = meta.split()[-1]
    return commits


def _pins(store, run, tracked):
    folder = store.root / "proposals" / run
    if not store._is_plain_file(folder / "proposals.json"):
        raise ValueError
    pins = {}
    directory = folder / "decisions"
    if os.path.lexists(directory):
        if store._crosses_a_link(directory / ".gitkeep") or not directory.is_dir():
            raise ValueError
        if {"decisions/" + p.name for p in directory.iterdir() if p.suffix == ".json"} != set(tracked):
            raise ValueError
    for seq in range(1, len(tracked) + 1):
        name = f"decisions/{seq}.json"
        path = folder / name
        if name not in tracked or not store._is_plain_file(path):
            raise ValueError
        raw = path.read_bytes()
        if not _is_blob(raw, tracked[name]):
            raise ValueError
        pins[name] = hashlib.sha256(raw).hexdigest()
    return pins


class ReviewAudit(NamedTuple):
    origins: dict
    applies: dict
    bad: int
    reviews: dict
    tracked: dict
    counted: list


def audit_history(store):
    counted, problems = store.counted_receipts()
    present = {path.relative_to(store.root).as_posix() for path, _ in counted}
    present.update("receipts/" + name for name in problems)
    # counted_receipts audits present files. A deleted receipt matters too.
    bad = len(problems) + len(store._receipt_audit().keys() - present)
    origins, applies, reviews = defaultdict(list), defaultdict(list), defaultdict(list)
    for _, data in counted:
        if not isinstance(data, dict) or data.get("kind") not in ("pass", "proposal", "apply", "review"):
            continue
        if not safe_run(data.get("run")):
            bad += 1
            continue
        bucket = {"apply": applies, "review": reviews}.get(data["kind"], origins)
        bucket[data["run"]].append(data)
    return ReviewAudit(origins, applies, bad, reviews, _decisions_at_head(store), counted)


def _bind_reviews(data, pins, receipts):
    data.reviewed = set()
    for receipt in receipts:
        seq = receipt.get("review_seq")
        if (set(receipt) != {"kind", "seq", "at", "run", "review_seq", "review_sha256"}
                or type(seq) is not int or not 0 < seq < 2**63 or seq in data.reviewed
                or pins.get(f"decisions/{seq}.json") != receipt["review_sha256"]
                or not receipt["review_sha256"]):
            raise ValueError
        data.reviewed.add(seq)
    return data


def verified(store, run, audit=None):
    """Return only complete, receipt-bound history matching the committed decisions."""
    try:
        audit = audit or audit_history(store)
        if audit.bad or len(audit.origins[run]) != 1:
            return None
        pins = _pins(store, run, audit.tracked[run])
        data = proposals.checked_run(store, audit.origins[run][0], audit.applies[run], decision_pins=pins)[0]
        return _bind_reviews(data, pins, audit.reviews[run])
    except (StoreError, ValueError, OSError, KeyError, TypeError, RecursionError, OverflowError):
        return None


def _commands(run, counts):
    inspect = "tendmem review " + run
    commands = []
    if undecided(counts) or counts["awaiting_apply"]:
        commands.append(inspect)
    if counts["stale"] or counts["refused"]:
        commands.append(inspect + " --outcomes")
    return commands


@refuses_unfinished_restore
def overview(store):
    for name in ("proposals", "receipts"):
        folder = store.root / name
        if store._crosses_a_link(folder / ".gitkeep") or not folder.is_dir():
            raise StoreError(_ERROR)
    try:
        origins, applies, bad, reviews, tracked, _ = audit_history(store)
        runs, skipped = set(), 0
        for path in (store.root / "proposals").iterdir():
            if safe_run(path.name):
                runs.add(path.name)
            elif proposals.RUN_RE.fullmatch(path.name) and path.name.split("-")[1] == "migrate":
                continue  # migration batches have their own review path
            elif path.is_symlink() or path.is_dir():
                skipped += 1
    except (OSError, ValueError, StoreError):
        raise StoreError(_ERROR) from None

    attempts, valid = proposals.Rechecks(), []
    uncertain = 0
    for run in sorted(runs | origins.keys() | applies.keys() | tracked.keys() | reviews.keys()):
        try:
            if len(origins[run]) != 1:
                raise ValueError
            pins = _pins(store, run, tracked[run])
            unknown = False
            try:
                data, rows = proposals.checked_run(store, origins[run][0], applies[run], decision_pins=pins)
            except proposals.ProposalError:
                if not applies[run]:
                    raise
                # An unverifiable apply must never send its accepted actions
                # back to the person as pending decisions or safe to replay.
                data, rows = proposals.checked_run(store, origins[run][0], [], decision_pins=pins)
                unknown = True
            _bind_reviews(data, pins, reviews[run])
            counts = Counter(data.failures.values())
            remaining = len(data.awaiting)
            counts["unknown_outcome" if unknown or bad else "awaiting_apply"] = remaining
            uncertain += int(unknown)
            data.uncertain = bool(unknown or bad)
            if data.uncertain:
                data.decisions.update(dict.fromkeys(data.failures, "accepted"))
            valid.append((run, data, counts))
        except (ValueError, OSError, KeyError, TypeError, RecursionError, OverflowError):
            skipped += 1

    attempts.uncertain = bool(bad)
    attempts.include({run: data for run, data, _ in valid if not data.uncertain}, origins)
    work, totals = [], Counter(dict.fromkeys(_LABELS, 0))
    for run, data, counts in valid:
        try:
            counts.update(pending(store, run, data, attempts))
        except (ValueError, OSError, KeyError, TypeError, RecursionError, OverflowError):
            skipped += 1
            continue
        if any(counts.values()):
            totals.update(counts)
            work.append({"run": run, "counts": {k: counts[k] for k in _LABELS if counts[k]},
                         "commands": _commands(run, counts)})
    return {"counts": dict(totals), "runs": work, "partial": bool(skipped or bad or uncertain),
            "skipped_runs": skipped, "unverified_receipts": bad, "unverified_applies": uncertain}


def render(data):
    lines = []
    if data["partial"]:
        lines.append("Partial review queue. {skipped_runs} skipped runs, {unverified_receipts} unverified receipts, "
                     "{unverified_applies} runs with uncertain applies. Run tendmem doctor.".format(**data))
    if not data["runs"]:
        lines.append("No verified review tasks found." if data["partial"] else "The review queue is clear.")
    for row in data["runs"]:
        summary = ", ".join(f"{n} {_LABELS[k]}" for k, n in row["counts"].items())
        lines.append(row["run"] + "  " + summary)
        lines.extend("  " + cmd for cmd in row["commands"])
    if data["counts"]["stale"] or data["counts"]["refused"]:
        lines.append("Check outcomes and current evidence before making a new decision.")
    return "\n".join(lines)
