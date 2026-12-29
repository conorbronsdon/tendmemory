"""Decide several proposals with one confirmation (DESIGN decision 55).

`tendmem review --batch` lists waiting proposals in full, takes the numbers
to accept and reject, one statement and one short typed phrase, and then
records and applies each run through the same `review.decide` and
`review.apply` as a single review. Nothing here writes to the store itself.

The phrase can be short because it is not what binds the answer: this
process keeps the digest of every proposal it printed, and a proposal that is
no longer the one shown is refused.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from . import config as cfg
from . import person, proposals, review, review_queue
from .credentials import credential_findings

LIMIT = 20  # the default cap on proposals per pass; more than this is not read
STATEMENT_CHARS = 500
PARTIAL = "Some runs could not be checked and are left out. Run tendmem doctor."


def _err(msg):
    from .store import StoreError

    return StoreError(msg)


@dataclass
class Row:
    run: str
    item: dict
    digest: str
    record: dict | None  # the record as it reads now, when it can be shown
    warning: str | None
    details: list = field(default_factory=list)  # what a single review shows beyond the lines above
    state: str | None = None  # the record file's digest, when its text cannot be shown

    @property
    def id(self):
        return self.item["id"]

    @property
    def why_not(self):
        """Why this one cannot be accepted in a batch, or None. One statement
        covers withdrawing records. It cannot confirm several new claims."""
        if self.item["action"] != "retract":
            return "only a retraction can be accepted here"
        if self.item.get("review_tier") == 3:
            return "it is marked for a review of its own"
        if self.record is None:
            return "its record cannot be shown here"
        return None


@dataclass
class Waiting:
    rows: list = field(default_factory=list)
    more: int = 0        # proposals past the limit
    others: list = field(default_factory=list)  # runs with work a batch does not cover
    accepted: list = field(default_factory=list)  # (run, review digest, item ids) accepted, not applied
    partial: bool = False


def waiting(store, passed=()) -> Waiting:
    """What a batch can cover, read from runs whose whole history checks out.
    passed holds the (run, item) pairs already shown and left alone."""
    queue = review_queue.overview(store)
    out = Waiting(partial=queue["partial"])
    audit = review_queue.audit_history(store)
    for entry in queue["runs"]:
        run, counts = entry["run"], entry["counts"]
        data = review_queue.verified(store, run, audit)
        if data is None:
            out.partial = True
            continue
        applied = {receipt["review_seq"] for receipt in audit.applies[run]}
        other = any(counts.get(k) for k in ("open_flags", "needs_recheck", "recheck_escalated"))
        for item in data["items"]:
            if item["id"] in data.decisions:
                continue
            if "report_for" in item:
                other = True
            elif item["action"] != "flag" and (run, item["id"]) not in passed:
                if len(out.rows) == LIMIT:
                    out.more += 1
                    continue
                out.rows.append(read_row(store, run, item, proposals.digest(item)))
        for seq, path, decision in data["decisions"]:
            ids = [e["id"] for e in decision["accepted"]]
            if seq in applied or not ids or not set(ids) <= data.awaiting:
                continue
            if all(e["item"]["action"] == "retract" and "resolution" not in e for e in decision["accepted"]):
                out.accepted.append((run, review.file_digest(path), ids))
            else:
                other = True
        if other:
            out.others.append(run)
    return out


# ------------------------------------------------------------ what is shown


UNREADABLE = "unreadable"


def _file_state(store, rid) -> str | None:
    """A digest of a record's file, None when there is no file, or UNREADABLE."""
    path = proposals.record_file(store, rid)[1]
    try:
        return None if path is None else hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None
    except OSError:
        return UNREADABLE


def read_row(store, run, item, digest) -> Row:
    """What is shown of a proposal, as the store reads now."""
    ancestors = review.startup_ancestors(store, [item])
    # Read first: a change between the two reads is then seen as one later.
    state = _file_state(store, item["target"])
    record = review.preview_record(store, item["target"], item.get("base_sha256"))
    return Row(run, item, digest, record, review.delivery_warning(store, item, ancestors=ancestors),
               _details(store, item, run, ancestors), state if record is None else None)


def _changed(store, row) -> bool:
    """Whether the memory a row is about differs from when it was read, or may:
    a file that cannot be read can have changed unseen."""
    if row.record is None and (row.state == UNREADABLE or row.state != _file_state(store, row.item["target"])):
        return True
    return row.record != review.preview_record(store, row.item["target"], row.item.get("base_sha256"))


def _details(store, item, run, ancestors) -> list:
    """The rest of what `tendmem review RUN` prints for an item: evidence,
    gate notes, and the fields the change would set. The warning, and a
    retraction's kind and reason, have lines of their own in describe."""
    lines = review._render_item(store, item, None, False, run, ancestors)[2:]
    skip = ("  Startup impact:", "  retraction:", "  reason given:")
    return [text[2:] for text in lines if not text.startswith(skip)]


def _one_line(text) -> str:
    return " ".join(str(text or "").split())


def describe(row: Row) -> list:
    item, record = row.item, row.record
    title = {"retract": "Withdraw this memory", "add": "Add a memory", "down_weight": "Rank this memory lower",
             "confirm": "Confirm this memory is still right"}.get(item["action"], "Change this memory (%s)"
                                                                  % item["action"])
    lines = [title]
    if record is not None:
        lines += ["Memory: " + _one_line(record.get("claim")), "About: " + _one_line(record.get("subject"))]
    elif item["action"] != "add":
        lines.append("Memory: %s (its text cannot be shown here)" % item["target"])
    if item["action"] == "retract":
        lines.append("Kind: " + {"never_true": "it was never true", "withdrawn": "withdrawn on request"}[item["kind"]])
    why = _one_line(item.get("reason"))
    if why:
        lines.append("Reason given: " + why)
    lines += row.details
    if row.warning:
        lines.append(row.warning)
    if row.why_not:
        lines.append("You can reject this here, not accept it: %s. To accept it, use tendmem review %s"
                     % (row.why_not, row.run))
    lines.append("From: %s, item %s, memory %s" % (row.run, row.id, item["target"]))
    return lines


def _show(lines) -> None:
    from .textsafe import line

    person.show("\n".join(line(text) for text in lines))


def _count(n, word) -> str:
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def parse_numbers(text: str, size: int) -> list:
    """`1 3-5, 7` as a sorted list. Raises ValueError with what is wrong."""
    out = []
    for part in re.split(r"[\s,]+", text.strip()):
        if not part:
            continue
        found = re.fullmatch(r"([0-9]{1,3})(?:-([0-9]{1,3}))?", part)
        first, last = (int(found[1]), int(found[2] or found[1])) if found else (0, 0)
        if not 1 <= first <= last <= size:
            raise ValueError("%s is not a number from the list (1 to %d)" % (part[:20], size))
        out += range(first, last + 1)
    if len(set(out)) != len(out):
        raise ValueError("a number is there twice")
    return sorted(out)


def _choose(prompt, rows, taken=(), accepting=False) -> list:
    while True:
        try:
            numbers = parse_numbers(person.ask(prompt), len(rows))
            both = sorted(set(numbers) & set(taken))
            if both:
                raise ValueError("%d is already one you accept" % both[0])
            blocked = [n for n in numbers if accepting and rows[n - 1].why_not]
            if blocked:
                raise ValueError("%d cannot be accepted here: %s" % (blocked[0], rows[blocked[0] - 1].why_not))
            return numbers
        except ValueError as exc:
            _show(["%s. Try again." % exc])


def _statement(count) -> str:
    while True:
        text = person.ask("Why do you accept %s? One sentence in your own words, saved with each: "
                          % ("it" if count == 1 else "these %d" % count)).strip()
        if not text:
            _show(["A reason is needed to accept anything."])
        elif len(text) > STATEMENT_CHARS:
            _show(["Keep it to %d characters." % STATEMENT_CHARS])
        elif credential_findings([text], ""):
            _show(["That looks like it holds a password or key, so it was not saved. Say it without that."])
        else:
            return text


def ask(found: Waiting):
    """Show the list and take the person's answers: (accept, reject,
    statement), or None when they chose nothing."""
    rows = found.rows
    _show(["%s waiting. Nothing is recorded until you confirm at the end." % _count(len(rows), "change")])
    for n, row in enumerate(rows, 1):
        first, *rest = describe(row)
        _show(["", "%d. %s" % (n, first)] + ["   " + text for text in rest])
    if found.more:
        _show(["", "%d more after these. Choose none here to see the next ones." % found.more])
    _show([""])
    accept = []
    if any(row.why_not is None for row in rows):
        accept = _choose("Accept which? Numbers such as 1 3-5, or Enter for none: ", rows, accepting=True)
    reject = _choose("Reject which? Numbers, or Enter for none: ", rows, taken=accept)
    if not accept and not reject:
        return None
    statement = _statement(len(accept)) if accept else None
    left = [n for n in range(1, len(rows) + 1) if n not in accept and n not in reject]

    def listing(name, numbers):
        return "%s: %s" % (name, ", ".join(map(str, numbers)) or "none")

    phrase = " ".join(["accept %d" % len(accept)] * bool(accept) + ["reject %d" % len(reject)] * bool(reject))
    detail = ["", listing("Accept and apply", accept), listing("Reject", reject), listing("Leave for later", left)]
    if statement:
        detail.append("Your reason: " + _one_line(statement))
    person.require_person(True, phrase, _count(len(accept) + len(reject), "decision"), "\n".join(detail),
                          consequence="will be recorded as yours")
    return [rows[n - 1] for n in accept], [rows[n - 1] for n in reject], statement


# ------------------------------------------------------------ what is done


def check(store, rows) -> None:
    """Refuse the whole batch, before anything is written, unless every
    proposal is still undecided and still the one that was shown."""
    with store._lock():
        store._require_receipted_config()
        audit = review_queue.audit_history(store)
        for run in dict.fromkeys(row.run for row in rows):
            data = proposals.load_run(store, run)
            items = {i["id"]: i for i in data["items"]}
            done = proposals.decided(store, run, data, audit=audit)
            for row in (r for r in rows if r.run == run):
                if row.id in done or row.id not in items or proposals.digest(items[row.id]) != row.digest:
                    raise _err("%s in %s changed or was decided after it was shown. Nothing was recorded. List "
                               "them again" % (row.id, run))


@dataclass
class Outcome:
    withdrawn: set = field(default_factory=set)  # memories this answer withdrew
    applied: list = field(default_factory=list)   # (run, item)
    rejected: list = field(default_factory=list)
    failed: list = field(default_factory=list)    # (run, item, why)
    unsure: list = field(default_factory=list)    # the decision may or may not be recorded: (run, item, why)
    unapplied: list = field(default_factory=list)  # accepted and recorded, not applied: (run, item, why)
    unclear: list = field(default_factory=list)    # accepted, and it may or may not be applied: (run, item, why)
    not_reached: list = field(default_factory=list)
    partial: bool = False  # some runs could not be checked, so there may be more

    @property
    def through(self) -> int:
        return len(self.applied) + len(self.rejected)

    @property
    def problems(self) -> int:
        return len(self.failed) + len(self.unsure) + len(self.unapplied) + len(self.unclear) + len(self.not_reached)


def _why(exc) -> str:
    return str(exc) or type(exc).__name__


def _applied_already(store, run, sha, ids):
    """(applied, failed) for a review that a counted receipt says was applied,
    or None. Another process can apply it while the person answers. A
    receipt that does not count can be that one, so then this raises."""
    counted, problems = store.counted_receipts()
    for _, data in counted:
        if (isinstance(data, dict) and data.get("kind") == "apply" and data.get("run") == run
                and data.get("review_sha256") == sha):
            applied = [iid for iid in ids if iid in data["applied"]]
            return applied, [iid for iid in ids if iid not in applied]
    if problems:
        raise ValueError("a receipt that does not count can be the one for this review")
    return None


def _apply(store, run, sha, ids, out: Outcome) -> None:
    """Apply a decision that is already recorded. A store or file error
    leaves the other runs to go ahead; anything else also stops the batch."""
    from .store import StoreError

    try:
        result = review.apply(store, run, sha)
    except BaseException as exc:
        try:
            known = _applied_already(store, run, sha, ids)
        except (StoreError, OSError, ValueError, KeyError, TypeError):
            # The apply can have been committed before its error.
            out.unclear += [(run, iid, _why(exc)) for iid in ids]
        else:
            if known is None:
                out.unapplied += [(run, iid, _why(exc)) for iid in ids]
            else:
                out.applied += [(run, iid) for iid in known[0]]
                out.failed += [(run, iid, "the recorded apply left this one out. See tendmem "
                                          "review %s --outcomes" % run) for iid in known[1]]
        if not isinstance(exc, (StoreError, proposals.ProposalError, OSError)):
            raise
        return
    out.applied += [(run, iid) for iid in result.applied]
    out.failed += [(run, r["id"], "; ".join(r["reasons"])) for r in result.stale + result.refused]


def record(store, accept, reject, statement, accepted=(), out=None, via="batch") -> Outcome:
    """Record and apply a confirmed batch, one run after another. Each run is
    its own decision and its own commit, so a failure in one leaves the
    others as they are. out is filled as it goes: when this raises, it says
    how far the batch got."""
    from .store import StoreError

    out = Outcome() if out is None else out
    rows = list(accept) + list(reject)
    out.not_reached += [(run, iid) for run, _, ids in accepted for iid in ids]
    if rows:
        check(store, rows)  # nothing of this answer is recorded before it passes
    out.not_reached += [(row.run, row.id) for row in rows]

    def reached(run, ids):
        out.not_reached[:] = [e for e in out.not_reached if e[0] != run or e[1] not in ids]

    for run, sha, ids in accepted:
        reached(run, ids)
        _apply(store, run, sha, ids, out)
    for run in dict.fromkeys(row.run for row in rows):
        yes = [row for row in accept if row.run == run]
        no = [row for row in reject if row.run == run]
        ids = [row.id for row in yes + no]

        def confirmed(phrase, what, detail, rows=tuple(yes), every=tuple(yes + no)):
            # The person has answered. This runs under the store lock. A
            # memory that no longer reads as they saw it, or a warning they
            # were not shown for that very item, stops the run.
            if via == "chat" and not cfg.chat_approval(store.config):
                raise person.PersonRequired("deciding in the chat was turned off")
            for row in every:
                target = row.item["target"]
                if target not in out.withdrawn and _changed(store, row):
                    raise person.PersonRequired("the memory %s changed after it was shown" % target)
            shown = {text for row in rows if row.warning for text in row.warning.split("\n")}
            new = [text for text in (detail or "").split("\n") if text and text not in shown]
            for row in every:
                if row.item["target"] in out.withdrawn:
                    continue
                # One that is gone is fine: they were told more, not less.
                now = review.delivery_warning(store, row.item)
                if now and now != row.warning:
                    new.append(now)
            if new:
                raise person.PersonRequired("there is a warning you were not shown: %s" % new[0])

        reached(run, ids)
        try:
            decision = review.decide(store, run, accept=[r.id for r in yes], reject=[r.id for r in no],
                                     statements={r.id: statement for r in yes}, person=confirmed, via=via,
                                     shown={r.id: r.digest for r in yes + no})
        except (StoreError, proposals.ProposalError, person.PersonRequired) as exc:
            out.failed += [(run, iid, _why(exc)) for iid in ids]
            continue
        except BaseException as exc:
            out.unsure += [(run, iid, _why(exc)) for iid in ids]
            if isinstance(exc, OSError):
                continue
            raise
        out.rejected += [(run, row.id) for row in no]
        if yes:
            _apply(store, run, decision["review_sha256"], [r.id for r in yes], out)
            out.withdrawn |= {r.item["target"] for r in yes if (run, r.id) in out.applied}
    return out


def report(out: Outcome, again="tendmem review --batch") -> list:
    lines = []
    if out.applied:
        lines.append("Applied %s." % _count(len(out.applied), "accepted change"))
    if out.rejected:
        lines.append("Rejected %s." % _count(len(out.rejected), "change"))
    for run, iid, why in out.failed:
        lines.append("Not done: %s in %s. %s" % (iid, run, why))
    for run, iid, why in out.unsure:
        lines.append("May or may not be recorded: %s in %s. %s" % (iid, run, why))
    for run, iid, why in out.unapplied:
        lines.append("Accepted, not applied yet: %s in %s. %s" % (iid, run, why))
    for run, iid, why in out.unclear:
        lines.append("Accepted, but it may or may not be applied: %s in %s. %s Check with tendmem review %s --outcomes."
                     % (iid, run, why, run))
    for run, iid in out.not_reached:
        lines.append("Not reached: %s in %s." % (iid, run))
    if out.unsure or out.unapplied or out.unclear or out.not_reached:
        lines.append("Run %s again to finish. It will not ask again about what is already done." % again)
    return lines


def run(store) -> Outcome:
    """The whole command. Raises PersonRequired without an interactive terminal."""
    from .store import StoreError

    if not person.is_interactive():
        raise person.PersonRequired("review --batch needs a person at an interactive terminal")
    found = waiting(store)
    if found.partial:
        _show([PARTIAL])
    # Only what is announced here is applied: a decision made elsewhere while
    # the person reads the list waits for the next batch.
    accepted = found.accepted
    if accepted:
        _show(["%s you already accepted will be applied." % _count(sum(len(ids) for _, _, ids in accepted),
                                                                    "change")])
    out, answer = Outcome(partial=found.partial), None
    if found.rows:
        try:
            answer, passed = ask(found), set()
            while answer is None and found.more:
                passed |= {(row.run, row.id) for row in found.rows}
                found = waiting(store, passed)
                if found.partial and not out.partial:
                    out.partial = True
                    _show([PARTIAL])
                if not found.rows:
                    break
                _show(["", "The next ones:"])
                answer = ask(found)
        except (EOFError, KeyboardInterrupt):
            raise person.PersonRequired("stopped before you confirmed; nothing was recorded") from None
        if answer is None:
            _show(["Nothing chosen, so no decision was recorded."])
    elif not accepted:
        _show(["Nothing is waiting that a batch can cover."])
    accept, reject, statement = answer or ([], [], None)
    try:
        record(store, accept, reject, statement, accepted, out)
    except (StoreError, proposals.ProposalError):
        if answer is not None and not out.through and not (out.failed or out.unsure or out.unapplied):
            _show(["None of the decisions you just made was recorded."])
        raise
    finally:
        if out.through or out.problems:
            _show(report(out))
    if found.others:
        _show(["", "These need a review of their own:"] + ["  tendmem review " + name for name in found.others])
    return out
