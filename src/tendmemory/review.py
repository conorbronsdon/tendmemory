"""Review and a separate apply (DESIGN section 5, Review and Apply; section 4,
review dates; section 6, supersede and retract).

Review: a person decides the items of a run. Every decision needs the person
check that confirming a config change uses (`require_person`): in every
preset a person reviews every change to what the store believes, and with
`model-reviewers` not built, nothing else can. The review writes a decision
record holding, per accepted item, the item exactly as shown and its digest.
Where the item needs a person's statement (a retract with no other evidence,
a confirm, a flag's resolution) the person must give a statement in their
own words; none is ever generated. The review step adds it to the item as a
source, with who and when, stamped with the class the kernel recomputes for
it, and keeps the statement in the decision record keyed by item id.

Apply: a separate command, bound to the digest of one decision record. It
refuses an item whose payload differs from what was reviewed, takes the
store lock, and runs the gate again in full: every evidence span re-read,
authority recomputed, every target re-hashed. A span that changed since
review returns the item as stale with the new read. Only then does it write,
commit with ids and counts, and emit a receipt, even when nothing applied.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from . import authority as auth
from . import gate as gt
from .credentials import credential_findings
from .proposals import (
    RESOLUTIONS, append_rejection, decided, decision_files, digest, file_digest, flag_record_ids,
    flag_ref, flag_state, hot_change, json_text, load_run, matches_saved_change, original_change,
    recheck_attempts, record_digest, record_file, run_dir, write_json,
)
from .recordfile import RecordFileError, read_text, render_record_file, replace_file, split_record_file, write_text_lf
from .store import refuses_unfinished_restore
from .textsafe import line as _line, visible

RESOLUTION_HELP = ("original (unchanged target), or retract:never_true, retract:withdrawn, confirm or "
                   "supersede, each optionally @ID of the flag's target or a record it cites")
_HEX = re.compile(r"^[0-9a-f]{64}$")
# Fields the kernel adds to an item that are not part of a proposal's own
# shape; stripped before an item goes back through the gate.
_KERNEL_ONLY = ("gate", "origin", "held_for_person", "review_tier", "moves")


def _err(msg):
    from .store import StoreError

    return StoreError(msg)


def _ts(store) -> str:
    from .store import _ts as ts

    return ts(store.clock())


# ------------------------------------------------------------ review


def flag_records(flag: dict) -> list:
    """The records a flag is about: its target, then the records it cites.
    Only for a flag the loader accepted (`load_run`)."""
    return flag_record_ids(flag)


def parse_resolution(how) -> tuple:
    """(action, retract kind or None, target id or None) for a resolution."""
    if not isinstance(how, str):
        raise _err("a resolution is one of " + RESOLUTION_HELP)
    head, at, target = how.partition("@")
    if head not in RESOLUTIONS or (at and (not target or head == "original")):
        raise _err("a resolution is one of " + RESOLUTION_HELP)
    action, _, kind = head.partition(":")
    return action, kind or None, target or None


def _resolution(store, flag: dict, how: str, text, successor=None) -> dict:
    """The proposal a person's resolution of a flag becomes. A person is not
    limited to what the curator proposed: they may retract, supersede or
    confirm the flag's target or any record it cites, and the result passes
    the full gate at apply as a change resting on their statement. It never
    inherits a flag's citations of records: those are memory content and
    are never evidence for a change (invariant 6)."""
    action, kind, target = parse_resolution(how)
    if action == "original":
        if "original" not in flag:
            raise _err("no saved original here; a resolution is one of " + RESOLUTION_HELP)
        if successor is not None or any("unverified" in e for e in flag["evidence"]):
            raise _err("original requires unchanged wording and verified evidence; submit a fresh proposal")
        return original_change(flag)
    target = target or flag["target"]
    if target not in flag_records(flag):
        raise _err("a resolution names the flag's target or a record it cites, not %s" % target)
    base = record_digest(store, target)
    if base is None:
        raise _err("no record %s" % target)
    item = {"id": flag["id"], "action": action, "target": target, "base_sha256": base, "evidence": []}
    if action == "retract":
        item.update(kind=kind, reason=(text or "A person resolved flag %s." % flag["id"])[:300])
    elif action == "supersede":
        if not isinstance(successor, str) or not successor.strip() or len(successor) > 1000:
            raise _err("a supersede resolution needs the successor's claim (--successor %s=CLAIM)" % flag["id"])
        item["successor"] = {"claim": successor, "mode": "value"}
    if successor is not None and item.get("action") != "supersede":
        raise _err("a successor claim goes with a supersede resolution")
    item["resolved_from"] = flag["id"]
    item["held_for_person"] = True
    return item


def _require_verified(store, run, data):
    from .review_queue import verified

    checked = verified(store, run)
    if checked != data:
        raise _err("cannot verify the proposal and decision history. Run tendmem doctor")


def _verify_report(store, report):
    from .review_queue import verified

    prior, _, iid = report["report_for"].partition("#")
    before = verified(store, prior)
    flag = next((i for i in before["items"] if i["id"] == iid), None) if before else None
    if (not flag or iid in before.decisions or digest(flag) != report["report_digest"]
            or flag_record_ids(flag) != flag_record_ids(report)
            or flag_state(store, prior, flag)[0] not in ("needs_recheck", "recheck_escalated")
            or any(record_digest(store, c["id"]) != c["sha256"] for c in report["cites"])):
        raise _err("the conflict or its records changed. Reject this report and inspect the current flags")


def decide(store, run, accept=(), reject=(), acknowledge=(), resolve=None, statements=None,
           confirm_as_person=False, successors=None, confirm_successors=(), person=None,
           via=None, shown=None) -> dict:
    """Record a person's decisions on items of a run. Returns {"seq",
    "review_sha256", "path"}: the digest `apply --confirm` takes.

    person, when given, replaces the terminal check: a callable
    (phrase, what, detail) that returns only once the person has seen
    detail and typed phrase somewhere else, and raises PersonRequired
    otherwise. The browser approval page passes one (ui.py, DESIGN
    decision 53). A JSON binding still needs the terminal.

    shown, when given, maps each decided item to the digest of the proposal
    the person read. It is compared under the store lock with the proposal
    this call records, so a proposal that changed since is refused."""
    from .person import ask_outside_lock
    from .proposals import DECISION_CHANNELS

    if via is not None and (via not in DECISION_CHANNELS or person is None):
        raise _err("a decision channel goes with a person check other than the terminal")

    # Read once: the attempt runs again after the question, and an iterator
    # would be empty by then. Each attempt gets its own lists to change.
    accept, reject, acknowledge = list(accept or []), list(reject or []), list(acknowledge or [])
    confirm_successors = list(confirm_successors or [])

    def attempt(check):
        return _decide(store, run, list(accept), list(reject), list(acknowledge), resolve, statements, successors,
                       confirm_successors, check, via, shown, terminal=person is None)

    if person is not None:
        return attempt(lambda phrase, what, detail=None, bind=None: person(phrase, what, detail))
    return ask_outside_lock(confirm_as_person, attempt)


def _decide(store, run, accept, reject, acknowledge, resolve, statements, successors, confirm_successors,
            check, via, shown, terminal) -> dict:
    resolve, statements, successors = dict(resolve or {}), dict(statements or {}), dict(successors or {})
    with store._lock():
        store._require_receipted_config()
        epoch = store._read_begin()
        data = load_run(store, run)
        if "original" in resolve.values():
            _require_verified(store, run, data)
        items = {i["id"]: i for i in data["items"]}
        named = accept + reject + acknowledge + list(resolve)
        if not named:
            raise _err("name at least one item to accept, reject, acknowledge or resolve")
        if len(set(named)) != len(named):
            raise _err("an item can be decided only one way")
        done = decided(store, run, data)
        for iid in named:
            if iid not in items:
                raise _err("run %s has no item %s" % (run, iid))
            if iid in done:
                raise _err("%s was already decided (%s)" % (iid, done[iid]))
            if shown is not None and shown.get(iid) != digest(items[iid]):
                raise _err("the proposal %s changed after it was shown; nothing was recorded. Read it again before "
                           "you decide" % iid)
        reports = [iid for iid in accept if "report_for" in items[iid]]
        if any("report_for" in items[i] for i in acknowledge + list(resolve)):
            raise _err("accept or reject a conflict report")
        if reports:
            _require_verified(store, run, data)
            for iid in reports:
                _verify_report(store, items[iid])
                accept.remove(iid)
                acknowledge.append(iid)
        for iid in accept:
            if items[iid]["action"] == "flag":
                raise _err("%s is a flag, which writes nothing: resolve it (%s) or acknowledge it"
                           % (iid, ", ".join(RESOLUTIONS)))
        for iid in acknowledge + list(resolve):
            if items[iid]["action"] != "flag":
                raise _err("%s is not a flag; accept or reject it" % iid)
        for iid, how in resolve.items():
            parse_resolution(how)
        for iid in successors:
            if iid not in resolve:
                raise _err("a successor claim goes with a supersede resolution (%s)" % iid)
        confirm_successors = list(confirm_successors or [])
        for iid, how in resolve.items():
            state, why = flag_state(store, run, items[iid])
            if state == "needs_recheck":
                raise _err("flag %s needs a recheck: %s. The curator's next passes select its records; acknowledge "
                           "it, or resolve it once its recheck escalates to a person" % (iid, why))
            if state == "closed":
                raise _err("flag %s is stale: %s. It is closed; a new pass can raise it again" % (iid, why))
        for iid, text in statements.items():
            if iid not in accept and iid not in resolve:
                raise _err("a statement goes with an item you accept or resolve (%s)" % iid)
            if not isinstance(text, str) or not text.strip() or len(text) > 500:
                raise _err("a statement is text of 1 to 500 characters")
        if credential_findings([statements, successors], ""):
            raise _err("a statement holds credential-shaped content; nothing was recorded")
        resolved = {iid: _resolution(store, items[iid], how, statements.get(iid), successors.get(iid))
                    for iid, how in resolve.items()}
        for iid in confirm_successors:
            succ = (resolved.get(iid) or items.get(iid) or {}).get("successor")
            if iid not in accept + list(resolve) or not isinstance(succ, dict):
                raise _err("--confirm-successor names an item you accept or resolve that has a successor (%s)" % iid)
            if iid not in statements:
                # Kept with the statement: without one it would be lost silently.
                raise _err("--confirm-successor %s needs your statement in your own words (--statement %s=TEXT)" % (
                    iid, iid))
        for iid in accept + list(resolve):
            item = resolved.get(iid) or items[iid]
            if not item.get("held_for_person"):
                continue
            if iid not in statements:
                # A change resting on a person's word rests on their own
                # words. None is ever generated for them.
                raise _err("%s needs your statement in your own words (--statement %s=TEXT)" % (iid, iid))
            succ = item.get("successor")
            if (isinstance(succ, dict) and iid not in confirm_successors
                    and not auth._claim_in_quote(succ.get("claim", ""), statements[iid])):
                raise _err("the successor's claim for %s is not verbatim in your statement: quote it, or confirm "
                           "its wording (--confirm-successor %s)" % (iid, iid))

        accepted_items = [resolved.get(iid) or items[iid] for iid in accept + list(resolve)]
        ancestors = startup_ancestors(store, accepted_items)
        notices = [delivery_warning(store, item, ancestors=ancestors) for item in accepted_items]
        notices.extend("Close conflict " + items[i]["report_for"] for i in reports)
        wording = {i: _wording_notice(store, resolved.get(i) or items[i]) for i in confirm_successors
                   if (resolved.get(i) or items[i])["action"] == "supersede"}
        notices.extend(text for text, _ in wording.values())
        detail = "\n".join(filter(None, notices))
        if not terminal and any("bind_json" in items[iid] for iid in accept):
            raise _err("a JSON value type is confirmed at the terminal: run tendmem review there")
        check(run, "Recording review decisions on run %s" % run, detail or None,
              bind=digest([items[iid] for iid in named]))
        if reports or "original" in resolve.values():
            _require_verified(store, run, data)
        for iid in reports:
            _verify_report(store, items[iid])
        for iid in accept:
            if "bind_json" in items[iid]:
                from .bind_json import confirm

                confirm(store, items[iid], check)

        by, now = store.config["principal"], _ts(store)
        seq = len(decision_files(store, run)) + 1
        accepted, said = [], {}
        for iid in accept + list(resolve):
            item = resolved[iid] if iid in resolved else copy.deepcopy(items[iid])
            needs = bool(item.get("held_for_person"))
            if iid in statements:
                said[iid] = {"by": by, "at": now, "text": statements[iid]}
                if iid in confirm_successors:
                    said[iid]["confirms_successor"] = True
                    if wording.get(iid, ("", None))[1]:
                        # Set only here, after the person saw the claim beside
                        # its sources: `confirms_successor` alone, as older
                        # decisions hold it, never meant that (choice 107).
                        said[iid]["confirms_source"] = wording[iid][1]
            if needs:
                claim, confirmed = gt.supported_claim(item, _target_record(store, item))
                item["review_source"] = {
                    "ref": "review:%s/%d#%s" % (run, seq, iid), "observed_at": now, "quote": said[iid]["text"],
                    "authority": gt.stored_statement_class(store, claim, said[iid]["text"],
                                                           confirmed or iid in confirm_successors)}
            entry = {"id": iid, "digest": digest(item), "item": item}
            if iid in resolve:
                entry["resolution"] = resolve[iid]
            accepted.append(entry)
        record = {"run": run, "seq": seq, "by": by, "at": now, "accepted": accepted, "rejected": reject,
                  "acknowledged": acknowledge, "statements": said}
        path = run_dir(store, run) / "decisions" / ("%d.json" % seq)
        if path.exists():
            raise _err("decision record %s exists already" % path.name)
        store._read_end(epoch)
        write_json(path, record)
        paths = [path]
        written = json_text(record).encode("utf-8")
        sha = hashlib.sha256(written).hexdigest()
        receipts = []
        try:
            # The digest names what the person decided, not what a file holds
            # by the time it is read back.
            if path.read_bytes() != written:
                raise _err("the decision record changed while it was being written; nothing was recorded")
            from .config import accept_floor
            if reports or accept_floor(store.config):
                store._write_receipt({"kind": "review", "run": run, "review_seq": seq, "review_sha256": sha},
                                     created=receipts)
                paths.extend(receipts)
            for iid in reject:
                paths.append(append_rejection(store, run, items[iid]))
            store._commit(sorted(set(paths), key=str),
                          "tendmem review: run %s decision %d\n\naccepted: %d\nrejected: %d\nacknowledged: %d\n"
                          "review-sha256: %s%s" % (run, seq, len(accepted), len(reject), len(acknowledge), sha,
                                                   "\nvia: %s" % via if via else ""))
        except BaseException:
            store._unstage(paths)
            os.remove(path)
            for receipt in receipts:
                receipt.unlink(missing_ok=True)
            from .store import _git
            _git(store.root, "checkout", "--", "rejections.jsonl", check=False)
            raise
        return {"seq": seq, "review_sha256": sha, "path": path, **({"report": True} if reports else {})}


# ------------------------------------------------------------ planning writes


class Refused(Exception):
    pass


def _interval(store, record) -> int:
    review = record.get("review") if isinstance(record.get("review"), dict) else {}
    return store.config["review_days"][review.get("volatility", "slow")][review.get("consequence", "low")]


def _target_record(store, item: dict) -> dict:
    _, path = record_file(store, item.get("target"))
    if path is None:
        return {}
    record, _ = split_record_file(read_text(path))
    return record if isinstance(record, dict) else {}


def _last_verified(item: dict, statement, at: str):
    """A qualifying source: the reviewer's statement or evidence, stamped
    system_of_record or principal_statement by what the kernel recomputes
    for it. Never a fixed class: a stored statement reads as agent_report at
    most in this version (choice 19), so it never qualifies. None when
    nothing qualifies: last_verified is then not written."""
    if statement is not None and statement.get("authority") in auth.TOP_CLASSES:
        return {"at": at, "source_ref": statement["ref"], "authority": statement["authority"], "basis": "live"}
    for e in item.get("evidence") or []:
        if e.get("authority") in auth.TOP_CLASSES:
            return {"at": at, "source_ref": e["ref"], "authority": e["authority"], "basis": "live"}
    return None


def _as_source(e: dict) -> dict:
    """An evidence item as a record source. Only evidence the gate re-read at
    apply with the digest a person reviewed reaches here; anything without a
    digest is refused, never written. The class is restamped by the kernel
    when the record is written."""
    if "unverified" in e or not isinstance(e.get("sha256"), str) or not _HEX.match(e["sha256"]):
        raise Refused("evidence %s has no reviewed digest; it is never written as a source" % e.get("ref"))
    src = {k: e[k] for k in ("ref", "select", "quote", "sha256", "observed_at") if k in e}
    if e.get("authority") == "untrusted":
        src["authority"] = "untrusted"
    return src


def _gone(path) -> bool:
    """No file there. A folder that cannot be read is not an answer."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        pass
    return False


def _moved_source(store, record: dict, sources: list, src: dict):
    """The index of the one source whose file is gone and whose cited text
    src now holds elsewhere, or None. The stored digest has to match, so
    different text is always an added source. A pointer keeps the target it
    reads; `repoint` changes that."""
    root = store.source_root(remote_sources=False)
    pointer = record.get("pointer") if isinstance(record.get("pointer"), dict) else {}
    found = []
    for i, old in enumerate(sources):
        if old.get("sha256") != src.get("sha256") or old.get("ref") in (src["ref"], pointer.get("ref")):
            continue
        path, _ = root.path_for(old.get("ref"))
        if path is not None and _gone(path):
            found.append(i)
    return _only(sources, found, src)


def _only(sources: list, found: list, src: dict):
    """The one source src stands for, or None. Where several hold the same
    text, only the one at the same place in its file can be told apart."""
    if len(found) > 1:
        found = [i for i in found if sources[i].get("select") == src.get("select")]
    return found[0] if len(found) == 1 else None


def _follow_move(record: dict, was: str, now: str, sources: list) -> dict:
    """Conditions that name the old file name the new one, once no source
    cites the old file any more."""
    conditions = record.get("invalidated_if")
    if any(s.get("ref") == was for s in sources) or not isinstance(conditions, list):
        return record
    return dict(record, invalidated_if=[
        dict(c, ref=now) if isinstance(c, dict) and c.get("ref") == was else c for c in conditions])


def amend_sources(store, record: dict, evidence: list, reviewed=None) -> tuple:
    """(record with the amend's sources, [[old file, new file], ...]).

    The gate calls this without `reviewed` when the amend is proposed, and
    keeps the moves in the item, so the person reviews them and the item's
    digest covers them. Apply passes them back: it replaces those files and no
    others, and refuses if one of them is no longer a move."""
    updated, sources, moves = record, [dict(s) for s in record.get("sources") or []], []
    untouched = set(range(len(sources)))   # the record's own sources, not replaced yet
    for e in evidence:
        src = _as_source(e)
        same = [i for i, s in enumerate(sources) if s.get("ref") == src["ref"]]
        if any(sources[i].get("select") == src.get("select") for i in same):
            continue
        # Where the record cites one file twice, the digest says which moved.
        mine = [i for i in same if i in untouched]
        alike = [i for i in mine if sources[i].get("sha256") == src.get("sha256")]
        there = _only(sources, alike, src)
        moved = None
        if there is None and (reviewed is None or any(new == src["ref"] for _, new in reviewed)):
            moved = _moved_source(store, record, sources, src)
        if there is not None:
            sources[there] = src
            untouched.discard(there)
        elif moved is not None:
            untouched.discard(moved)
            was, sources[moved] = sources[moved]["ref"], src
            updated = _follow_move(updated, was, src["ref"], sources)
            moves.append([was, src["ref"]])
        elif mine and not alike:
            sources[mine[0]] = src     # a repaired selector on the same locator
            untouched.discard(mine[0])
        else:
            sources.append(src)
    if reviewed is not None and moves != reviewed:
        raise Refused("a file this amend replaces is back, or changed since review; run the curator again and "
                      "review the new proposal")
    return dict(updated, sources=sources), moves


def moves_notice(item: dict) -> list:
    """What an amend replaces, as the gate recorded it: [(old, new)]."""
    return [tuple(pair) for pair in item.get("moves") or []]


def moved_text(store, item: dict) -> list:
    """What surrounded each moved source's text and what surrounds it now, as
    (old place, lines, new place, lines). Read when the review is shown and
    kept nowhere. A source moved when the amend replaces it with one that has
    its digest. Nothing for a memory that is sensitive or changed since."""
    from . import relocate
    from .review_html import read_span

    if item.get("action") != "amend" or not item.get("evidence"):
        return []
    record = preview_record(store, item["target"], item["base_sha256"])
    if record is None:
        return []
    out = []
    try:
        old = record.get("sources") or []
        new = amend_sources(store, record, item["evidence"], item.get("moves") or [])[0]["sources"]
        root = store.source_root(remote_sources=False)
        for was, now in zip(old, new):
            if (was.get("sha256") != now.get("sha256") or not was.get("select") or not now.get("select")
                    or (was.get("ref"), was["select"]) == (now.get("ref"), now["select"])):
                continue
            then = relocate.text_before(root, was)
            status, _, text = read_span(store, now)
            out.append((
                relocate.describe(was["ref"], was["select"]),
                ["(not found in the file's recent Git history)"] if then is None else
                relocate.surroundings(then, was["select"], was["ref"]),
                relocate.describe(now["ref"], now["select"]),
                ["(the source changed or can't be read; run the curator again)"] if text is None else
                relocate.surroundings(text, now["select"], now["ref"])))
    except (Refused, OSError, ValueError, RuntimeError, LookupError, TypeError, AttributeError):
        return []   # an aid to the reader: a damaged item still has to be shown
    return out


def _wording_notice(store, item: dict) -> tuple:
    """(text, shown) for a person who confirms a correction's wording: the
    claim and the sources it rests on, escaped, inside the person check
    (choice 107). shown is the digest of what they saw (_shown_digest), or
    None unless every source has a saved quote and could be read now and the
    memory is the one the proposal names, so only then may the confirmation
    count for more than the wording. A person's own correction has no
    source."""
    from .store import claim_block
    from .textsafe import line

    claim = claim_block(item["successor"].get("claim"))
    if not item.get("evidence"):
        return "You confirm this wording (%s). It rests on your statement.\n%s" % (item["id"], claim), None
    target = preview_record(store, item["target"], item["base_sha256"])
    texts = [_source_now(store, e) for e in item["evidence"]]
    out, shown = [], _shown_digest(item, texts) if target else None
    for e, text in zip(item["evidence"], texts):
        out.append("Source: " + line(str(e.get("ref"))))
        if e.get("select") is not None:
            out.append("Selected by: " + line(json.dumps(e["select"], sort_keys=True, ensure_ascii=False)))
        if text is None:
            out.append("    (cannot be shown now)")
            text = [str(e["quote"])] if e.get("quote") else []
        elif not e.get("quote"):
            out.append("    (no saved quote)")
        out += ["    | " + line(part) for block in text for part in block.split("\n")]
    effect = ("If every source is registered and nothing the memory derives from ranks lower, it is served as "
              "system_of_record." if shown else
              "The memory or a source cannot be shown now, or has no saved quote, so this confirms the wording "
              "only and does not raise its class.")
    return "\n".join(["You confirm that this claim says what its source says (%s). %s" % (item["id"], effect),
                      "Subject: " + (line(str(target.get("subject"))) if target else
                                     "(the memory changed or cannot be shown)"), claim] + out), shown


def _shown_digest(item: dict, texts: list):
    """The digest of a claim beside its sources as a person sees them, or
    None when one is missing or has no saved quote. It covers the column
    names, which a row's own digest does not."""
    if any(text is None or not e.get("quote") for e, text in zip(item["evidence"], texts)):
        return None
    return digest([item["successor"]["claim"], item["evidence"], texts])


def _still_shown(store, item: dict, shown) -> bool:
    """Whether the sources would be shown now as the person saw them."""
    return _shown_digest(item, [_source_now(store, e) for e in item["evidence"]]) == shown


def _source_now(store, e: dict):
    """The span the gate read and, for a table row, each value under its
    column's name, since the row alone does not say which approval is which.
    All from one read. None unless that read still matches and can be shown."""
    from . import selectors
    from .review_html import read_span
    from .credentials import find_credentials

    try:
        status, span, text = read_span(store, e)
        if status not in ("quoted", "match"):
            return None
        if e["select"].get("kind") != "table_row":
            return [span]
        found = selectors.table_row_cells(text, e["select"])
    except (OSError, ValueError, RuntimeError):
        return None
    if not found or len(found[0]) != len(found[1]):
        return None
    cells = ["%s: %s" % pair for pair in zip(*found)]
    return None if find_credentials("\n".join(cells)) else [span] + cells


def _confirmation(store, decision: dict, entry: dict):
    """The confirmation a decision gives a proposed correction, or None
    (choice 107): one accepted, or resolved with its saved proposal. A
    `supersede` resolution rests on the statement alone, so it has none.
    Only `confirms_source` counts, which a review writes after showing the
    claim beside its sources: a claim that merely appears in a statement may
    be denied or doubted there."""
    item, st = entry["item"], (decision.get("statements") or {}).get(entry["id"])
    if (entry.get("resolution") not in (None, "original") or item.get("action") != "supersede"
            or not isinstance(st, dict) or not st.get("confirms_source")
            or not st.get("by") == decision.get("by") == store.config["principal"]):
        return None
    return {"by": st["by"], "at": st["at"]}


def _require_recorded_here(store, run: str, seq: int, path, sha256: str) -> None:
    """A confirmation raises a class, so the decision holding it must be the
    file `tendmem review` committed: added, with these bytes, by one commit
    with that command's subject, naming this file's digest, touching nothing
    outside a review's own files, and never changed since. The same tripwire
    as choice 66 puts on an attest receipt, not a seal (SECURITY.md)."""
    from .store import _REGULAR_MODES, _blob_id, _git

    data = path.read_bytes()
    rel = path.relative_to(store.root).as_posix()
    log = _git(store.root, "-c", "log.showRoot=true", "log", "-m", "--full-history", "--no-renames", "--full-diff",
               "--raw", "--no-abbrev", "--format=%x1e%s%x1f%B%x1f", "--", rel, check=False)
    commits = log.stdout.split("\x1e")[1:]
    ok = log.returncode == 0 and len(commits) == 1 and hashlib.sha256(data).hexdigest() == sha256
    if ok:
        subject, body, raw = commits[0].split("\x1f", 2) if commits[0].count("\x1f") == 2 else ("", "", "")
        changes = [line.split("\t", 1) for line in raw.splitlines() if line.startswith(":") and "\t" in line]
        added = [m.split() for m, p in changes if p == rel]
        ok = (subject == "tendmem review: run %s decision %d" % (run, seq)
              and body.splitlines().count("review-sha256: " + sha256) == 1
              and len(added) == 1 and added[0][4] == "A" and added[0][1] in _REGULAR_MODES
              and added[0][3] == _blob_id(data, added[0][3])
              and all(p in (rel, "rejections.jsonl") or p.startswith("receipts/") and m.split()[4] == "A"
                      for m, p in changes))
    if not ok:
        raise _err("cannot verify that `tendmem review` recorded the confirmation in review %d of run %s; "
                   "nothing was applied. Run the curator again and review the new proposal" % (seq, run))


def _confirmed_record(store, record: dict, confirmation: dict):
    """The record with the person's confirmation, or None unless every source
    is a registered span the kernel reads now, so that the confirmation makes
    it system_of_record. It can lift nothing else: an unregistered, unread or
    changed source keeps the class it has. A claim the source already carries
    verbatim needs no confirmation, as with `attest` (choice 60)."""
    from .store import CaptureRejected

    context = store._authority()
    try:
        if not context or store.stamp_authority(record)["authority"] == "system_of_record":
            return None
        record = dict(record, confirmation=dict(confirmation))
        verified = {i: replace(auth._verify(context, record, i, s), claim_confirmed=True)
                    for i, s in enumerate(record["sources"])}
        stamped = store.stamp_authority(record, verified)
    except CaptureRejected as exc:
        raise Refused(str(exc)) from None
    if stamped["authority"] != "system_of_record":
        return None
    first = stamped["sources"][0]
    stamped["review"] = dict(record["review"], last_verified={
        "at": record["recorded_at"], "source_ref": first["ref"], "authority": first["authority"], "basis": "live"})
    return stamped, verified


def _bind_confirmations(store, confirmed, created) -> None:
    """Write the attest receipt that binds each confirmed record, then read
    its class back through the verifier every read uses. `confirmed` holds
    the (path, text) this apply planned from a person's decision, with the
    item and the digest of what they were shown, and the receipt comes from
    that text, never from the file. A file that differs, a source that would
    be shown differently now, or a record that does not recompute to its
    stored class, stops the apply."""
    from .verify import ATTEST_KIND, claim_digest

    for path, text, item, shown in confirmed:
        record = split_record_file(text)[0]
        if path.read_bytes() != text.encode("utf-8"):
            raise _err("record %s changed while it was being written; nothing was applied" % record["id"])
        store._write_receipt({"kind": ATTEST_KIND, "by": store.config["principal"], "id": record["id"],
                              "statements": [], "claim_sha256": claim_digest(record["claim"]),
                              "confirmation": dict(record["confirmation"])}, created=created)
        with store._counting(created):
            ok = store._authority().verify(record, 0, record["sources"][0]).claim_confirmed
            same = ok and store.stamp_authority(dict(record, authority="untrusted"))
        if (not same or same["authority"] != record["authority"] or same["sources"] != record["sources"]
                or not _still_shown(store, item, shown)):
            raise _err("a source changed while the correction was being applied; nothing was applied, run it again")


def _statement_source(statement: dict) -> dict:
    """A person's review statement as a source: its quote is its span."""
    from .spans import span_digest

    return {"ref": statement["ref"], "authority": statement["authority"], "observed_at": statement["observed_at"],
            "quote": statement["quote"], "sha256": span_digest(statement["quote"])}


def _check_record(store, record: dict, body: str, active=True, verifications=None) -> dict:
    from .store import CaptureRejected, impossible_dates, policy_findings

    if credential_findings(record, body):
        raise Refused("the result would hold credential-shaped content")
    if active:
        try:
            record = store.stamp_authority(record, verifications)
        except CaptureRejected as exc:
            raise Refused(str(exc)) from None
    errors = store._validate_for_profile(record) + impossible_dates(record)
    if active:
        errors += policy_findings(record, store.config["profile"])[0]
        if not errors and store.config["modules"].get("access-inheritance"):
            from .access import read_problem
            problem = read_problem(store, record)
            if problem:
                errors.append(problem)
        if not errors:
            from .subject_policy import validate
            from .store import StoreError
            try:
                validate(store, record)
            except StoreError as exc:
                raise Refused(str(exc)) from None
    if errors:
        raise Refused("the result fails the %s profile: %s" % (store.config["profile"], "; ".join(errors)))
    return record


def _retire(store, record, body, changes) -> tuple:
    retired = dict(record, **changes)
    for k, v in list(changes.items()):
        if v is None:
            retired.pop(k, None)
    _check_record(store, retired, body, active=False)
    return retired


def _new_read(store, rids) -> list:
    """What a stale item's records read as now, for the result and the
    receipt. A sensitive record, or one that cannot be parsed, is left
    out: no digest of it, and none of its text, reaches a committed file
    (choice 93)."""
    from .spans import file_digest

    out = []
    for r in rids:
        if not isinstance(r, str):
            continue
        path = record_file(store, r)[1]
        try:
            data = path.read_bytes() if path is not None else None
        except OSError:
            data = None
        if data is None:
            out.append({"id": r, "sha256": None})
            continue
        try:
            record, _ = split_record_file(data.decode("utf-8"))
        except (UnicodeDecodeError, RecordFileError, ValueError):
            record = None
        if isinstance(record, dict) and record.get("sensitive", False) is False:
            out.append({"id": r, "sha256": file_digest(data)})
    return out


@refuses_unfinished_restore
def plan_writes(store, item: dict, shown: dict, run: str, confirmation=None) -> list:
    """[(path, new text or None)] that applying one gated item would write.
    `confirmation` is the person's confirmation of a successor's wording.
    Raises Refused when the result could not be written."""
    from .store import RECORD_DIRS

    rid = item["target"]
    if item["action"] == "add":
        return _add_writes(store, item, run)
    d, path = record_file(store, rid)
    if path is None:
        raise Refused("no record %s that is a regular file reached through no link" % rid)
    if confirmation:
        # The successor takes its subject, scope and ancestry from this read,
        # so it must be the memory the person and the gate saw (choice 107).
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != item["base_sha256"]:
            raise Refused("the memory changed while its correction was being applied; run the curator again and "
                          "review the new proposal")
        record, body = split_record_file(data.decode("utf-8"))
    else:
        record, body = split_record_file(read_text(path))
    now = store.clock()
    today, at = now.date(), _ts(store)
    statement = shown.get("review_source")
    action = item["action"]
    history = store.root / "history" / (rid + ".md")
    out = []
    if action == "confirm":
        lv = _last_verified(item, statement, at)
        if lv is None and statement is None:
            raise Refused("a confirm needs a qualifying source or a person's statement")
        review = dict(record["review"], next_review=(today + timedelta(days=_interval(store, record))).isoformat())
        if lv is not None:
            review["last_verified"] = lv
        # else: a person checked it and moves the date; with no source that
        # qualifies, last_verified is not written (DESIGN section 4).
        out.append((path, render_record_file(_check_record(store, dict(record, review=review), body), body)))
    elif action == "down_weight":
        retrieval = dict(record.get("retrieval") or {})
        retrieval["down_weight"] = {"factor": item["factor"], "reason": item["reason"], "at": at}
        out.append((path, render_record_file(_check_record(store, dict(record, retrieval=retrieval), body), body)))
    elif action == "amend" and hot_change(item):
        updated = dict(record, retrieval=dict(record.get("retrieval") or {}, hot="promote_hot" in item))
        if _check_record(store, copy.deepcopy(updated), body) != updated:
            raise Refused("changing the startup line would change authority")
        out.append((path, render_record_file(updated, body)))
    elif action == "amend" and "bind_json" in item:
        from . import bind_json
        from .store import StoreError

        try:
            updated = bind_json.checked(store, item)
        except StoreError as exc:
            raise Refused(str(exc)) from None
        if _check_record(store, updated, body) != updated:
            raise Refused("binding would change authority")
        out.append((path, render_record_file(updated, body)))
    elif action == "amend" and "depends_on" in item:
        # Evidence supports this decision. It is not new evidence for the claim.
        updated = dict(record)
        if item["depends_on"]:
            updated["depends_on"] = item["depends_on"]
        else:
            updated.pop("depends_on", None)
        out.append((path, render_record_file(_check_record(store, updated, body), body)))
    elif action == "amend":
        # `shown` is the reviewed item: the gate does not carry its own stamp.
        updated, _ = amend_sources(store, record, item.get("evidence") or [], shown.get("moves") or [])
        out.append((path, render_record_file(_check_record(store, updated, body), body)))
    elif action in ("supersede", "repoint"):
        problem = gt.successor_dates_problem(record, item, today)
        if problem:
            raise Refused(problem)
        end, _ = gt.successor_dates(record, item, today)
        succ_id, succ_text = _successor(store, item, record, statement, run, today, at, confirmation)
        retired = _retire(store, record, body, {"status": "superseded", "superseded_by": succ_id, "valid_to": end})
        out += [(path, None), (history, render_record_file(retired, body)),
                (store.root / "records" / (succ_id + ".md"), succ_text)]
    elif action == "merge":
        start = record.get("valid_from")
        end = today.isoformat() if not start or start <= today.isoformat() else start
        retired = _retire(store, record, body,
                          {"status": "superseded", "superseded_by": item["survivor"], "valid_to": end})
        out += [(path, None), (history, render_record_file(retired, body))]
    elif action == "retract":
        evidence = [_as_source(e) for e in item.get("evidence") or []]
        if statement is not None:
            evidence.append({"ref": statement["ref"], "authority": statement["authority"],
                             "observed_at": statement["observed_at"], "quote": statement["quote"]})
        if not evidence:
            raise Refused("a retraction needs evidence or a person's statement")
        retired = _retire(store, record, body, {
            "status": "retracted", "valid_to": None, "superseded_by": None,
            "retraction": {"at": at, "kind": item["kind"], "reason": item["reason"], "evidence": evidence}})
        out += [(path, None), (history, render_record_file(retired, body))]
    else:
        raise Refused("%s writes nothing" % action)
    for p, text in out:
        if text is not None and p != path and p.exists():
            raise Refused("%s exists already; ids are never reused" % p.relative_to(store.root).as_posix())
    return out


def _add_writes(store, item, run) -> list:
    """The one new record an accepted add writes, built by the kernel from
    the reviewed subject, claim and re-read evidence (pattern.build_record)."""
    from . import pattern

    problem = pattern.holder_problem(store, item["record"])
    if problem:
        raise Refused(problem)
    rid, record, body = pattern.build_record(store, item, run)
    if rid in store._taken_ids():
        raise Refused("id %s is already used in this store; ids are never reused" % rid)
    path = store.root / "records" / (rid + ".md")
    if os.path.lexists(path):
        raise Refused("records/%s.md exists already; ids are never reused" % rid)
    return [(path, render_record_file(_check_record(store, record, body), body))]


def _successor(store, item, record, statement, run, today, at, confirmation=None) -> tuple:
    from .store import CaptureRejected

    succ = item["successor"]
    holder = store.active_holder(record["subject"], store.scope_key(record))
    if holder not in (None, record["id"]):
        raise Refused("another active record (%s) holds the subject" % holder)
    claim = succ["claim"]
    if store.retracted_claim(claim):
        raise Refused("a retracted record held this claim; it is not captured again")
    rid = succ.get("id") or store._generate_id(record["subject"])
    if rid in store._taken_ids():
        raise Refused("id %s is already used in this store" % rid)
    sources = [_as_source(e) for e in item.get("evidence") or []]
    if not sources and statement is not None:
        # A person's own supersede (a flag's resolution) rests on their statement.
        sources = [_statement_source(statement)]
    if not sources:
        raise Refused("a successor needs at least one source")
    review = {k: record["review"][k] for k in ("volatility", "consequence") if k in (record.get("review") or {})}
    review["next_review"] = (today + timedelta(days=_interval(store, record))).isoformat()
    lv = _last_verified(item, statement, at)
    if lv is not None:
        review["last_verified"] = lv
    new = {
        "schema_version": 1, "id": rid, "type": record.get("type", "semantic"), "mode": succ["mode"],
        "subject": record["subject"], "claim": claim, "stance": "asserted", "scope": record.get("scope"),
        "status": "active", "valid_from": gt.successor_dates(record, item, today)[1],
        "recorded_at": at, "supersedes": [record["id"]], "sources": sources, "review": review,
        "created_by": {"runtime": store.runtime, "run_id": run, "principal": store.config["principal"]},
    }
    for k in ("event_stage", "invalidated_if", "entities", "access", "derived_from", "depends_on"):
        if k in record:
            new[k] = copy.deepcopy(record[k])
    if new["scope"] is None:
        new.pop("scope")
    if any(s.get("authority") == "untrusted" or auth.is_external_ref(s["ref"]) for s in sources):
        new["stance"] = "reported"
    if succ["mode"] == "pointer":
        try:
            new["pointer"], _ = store._capture_pointer(succ["pointer"], store.source_root(), claim)
        except CaptureRejected as exc:
            raise Refused("the successor's pointer: %s" % exc) from None
    body = succ.get("body") or ""
    found = _confirmed_record(store, new, confirmation) if confirmation else None
    new, verified = found or (new, None)
    return rid, render_record_file(_check_record(store, new, body, verifications=verified), body)


# ------------------------------------------------------------ apply


@dataclass
class ApplyResult:
    run: str
    applied: list = field(default_factory=list)
    stale: list = field(default_factory=list)
    refused: list = field(default_factory=list)
    receipt: object = None
    written: list = field(default_factory=list)


def _strip(item: dict) -> dict:
    return {k: v for k, v in item.items() if k not in _KERNEL_ONLY}


def _derivation_problem(data: dict, item: dict, iid: str):
    """Why an accepted item is not what the run proposed, or None."""
    run_items = {i["id"]: i for i in data["items"]}
    base = run_items.get(iid)
    if base is None or item.get("id") != iid:
        return "the run has no item %s" % iid
    if "resolved_from" not in item:
        mine = {k: v for k, v in item.items() if k != "review_source"}
        return None if mine == base else "the payload differs from the proposal in the run"
    if item["resolved_from"] != iid or base.get("action") != "flag":
        return "the resolution does not name its flag"
    if matches_saved_change(base, item):
        return None
    # A person's own change: retract, supersede or confirm on a record the
    # flag is about, resting on their statement and nothing else.
    keys = {"id", "action", "target", "base_sha256", "evidence", "resolved_from", "held_for_person",
            "review_source"}
    action = item.get("action")
    extra = {"retract": {"kind", "reason"}, "supersede": {"successor"}, "confirm": set()}.get(action)
    succ = item.get("successor")
    if (extra is None or item.get("evidence") != [] or item.get("target") not in flag_records(base)
            or not set(item) <= keys | extra
            or (action == "retract" and item.get("kind") not in ("never_true", "withdrawn"))
            or (action == "supersede" and (not isinstance(succ, dict) or set(succ) - {"claim", "mode"}
                                           or succ.get("mode") != "value"))):
        return "the payload differs from the flag it resolves"
    return None


def _applied(store, run: str) -> set:
    """The review digests of this run that an apply receipt names, from the
    receipts the kernel audit counts (choice 66) and nothing else: a receipt
    committed or edited by hand neither blocks an apply nor refuses the run.
    The audit is a tripwire on a file store, not a seal (SECURITY.md)."""
    return {data.get("review_sha256") for _, data in store.counted_receipts()[0]
            if isinstance(data, dict) and data.get("kind") == "apply" and data.get("run") == run}


def apply(store, run: str, confirm: str) -> ApplyResult:
    if not isinstance(confirm, str) or not _HEX.match(confirm):
        raise _err("--confirm takes the review digest that `tendmem review` printed")
    with store._lock():
        store._require_receipted_config()
        epoch = store._read_begin()
        observed = {}
        data = load_run(store, run, observed=observed)
        match = [(seq, path, d) for seq, path, d in data["decisions"] if observed[path] == confirm]
        if not match:
            raise _err("no review of run %s has that digest; nothing was applied" % run)
        seq, dpath, decision = match[0]
        if confirm in _applied(store, run):
            raise _err("review %d of run %s was already applied" % (seq, run))
        ids = {entry["id"] for entry in decision["accepted"]}
        for other_seq, _, other in data["decisions"]:
            if other_seq == seq:
                continue
            others = set(other["acknowledged"] + other["rejected"]) | {e["id"] for e in other["accepted"]}
            if ids & others:
                if other_seq > seq:
                    raise _err("a later decision superseded this review")
                _require_verified(store, run, data)
        if any(e.get("resolution") == "original" for e in decision["accepted"]):
            _require_verified(store, run, data)
        if any(_confirmation(store, decision, e) for e in decision["accepted"]):
            _require_recorded_here(store, run, seq, dpath, confirm)
        ctx = gt.GateContext.for_apply(store, data.get("curator", ""), {
            "run": run, "seq": seq, "by": decision.get("by"), "statements": decision.get("statements") or {}})
        result = ApplyResult(run)
        before, created, confirmed = {}, [], []
        try:
            for entry in decision["accepted"]:
                iid, item = entry["id"], entry["item"]
                if digest(item) != entry["digest"]:
                    result.refused.append({"id": iid, "reasons": ["the payload differs from the reviewed one "
                                                                  "(item digest)"]})
                    continue
                problem = _derivation_problem(data, item, iid)
                if problem:
                    result.refused.append({"id": iid, "reasons": [problem]})
                    continue
                flag = next(i for i in data["items"] if i["id"] == iid)
                stale = None
                if "resolved_from" in item:
                    # An escalated flag is a person's to resolve against the
                    # records as they are now; the item's own digests bind it.
                    state, why = flag_state(store, run, flag)
                    stale = why if state in ("closed", "needs_recheck") else None
                if stale:
                    # A record the flag bound changed, moved or went since
                    # review: the flag goes back for a new pass.
                    result.stale.append({"id": iid, "reasons": ["flag %s is stale: %s" % (iid, stale)],
                                         "new_read": _new_read(store, flag_records(flag))})
                    continue
                gated = gt.check(store, _strip(item), ctx)
                if gated.outcome == gt.STALE:
                    result.stale.append({"id": iid, "reasons": gated.reasons, "new_read": gated.new_read})
                    continue
                if gated.outcome != gt.PASS:
                    result.refused.append({"id": iid, "reasons": gated.reasons})
                    continue
                try:
                    confirmation = _confirmation(store, decision, entry)
                    shown = decision["statements"][iid]["confirms_source"] if confirmation else None
                    if confirmation and not _still_shown(store, item, shown):
                        raise Refused("a source no longer reads as it was shown when its wording was confirmed "
                                      "(a column renamed, say); run the curator again and review the new "
                                      "proposal")
                    writes = plan_writes(store, gated.item, item, run, confirmation)
                except (Refused, RecordFileError, OSError) as exc:
                    result.refused.append({"id": iid, "reasons": [str(exc)]})
                    continue
                except (KeyError, TypeError, ValueError, AttributeError) as exc:
                    # A record file whose content the plan cannot use (the
                    # item itself passed load_run) is refused on its own; it
                    # never aborts the rest of the review.
                    result.refused.append({"id": iid, "reasons": ["the record file cannot be used: %s"
                                                                  % type(exc).__name__]})
                    continue
                store._read_end(epoch)
                for p, text in writes:
                    if p not in before:
                        before[p] = p.read_bytes() if p.exists() else None
                    if text is None:
                        os.remove(p)
                    else:
                        p.parent.mkdir(parents=True, exist_ok=True)
                        replace_file(p, text.encode("utf-8"))
                        if (confirmation and p.parent == store.root / "records" and before[p] is None
                                and split_record_file(text)[0].get("confirmation") == confirmation):
                            confirmed.append((p, text, item, shown))
                result.applied.append(iid)
                if item.get("action") == "add" and ctx.applied is not None:
                    # A later add in this apply compares with this one too.
                    from .proposals import evidence_key
                    ctx.applied.append((run, iid, evidence_key(gt.respell(store, item))))
            paths = list(before)
            receipt = store._write_receipt({
                "kind": "apply", "run": run, "review_seq": seq, "review_sha256": confirm, "by": store.runtime,
                "approver": decision.get("by"), "applied": result.applied,
                "stale": [{"id": s["id"], "new_read": s["new_read"], "reasons": ["evidence_changed"]}
                          for s in result.stale],
                "refused": [{"id": r["id"], "count": len(r["reasons"]), "reasons": ["change_refused"]}
                            for r in result.refused],
                "files": {p.relative_to(store.root).as_posix(): (file_digest(p) if p.exists() else None)
                          for p in paths},
            }, created=created)
            result.receipt = receipt
            _bind_confirmations(store, confirmed, created)
            # A new record resting on a registered span the kernel read live
            # gets the witness capture writes, in the same commit, so a later
            # change to that span serves it labelled (choice 57, DESIGN test 23).
            for p in paths:
                if before[p] is None and p.parent == store.root / "records" and p.exists():
                    witness = store._witness_payload(split_record_file(read_text(p))[0])
                    if witness:
                        store._write_receipt(witness, created=created)
            store._commit(paths + created, "tendmem apply: run %s review %d\n\napplied: %s\nstale: %d\n"
                          "refused: %d\nreview-sha256: %s"
                          % (run, seq, ", ".join(result.applied) or "none", len(result.stale),
                             len(result.refused), confirm))
        except BaseException:
            store._unstage(list(before) + created)
            for p, old in before.items():
                if old is None:
                    if p.exists():
                        os.remove(p)
                else:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    replace_file(p, old)
            for p in created:
                if p.exists():
                    os.remove(p)
            raise
        result.written = list(before)
        return result


# ------------------------------------------------------------ show


_VIA = {"browser": "in the browser", "batch": "in a batch at a terminal", "chat": "by a click in the chat"}


def decided_via(store, path) -> str:
    """How the person confirmed a decision, from the commit that recorded it."""
    from .store import _git

    message = _git(store.root, "log", "-1", "--format=%B", "--", path.relative_to(store.root).as_posix(),
                   check=False).stdout or ""
    named = re.findall(r"^via: (\w+)$", message, re.M)
    return _VIA.get(named[-1], "in a way this version does not know") if named else "at a terminal"


@refuses_unfinished_restore
def show(store, run: str, fmt: str = "text", only=None, data=None):
    """only: render that one item and nothing else of the run (no other
    item, no gate rejections), for a page that may show only some records.
    data: the run as load_run returned it, when the caller already read it."""
    data = load_run(store, run) if data is None else data
    # Decision state comes from the whole run: verified() compares against it.
    done = decided(store, run, data)
    if only is not None:
        data = dict(data, items=[i for i in data["items"] if i["id"] == only], rejected=[])
        if not data["items"]:
            raise _err("no item %s in run %s" % (only, run))
        done = {k: v for k, v in done.items() if k == only}
    if any(i["action"] == "flag" for i in data["items"]):
        attempts = recheck_attempts(store)
        for item in data["items"]:
            if attempts.closed.get(flag_ref(run, item)) == digest(item):
                done.setdefault(item["id"], "settled by recheck")
    if fmt == "json":
        return {"run": run, "curator": data["curator"], "items": data["items"], "rejected": data["rejected"],
                "decided": done}
    out = (["[run %s | curator %s | item %s]" % (run, data.get("curator"), only)] if only is not None else
           ["[run %s | curator %s | %d items | %d rejected by the gate]"
            % (run, data.get("curator"), len(data["items"]), len(data.get("rejected") or []))])
    ancestors = startup_ancestors(store, [i.get("original", i) for i in data["items"]])
    for item in data["items"]:
        out += _render_item(store, item, done.get(item["id"]), fmt == "diff", run, ancestors)
    for r in data.get("rejected") or []:
        out.append("[gate rejected | %s %s | %s | target %s]" % (r.get("origin"), r.get("index"), r.get("action"),
                                                               r.get("target")))
        out += ["  " + reason for reason in r.get("reasons") or []]
    if only is None:
        out += ["[decision %d | confirmed %s]" % (seq, decided_via(store, path)) for seq, path, _ in data["decisions"]]
    return visible("\n".join(out) + "\n")


def preview_record(store, rid, digest):
    """Only show a public record from the exact bytes a proposal names."""
    import hashlib
    from .schema import record_errors
    from .store import ACTIVE_DIRS

    directory, path = record_file(store, rid)
    if directory not in ACTIVE_DIRS:
        return None
    try:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            return None
        record, body = split_record_file(data.decode("utf-8"))
        if (not isinstance(record, dict) or record.get("id") != rid or record.get("sensitive")
                or record.get("status") != "active" or record_errors(record, "minimal", authority=False)
                or credential_findings(record, body)):
            return None
        return record
    except (OSError, ValueError, RecordFileError, RecursionError):
        return None


_RETIREMENTS = ("merge", "retract", "supersede", "repoint")


def startup_ancestors(store, items):
    """Find retirement targets that may indirectly remove startup lines.

    Use ordinary active record metadata once per review. Never open a
    sidecar or re-read unrelated sources. A marked descendant may not be
    eligible at the next session, so warn of possible loss only. An
    assumption (depends_on) does not make its owner ineligible.
    """
    targets = {item["target"] for item in items if item["action"] in _RETIREMENTS}
    if not targets:
        return set()

    from . import curate, hotset

    parents, pending = {}, []
    for rid, record, _, _ in curate._active(store):
        ids = record.get("derived_from")
        if not isinstance(ids, list) or not ids or not all(isinstance(pid, str) for pid in ids):
            continue
        parents[rid] = ids
        if hotset._is_hot(record) and record.get("authority") != "untrusted":
            pending.extend(ids)

    seen = set()
    while pending:
        rid = pending.pop()
        if rid not in seen:
            seen.add(rid)
            pending.extend(parents.get(rid, ()))
    return targets & seen


def delivery_warning(store, item, record=None, *, ancestors=None):
    """A startup line can disappear even if lookup by ID still works."""
    if item.get("demote_hot") is True:
        return ("Startup impact: remove %s from the next generated hot set. "
                "The record remains available under normal recall rules." % item["target"])
    if item.get("promote_hot") is True:
        return ("Startup impact: add %s to the next generated hot set, so every new session loads its line."
                % item["target"])
    action = item.get("action")
    if action not in _RETIREMENTS:
        return None
    if record is None:
        record = preview_record(store, item["target"], item["base_sha256"])
    if not record:
        return None
    if ancestors is None:
        ancestors = startup_ancestors(store, [item])
    indirect = ("Hot reminders derived from this record may disappear at the next session. "
                "Check which steps still need to appear at startup." if item["target"] in ancestors else "")
    if (record.get("retrieval") or {}).get("hot") is not True:
        return "Startup impact: " + indirect if indirect else None
    warning = ("Startup impact: applying this change retires hot record %s. "
               "Its line will leave the next regenerated hot set." % item["target"])
    if action == "merge":
        warning += " The survivor keeps its own settings. Check that it covers every required step."
    elif action != "retract":
        warning += " The successor does not inherit hot delivery."
    return warning + " " + indirect if indirect else warning


def dependency_preview(record, item):
    import json
    from .proposals import valid_dependencies

    old = record.get("depends_on", []) if record is not None else None
    before = json.dumps(old, sort_keys=True) if valid_dependencies(old) else "[withheld]"
    return "Replace dependencies from %s to %s" % (before, json.dumps(item["depends_on"], sort_keys=True))


def claim_note(store, item) -> str | None:
    """What a proposed claim states that its evidence does not contain
    (claim_details.py), or None."""
    from .claim_details import note
    from .review_html import span_view

    item = item.get("original", item)
    new = item.get("record") if item.get("action") == "add" else item.get("successor")
    if not isinstance(new, dict) or new.get("mode") == "pointer" or "pointer" in new:
        return None
    cited = []
    for e in item.get("evidence") or []:
        text = e.get("quote")
        if text is None:
            try:
                # Nothing about a span the viewer withholds: a note, or its
                # absence, would say what the hidden text contains.
                status, text = span_view(store, e)
                text = text if status == "match" else None
            except (OSError, ValueError, RuntimeError):
                text = None
        cited.append((text, e.get("ref") or "", e.get("select")))
    return note(new.get("claim"), cited, new.get("valid_from") or item.get("valid_from"))


def _render_item(store, item, decision, as_diff, run, ancestors) -> list:
    head = ["item %s" % item.get("id"), item.get("action"), "target %s" % item.get("target"),
            "tier %s" % item.get("review_tier")]
    if item.get("downgraded_from"):
        head.append("was a %s" % item["downgraded_from"])
    if item.get("held_for_person"):
        head.append("needs a person's statement")
    if item.get("confidence"):
        head.append("confidence %s (the curator's own estimate)" % item["confidence"])
    head.append("decided: %s" % decision if decision else "open")
    lines = ["", "[" + " | ".join(str(h).replace("|", "/") for h in head) + "]"]
    warning = delivery_warning(store, item.get("original", item), ancestors=ancestors)
    if warning:
        lines.append("  " + warning)
    if item.get("action") == "retract":
        lines.append("  retraction: %s (%s)" % (item.get("kind"), {
            "never_true": "the claim was never true", "withdrawn": "withdrawn on request"}.get(
                item.get("kind"), "kind not stated")))
        if item.get("reason"):
            lines.append("  reason given: " + " ".join(str(item["reason"]).split()))
    if item.get("reasoning"):
        lines.append("  The curator wrote (not evidence): " + " ".join(item["reasoning"].split()))
    for reason in item.get("gate") or []:
        lines.append("  Gate: " + reason)
    for n, e in enumerate(item.get("evidence") or [], 1):
        what = e.get("unverified") and "not read: %s" % e["unverified"] or "%s, read %s" % (
            e.get("authority"), e.get("observed_at"))
        lines.append("  evidence %d: %s | %s" % (n, e.get("ref"), what))
        span = e.get("quote")
        if span:
            lines += ["    > " + line for line in span.split("\n")]
        if item.get("action") == "add" and isinstance(e, dict):
            lines += _add_span_lines(store, e)
    detail = claim_note(store, item)
    if detail:
        lines.append("  Check: " + detail)
    for c in item.get("cites") or []:
        lines.append("  cites record %s (sha256 %s)" % (c.get("id"), c.get("sha256", "")[:12]))
    if "original" in item:
        item = original_change(item)
        if any("unverified" in e for e in item["evidence"]):
            lines.append("  Saved proposal for inspection only. Request fresh evidence before resolving.")
            as_diff = False
        else:
            lines.append("  Saved proposal: use --resolve %s=original with your own statement." % item["id"])
            if item["action"] == "supersede":
                lines.append("  If the claim says what its source says, add --confirm-successor %s: a registered "
                             "source then keeps its standing. A supersede resolution drops the source." % item["id"])
    if item.get("action") == "merge":
        lines.append("  Keep this memory instead: %s" % item.get("survivor"))
    if item.get("action") == "down_weight":
        lines.append("  New rank factor (1 is unchanged): %s" % item.get("factor"))
    succ = item.get("successor")
    if "bind_json" in item:
        from .bind_json import summary

        lines.append("  " + summary(item))
    for old, new in moves_notice(item):
        lines.append("  %s is gone, so %s replaces it as a source" % (old, new))
    for was, before, now, after in ([] if decision else moved_text(store, item)):
        for label, place, around in (("Before", was, before), ("Now", now, after)):
            lines.append("  %s, %s:" % (label, _line(place)))
            lines += ["    | " + _line(text) for text in around]
    if "depends_on" in item:
        record = preview_record(store, item["target"], item["base_sha256"])
        lines.append("  " + dependency_preview(record, item))
    if succ and not as_diff:
        lines.append("  successor claim: " + " ".join(succ.get("claim", "").split()))
    if item.get("action") == "add" and isinstance(item.get("record"), dict) and not as_diff:
        lines.append("  new record (when curated, the target id was not in the store): subject %s"
                     % item["record"].get("subject"))
        lines.append("  proposed claim: " + " ".join(str(item["record"].get("claim", "")).split()))
    if as_diff and item.get("action") not in ("flag",):
        lines += _diff(store, item, run)
    return lines


TERMINAL_SPAN_CHARS = 1200


def _add_span_lines(store, evidence) -> list:
    """An add's evidence as a person must judge it: the selector and the
    span the kernel reads now, shown only while it matches the digest the
    gate recorded. The HTML viewer's rules apply: a whole-file, very long
    or credential-shaped span is withheld (its line count is shown)."""
    from . import selectors
    from .review_html import _SELECTOR, span_view

    lines = []
    if _SELECTOR.is_valid(evidence.get("select")):
        lines.append("    selector: " + selectors.describe(evidence["select"]))
    try:
        status, span = span_view(store, evidence)
    except (OSError, ValueError, RuntimeError):
        status, span = "unavailable", None
    if status == "unavailable":
        return lines + ["    span: unavailable now; do not accept on this evidence"]
    if status == "legacy":
        return lines + ["    span: unverifiable (%s)" % selectors.LEGACY_TYPE]
    if status == "changed":
        return lines + ["    span: the source changed since the gate read it; run the curator again"]
    if status == "quoted":
        return lines + ["    span: re-read now; it matches the quote above"]
    if status == "withheld":
        return lines + ["    span: digest matches; text withheld (whole file, over 2000 characters or "
                        "credential-shaped), %d lines; open %s to read it" % (len(span.splitlines()), evidence["ref"])]
    text, cut = span, False
    if len(text) > TERMINAL_SPAN_CHARS:
        text, cut = text[:TERMINAL_SPAN_CHARS], True
    lines.append("    span (re-read now, digest matches):")
    lines += ["    | " + line for line in text.split("\n")]
    if cut:
        lines.append("    | [truncated at %d of %d characters]" % (TERMINAL_SPAN_CHARS, len(span)))
    return lines


def _diff(store, item, run) -> list:
    import difflib

    try:
        writes = plan_writes(store, item, item, run)
    except (Refused, RecordFileError, OSError, KeyError, TypeError) as exc:
        return ["  (no diff: %s)" % exc]
    lines = []
    for p, text in writes:
        rel = p.relative_to(store.root).as_posix()
        old = read_text(p) if p.exists() else ""
        new = text or ""
        lines += ["  " + line.rstrip("\n") for line in difflib.unified_diff(
            old.splitlines(True), new.splitlines(True), "a/" + rel if old else "/dev/null",
            "b/" + rel if text is not None else "/dev/null")]
    return lines
