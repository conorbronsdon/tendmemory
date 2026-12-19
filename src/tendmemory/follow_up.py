"""Trace applied reviews and explicitly request another look at a failed item.

This is a projection of counted receipts. The history preserves each decision.
A fresh flag carries the current record digest, never a previous acceptance.
"""
from __future__ import annotations

from . import curate, person, proposals
from .store import StoreError, refuses_unfinished_restore

_INCOMPLETE = "cannot verify this run's receipts and decisions. Inspect tendmem doctor and the store history"


def _checked(store, run):
    if not isinstance(run, str) or not proposals.RUN_RE.fullmatch(run):
        raise StoreError("use a proposal run ID")
    receipts, problems = store.counted_receipts()
    if problems:
        raise StoreError(_INCOMPLETE)
    related = [r for _, r in receipts if isinstance(r, dict) and r.get("run") == run]
    origins = [r for r in related if r.get("kind") in ("proposal", "pass")]
    applies = [r for r in related if r.get("kind") == "apply"]
    if len(origins) != 1:
        raise StoreError(_INCOMPLETE)
    try:
        items = proposals.checked_outcomes(store, origins[0], applies)
    except (OSError, proposals.ProposalError):
        raise StoreError(_INCOMPLETE) from None
    return items, proposals.digest(related)


@refuses_unfinished_restore
def outcomes(store, run):
    items, _ = _checked(store, run)
    return {"run": run, "items": items}


def render(data):
    if not data["items"]:
        return "No applied review items found in counted receipts. Check the review before taking action."
    lines = ["Recorded apply outcomes for " + data["run"]]
    for row in data["items"]:
        lines.append("  review {review_seq}  {id}  {action}  {target}  {outcome}".format(**row))
    failed = [row for row in data["items"] if row["outcome"] != "applied"]
    if failed:
        lines.append("A retry needs a new decision. Check the latest evidence before proposing a correction.")
    if any(row["action"] != "add" for row in failed):
        lines.append("To request a fresh flag, run tendmem review %s --follow-up ITEM --confirm-as-person"
                     % data["run"])
    if any(row["action"] == "add" for row in failed):
        # A follow-up flag needs an existing target, which an add never has.
        lines.append("For an add that was not applied, run the pattern curator again; --follow-up does not apply")
    return "\n".join(lines)


def _plan(store, run, iid):
    rows, audit = _checked(store, run)
    from .review_queue import verified

    data = verified(store, run)
    if data is None or iid not in data.failures:
        raise StoreError("follow-up requires a current stale or refused item from --outcomes")
    row = next(r for r in reversed(rows) if r["id"] == iid)
    if row["action"] == "add":
        # The id was never written by this add; a record there now is not its target.
        raise StoreError("a stale or refused add cannot take a follow-up flag, which needs an existing "
                         "target; run the curator again")
    rid = row["target"]
    if proposals.open_flags(store).get(rid):
        raise StoreError("this target already has an open flag. Inspect its existing review first")
    sha = proposals.record_digest(store, rid)
    if not sha:
        raise StoreError("the original target is no longer available")
    return row, sha, audit, store._config_digest()


def request(store, run, iid, confirm_as_person=False):
    """A person can request review, without replaying the previous proposal."""
    def fresh_flag():
        before = _plan(store, run, iid)
        row, sha, _, _ = before
        rid = row["target"]
        reason = ("The %s for %s in %s was %s at apply. Recheck the current claim and its sources."
                  % (row["action"], iid, run, row["outcome"]))
        person.require_person(confirm_as_person, "flag " + rid, "Following up on " + iid,
                              detail=reason + "\nCurrent record: " + rid + " (sha256 " + sha + ")",
                              consequence="creates a new flag and leaves the old decision unchanged")
        if _plan(store, run, iid) != before:
            raise StoreError("the reviewed facts changed during confirmation. Inspect --outcomes again")
        return {"action": "flag", "target": rid, "base_sha256": sha, "reasoning": reason,
                "cites": [{"id": rid, "sha256": sha}]}

    return curate.write_request_run(store, "propose", fresh_flag)
