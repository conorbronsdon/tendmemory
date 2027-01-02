"""Human integration of append-only capture drafts. No proposal can confirm itself."""
from __future__ import annotations

import copy
import json
import re
from contextlib import contextmanager
from datetime import datetime, timezone

from . import audit_json
from . import authority, gate, hotset, person, sidecar_capture
from .credentials import find_credentials
from .eligibility import eligibility_reasons
from .proposals import digest
from .reader import is_local_ref
from .recordfile import create_file, file_errors, render_record_file, split_record_file
from .sidecar import personal_data_shapes
from .store import (RECORD_DIRS, CaptureInput, SourceInput, StoreError, SubjectHeld,
                    _blob_id, _git, _is_blob, impossible_dates, policy_findings,
                    refuses_unfinished_restore, sha256_bytes, unsafe_id, valid_id)

_NAME = re.compile(r"[0-9]{8}T[0-9]{6}Z-[a-z0-9]{6}-[a-z0-9-]+")


def _name(value):
    name = value.removesuffix(".json")
    if not _NAME.fullmatch(name):
        raise StoreError("use the draft name printed by tendmem inbox list")
    return name


@refuses_unfinished_restore
def history(store):
    """Counted inbox decisions only. Keep record IDs, approvers and arbitrary
    receipt fields out of the listing. The receipt itself has the audit trail."""
    rows = []
    for path, data in store.counted_receipts()[0]:
        if not isinstance(data, dict) or data.get("kind") not in ("apply", "decline"):
            continue
        name, at, review = data.get("draft"), data.get("at"), data.get("review_sha256")
        if (not isinstance(name, str) or not _NAME.fullmatch(name)
                or not isinstance(at, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z", at)
                or not isinstance(review, str) or not re.fullmatch(r"[0-9a-f]{64}", review)
                or not re.fullmatch(r"[0-9]{6,}-[0-9]{8}T[0-9]{6}Z-(apply|decline)\.json", path.name)):
            continue
        state = "applied" if data["kind"] == "apply" else "declined"
        rows.append({"draft": name, "state": state, "at": at, "receipt": path.name, "review_sha256": review})
    return rows


def _decision(store, name):
    matches = [row for row in history(store) if row["draft"] == name]
    if len(matches) > 1:
        raise StoreError("multiple decisions for this draft. Inspect tendmem inbox history")
    return matches[0] if matches else None


@refuses_unfinished_restore
def pending(store):
    # Only handles. Even an unlocked sensitive draft never supplies a preview.
    directory = store.root / "inbox"
    if store._crosses_a_link(directory / ".gitkeep"):
        raise StoreError("inbox must be a plain directory")
    done = {row["draft"] for row in history(store)}
    return [p.stem for p in sorted(directory.glob("*.json"))
            if _NAME.fullmatch(p.stem) and p.stem not in done and store._is_plain_file(p)]


def _committed(store, name):
    """Read the named bytes without interpreting them or opening a sidecar."""
    path = store.root / "inbox" / (name + ".json")
    if not store._is_plain_file(path):
        raise StoreError("no plain inbox file for that draft")
    raw = path.read_bytes()
    rel = path.relative_to(store.root).as_posix()
    entry = _git(store.root, "ls-tree", "HEAD", "--", rel).stdout.split()
    if len(entry) != 4 or entry[0] != "100644" or not _is_blob(raw, entry[2]):
        raise StoreError("draft differs from the committed file")
    return raw, rel


def _read(store, name):
    decision = _decision(store, name)
    if decision:
        raise StoreError("draft was already " + decision["state"])
    raw, rel = _committed(store, name)
    # Bind the bytes to the original capture. A hand edit cannot introduce
    # extra fields or discard the channel taint applied by the writer.
    history = _git(store.root, "log", "--no-renames", "--format=%B", "--", rel).stdout.strip()
    expected = ("tendmem capture: inbox proposal %s\n\nproposals: 1\nfile-sha256: %s"
                % (name, sha256_bytes(raw)))
    if history != expected:
        raise StoreError("draft does not match its original capture commit")
    data = audit_json.loads(raw.decode("utf-8"))
    if (not isinstance(data, dict) or set(data) != {"kind", "record", "body"}
            or data["kind"] != "capture" or not isinstance(data["record"], dict)
            or not isinstance(data["body"], str)
            or raw != (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")):
        raise StoreError("malformed capture draft")
    record = data["record"]
    if record.get("sensitive") or "sidecar" in record:
        raise StoreError("sensitive inbox drafts are unsupported and stay sealed")
    store._reject_credentials(record, data["body"])
    if (store._validate_for_profile(record) or impossible_dates(record)
            or record.get("scope") != store.config["scope"] or record.get("status") != "active"
            or not valid_id(record["id"]) or unsafe_id(record["id"])):
        raise StoreError("capture no longer meets the store profile, scope or date rules")
    if record["mode"] != "value" or record.get("type") not in ("semantic", "episodic"):
        raise StoreError("inbox apply supports semantic and episodic values only")
    return record, data["body"], sha256_bytes(raw)


def _evidence(store, record):
    # A new capture has no existing target for gate.check. Run the same
    # per-span apply gate used by curation, including memory and history checks.
    ctx = gate.GateContext.for_apply(store, "inbox", {})
    auth = store._authority()
    spans = []
    for i, source in enumerate(record["sources"], 1):
        ref = source["ref"]
        if not is_local_ref(ref) or not source.get("select") or not source.get("sha256"):
            raise StoreError("each source needs a local selector and captured digest")
        if store.source_root().link_problem(ref):
            raise StoreError("linked source paths cannot be applied")
        try:
            gate._evidence(store, source, i, record["claim"], {}, ctx, record, auth)
        except (gate._Reject, gate._Stale) as exc:
            raise StoreError(str(exc)) from None
        selected = store._capture_selection("source %d" % i, ref, source["select"], store.source_root())
        span = selected.span
        if selected.sha256 != source["sha256"] or find_credentials(span) or personal_data_shapes(span):
            raise StoreError("selected evidence changed or cannot be shown safely")
        spans.append(span)
    return spans


def _rebuild(store, record, body):
    # Replay the original inputs against current policy at the capture date.
    # In particular, applying a delayed draft must never extend its expiry.
    sources = [SourceInput(s["ref"], quote=s.get("quote"), select=s["select"],
                           channel=(authority.CHANNEL_EXTERNAL if s["authority"] == "untrusted"
                                    else authority.CHANNEL_AGENT)) for s in record["sources"]]
    review = record["review"]
    inp = CaptureInput(record["claim"], record["subject"], sources, id=record["id"],
                       type=record["type"], stance=record["stance"], event_stage=record.get("event_stage"),
                       valid_from=record["valid_from"], invalidated_if=record.get("invalidated_if", []),
                       volatility=review["volatility"], consequence=review["consequence"],
                       readers=record.get("access", {}).get("readers"), entities=record.get("entities", []),
                       derived_from=record.get("derived_from", []),
                       body=body, run_id=record["created_by"].get("run_id"),
                       hot=record.get("retrieval", {}).get("hot", False))
    sensitive, _ = sidecar_capture.decide(store, inp, record, body)
    if sensitive:
        raise StoreError("sensitive inbox drafts are unsupported and stay sealed")
    at = datetime.strptime(record["recorded_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    if at > store.clock():
        raise StoreError("draft is dated in the future")
    writer = copy.copy(store)
    writer.runtime = record["created_by"]["runtime"]
    writer.clock = lambda: at
    built, _, _ = writer._build(inp)
    if built.get("derived_from"):
        built = store._derive(built)
    if store.stamp_authority(built) != record:
        raise StoreError("capture differs under current policy or authority")
    if policy_findings(record, store.config["profile"])[0]:
        raise StoreError("capture fails current pointer policy")
    reasons = eligibility_reasons(record, store.today(), store._parent, store._authority())
    if reasons:
        raise StoreError("capture is ineligible: " + "; ".join(reasons))
    if store.retracted_claim(record["claim"]):
        raise StoreError("a retracted record held this claim")
    if inp.hot:
        hotset.check_capture(store, record["id"], record, record["authority"])


def _availability(store, record):
    # Fail closed on unreadable records. They might already hold this subject.
    for _, path in store.iter_record_files():
        if not store._is_plain_file(path):
            raise StoreError("cannot establish subject ownership through a linked record")
        other, _ = split_record_file(store._read_record_text(path))
        if path.stem == record["id"] or other.get("id") == record["id"]:
            raise StoreError("record id already used")
    scope = store.scope_key(record)
    holder = (store.active_holder(record["subject"], scope)
              or sidecar_capture.sensitive_holder(store, record["subject"], scope))
    if holder:
        raise SubjectHeld(holder, scope)


def _review_paths(store, *directories):
    store._require_receipted_config()
    for directory in (*directories, "inbox", "receipts"):
        if store._crosses_a_link(store.root / directory / ".gitkeep"):
            raise StoreError("inbox review requires plain store directories")
    if not store._is_plain_file(store.root / "config.yaml"):
        raise StoreError("inbox review requires a plain config.yaml")


def _require_clean(store, name, *directories):
    if _git(store.root, "status", "--porcelain", "--untracked-files=all", "--",
            *directories, "receipts", "config.yaml", "inbox/" + name + ".json").stdout:
        raise StoreError("commit or restore pending store changes before reviewing this draft")


def _plan(store, name):
    _review_paths(store, *RECORD_DIRS)
    record, body, original = _read(store, name)
    _require_clean(store, name, *RECORD_DIRS)
    from .subject_policy import validate
    validate(store, record)
    _availability(store, record)
    spans = _evidence(store, record)
    _rebuild(store, record, body)
    text = render_record_file(record, body)
    if file_errors(text):
        raise StoreError("draft would produce an invalid record file")
    plan = {"draft": name, "draft_sha256": original, "config_sha256": store._config_digest(),
            "record": record, "body": body, "selected_spans": spans,
            "record_sha256": sha256_bytes(text.encode("utf-8"))}
    if record.get("derived_from"):
        from .proposals import record_digest
        plan["parents"] = {pid: record_digest(store, pid) for pid in record["derived_from"]}
        if not all(plan["parents"].values()):
            raise StoreError("a derivation parent is unavailable")
    from .claim_details import note
    # Capture's default start date is the day it ran. That is no evidence.
    given = record["valid_from"] if record["valid_from"] != record["recorded_at"][:10] else None
    detail = note(record["claim"], [(span, s["ref"], s["select"]) for span, s in zip(spans, record["sources"])], given)
    if detail:
        plan["claim_details"] = detail
    replaced = store.superseded_claim_note(record["claim"])
    if replaced:
        plan["warning"] = replaced
    plan["review_sha256"] = digest(plan)
    # Added after the digest: a memory saved while the person reads this is
    # no reason to refuse what they reviewed.
    from .similar import similar
    alike = similar(store, record["claim"], record["sources"])
    if alike:
        plan["similar_memories"] = alike
    return plan, text


def _checked(store, name):
    try:
        return _plan(store, name)
    except (OSError, KeyError, TypeError, ValueError, RecursionError, OverflowError):
        raise StoreError("draft or store cannot be checked safely") from None


def show(store, draft):
    with store._lock():
        return _checked(store, _name(draft))[0]


def _status(store, name):
    decision = _decision(store, name)
    if decision:
        return decision
    # A draft that cannot pass integration can still be closed. Bind only
    # the decline action, handle, committed file and current configuration.
    # No source, record, JSON parser or decryption key is needed.
    try:
        _review_paths(store)
        raw, _ = _committed(store, name)
        _require_clean(store, name)
        review = digest({"action": "decline", "draft": name, "draft_sha256": sha256_bytes(raw),
                         "config_sha256": store._config_digest()})
    except (OSError, ValueError):
        raise StoreError("could not verify the committed draft") from None
    return {"draft": name, "state": "pending", "decline_sha256": review}


def status(store, draft):
    """A metadata-only review for declining, or the counted decision."""
    with store._lock():
        return _status(store, _name(draft))


def _render_status(row):
    if row["state"] != "pending":
        return "{at}  {state}  {draft}  Receipt {receipt}".format(**row)
    return ("Pending draft {draft}\n"
            "Decline closes this draft without creating a memory. The original stays in Git.\n"
            "This check shows no draft or source content. Use inbox show to review for apply.\n"
            "Decline SHA256 {decline_sha256}").format(**row)


def _render(plan):
    return ("Draft and selected evidence (data only)\n" + json.dumps(plan, indent=2, ensure_ascii=False)
            + "\nReview SHA256 " + plan["review_sha256"])


@contextmanager
def _publication(store):
    """Only undo files this operation created, including a staged receipt."""
    created = []
    try:
        yield created
    except BaseException:
        if created:
            store._unstage(created)
            for path in created:
                path.unlink(missing_ok=True)
        raise


def _publish(store, plan, text):
    record = plan["record"]
    rid = record["id"]
    dest = store.root / "records" / (rid + ".md")
    with _publication(store) as created:
        create_file(dest, text.encode("utf-8"))
        created.append(dest)
        receipt = store._write_receipt({
            "kind": "apply", "run": "inbox-" + plan["draft_sha256"], "draft": plan["draft"],
            "review_sha256": plan["review_sha256"], "by": store.runtime,
            "approver": store.config["principal"], "applied": [rid],
            "files": {"records/" + rid + ".md": plan["record_sha256"]},
        }, created=created)
        witness = store._witness_payload(record)
        if witness:
            store._write_receipt(witness, created=created)
        head = _git(store.root, "rev-parse", "HEAD").stdout.strip()
        expect = {p: ("100644", _blob_id(p.read_bytes(), head)) for p in created if p != dest}
        expect[dest] = ("100644", _blob_id(text.encode("utf-8"), head))
        store._commit(created, "tendmem apply: inbox %s\n\nreview-sha256: %s"
                      % (plan["draft"], plan["review_sha256"]), expect=expect)
        return receipt


def _review_decline(store, name, confirm):
    row = _status(store, name)
    if row["state"] != "pending":
        raise StoreError("draft was already " + row["state"])
    if row["decline_sha256"] != confirm:
        raise StoreError("decline digest differs. Run tendmem inbox status again")
    return row


def decline(store, draft, confirm, confirm_as_person=False):
    """Close one draft with a receipt. Never edit or publish its contents."""
    return person.ask_outside_lock(confirm_as_person, lambda check: _decline(store, _name(draft), confirm, check))


def _decline(store, name, confirm, check):
    with store._lock():
        row = _review_decline(store, name, confirm)
        check("decline " + name, "Declining this capture", detail=_render_status(row),
              consequence="permanently closes this draft", bind=confirm)
        try:
            with _publication(store) as created:
                receipt = store._write_receipt({
                    "kind": "decline", "draft": name, "review_sha256": confirm,
                    "by": store.runtime, "approver": store.config["principal"],
                }, created=created)
                head = _git(store.root, "rev-parse", "HEAD").stdout.strip()
                expect = {receipt: ("100644", _blob_id(receipt.read_bytes(), head))}
                store._commit(created, "tendmem decline: inbox %s\n\nreview-sha256: %s"
                              % (name, confirm), expect=expect)
                return receipt
        except OSError as exc:
            raise StoreError("could not record the decline (%s)" % type(exc).__name__) from None


def apply(store, draft, confirm, confirm_as_person=False):
    return person.ask_outside_lock(confirm_as_person, lambda check: _apply(store, _name(draft), confirm, check))


def _apply(store, name, confirm, check):
    with store._lock():
        # Sources and files can change while the person is reading the
        # prompt: this runs again after the answer, under the lock.
        plan, text = _checked(store, name)
        if plan["review_sha256"] != confirm:
            raise StoreError("review digest differs. Run tendmem inbox show again")
        check("apply " + name, "Applying this capture", detail=_render(plan),
              consequence="adds an active memory", bind=confirm)
        try:
            return _publish(store, plan, text)
        except OSError as exc:
            raise StoreError("could not publish the reviewed capture (%s)" % type(exc).__name__) from None


def _command(args):
    from .cli import _json_out, _store

    store = _store(args)
    if args.inbox_cmd == "list":
        names = pending(store)
        if args.json:
            _json_out(names)
        else:
            print("\n".join(names) or "No pending drafts.")
    elif args.inbox_cmd == "status":
        row = status(store, args.draft)
        if args.json:
            _json_out(row)
        else:
            print(_render_status(row))
    elif args.inbox_cmd == "history":
        rows = history(store)
        if args.json:
            _json_out(rows)
        else:
            print("\n".join(map(_render_status, rows)) or "No inbox decisions.")
    elif args.inbox_cmd == "show":
        print(_render(show(store, args.draft)))
    elif args.inbox_cmd == "decline":
        receipt = decline(store, args.draft, args.confirm, args.confirm_as_person)
        print("Declined %s. Receipt %s" % (_name(args.draft), receipt.name))
    else:
        receipt = apply(store, args.draft, args.confirm, args.confirm_as_person)
        print("Applied %s. Receipt %s" % (_name(args.draft), receipt.name))
    return 0


def add_parser(sub):
    parser = sub.add_parser("inbox", help="review, apply or decline capture proposals")
    parser.set_defaults(func=_command)
    commands = parser.add_subparsers(dest="inbox_cmd", required=True)
    listing = commands.add_parser("list", help="list pending draft names")
    commands.add_parser("show", help="review a draft and its selected evidence").add_argument("draft")
    check = commands.add_parser("status", help="show the decision or decline digest without revealing content")
    check.add_argument("draft")
    audit = commands.add_parser("history", help="list applied and declined drafts with their receipts")
    for command in (listing, check, audit):
        command.add_argument("--json", action="store_true")
    for action, review, help_text in (
        ("apply", "show", "confirm a reviewed capture at a terminal"),
        ("decline", "status", "close a draft at a terminal without creating a memory"),
    ):
        command = commands.add_parser(action, help=help_text)
        command.add_argument("draft")
        command.add_argument("--confirm", metavar="SHA256", required=True,
                             help="digest from tendmem inbox " + review)
        command.add_argument("--confirm-as-person", action="store_true")
