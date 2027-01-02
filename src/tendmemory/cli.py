"""The tendmem command line. Every other interface will call the same kernel."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import yaml

from . import __version__
from . import authority as auth
from . import config as cfg
from .person import PersonRequired
from .reader import MAX_BYTES, decode
from .recordfile import render_record_file
from .textsafe import SafeStream
from . import remote
from . import storelock
from .store import SOURCE_CHANGED_LABEL, SOURCE_UNREADABLE_LABEL, CaptureInput, CaptureRejected, NoRecord, NoStore, SourceInput, Store, StoreError, SubjectHeld, valid_id

EXIT_REFUSED = 1
EXIT_INELIGIBLE = 3
EXIT_PARTIAL = 3       # curate and apply: some items went through, some were refused or stale
EXIT_PERSON = 4


class _TextFile:
    """A --quote-file or --body-file argument, read when the capture runs."""

    def __init__(self, flag: str, path: str):
        self.flag, self.path = flag, path


class _SourceAction(argparse.Action):
    """--source and --external-source append a source; --quote or
    --quote-file attaches to the last one."""

    def __call__(self, parser, namespace, values, option_string=None):
        sources = getattr(namespace, "sources", None) or []
        if option_string in ("--quote", "--quote-file"):
            if not sources:
                parser.error("%s must follow a --source or --external-source" % option_string)
            if sources[-1].quote is not None:
                parser.error("each source takes one --quote or --quote-file")
            sources[-1].quote = values if option_string == "--quote" else _TextFile(option_string, values)
        elif option_string == "--select":
            if not sources:
                parser.error("--select must follow a --source")
            if sources[-1].select is not None:
                parser.error("each source takes one --select")
            sources[-1].select = _selector(parser, values)
        else:
            channel = auth.CHANNEL_EXTERNAL if option_string == "--external-source" else auth.CHANNEL_AGENT
            sources.append(SourceInput(ref=values, channel=channel))
        namespace.sources = sources


def _selector(parser, text):
    try:
        value = json.loads(text)
    except ValueError:
        parser.error('a selector is JSON, e.g. {"kind": "heading", "heading": "Status"}')
    if not isinstance(value, dict):
        parser.error("a selector is a JSON object")
    return value


def _invalidation(text: str) -> dict:
    kind, _, rest = text.partition(":")
    kind = kind.strip()
    if kind == "date_reached":
        date, _, detail = rest.strip().partition(" ")
        cond = {"kind": kind, "date": date}
        if detail.strip():
            cond["detail"] = detail.strip()
        return cond
    cond = {"kind": kind}
    if rest.strip():
        cond["detail"] = rest.strip()
    return cond


def _store(args) -> Store:
    root = args.store or os.environ.get("TENDMEM_STORE") or os.getcwd()
    store = Store(root, runtime=args.runtime)
    # The one place the live remote readers are wired (remote-readers).
    store.remote = remote.live()
    if store.config_warning:
        print("warning: " + store.config_warning, file=sys.stderr)
    return store


def cmd_init(args) -> int:
    if args.demo:
        return _init_demo(args)
    store, pending = Store.init(
        args.path or ".", profile=args.profile, import_mode=args.import_mode, scope_level=args.scope,
        scope_name=args.scope_name, principal=args.principal, writers=args.writers,
        runtime=args.runtime, source_root=args.source_root,
    )
    print("initialized %s store at %s" % (args.profile, store.root))
    print("Next, run tendmem status from the store directory. Use tendmem capture --help to add a memory.")
    for warning in getattr(store, "init_warnings", []):
        print("warning: " + warning, file=sys.stderr)
    for rid in pending:
        print("import.mode=active_labeled is pending as %s; the store stays in propose until a "
              "person runs: tendmem config confirm %s --confirm-as-person" % (rid, rid))
    return 0


def _read_text_file(arg: _TextFile, stdin_taken: list) -> str:
    """The text of a --quote-file or --body-file argument, `-` for stdin.
    The bytes are decoded as the kernel decodes a source file (reader.decode):
    strict UTF-8, at most 2 MiB, one leading byte-order mark dropped. Nothing
    else changes, line endings and a final newline included, so the text is
    exactly what the same flag given inline would carry. The file's content
    is never echoed in an error."""
    if arg.path == "-":
        if stdin_taken:
            raise ValueError("%s -: stdin is already read for %s; give the other text as a file"
                             % (arg.flag, stdin_taken[0]))
        stdin_taken.append(arg.flag)
        stream = getattr(sys.stdin, "buffer", None)
        if stream is None:
            raise ValueError("%s -: stdin cannot be read as bytes" % arg.flag)
        data = stream.read(MAX_BYTES + 1)
    else:
        try:
            with open(arg.path, "rb") as fh:
                data = fh.read(MAX_BYTES + 1)
        except OSError as exc:
            reason = exc.strerror or type(exc).__name__
            raise ValueError("%s: cannot read %s: %s" % (arg.flag, arg.path, reason)) from None
    read = decode(data)
    if not read.ok:
        raise ValueError("%s: %s" % (arg.flag, read.reason))
    return read.text


def _resolve_text_files(args) -> None:
    stdin_taken = []
    for s in args.sources or []:
        if isinstance(s.quote, _TextFile):
            s.quote = _read_text_file(s.quote, stdin_taken)
    if args.body_file is not None:
        args.body = _read_text_file(_TextFile("--body-file", args.body_file), stdin_taken)


_FIELD_FLAGS = {"claim": "--claim", "subject": "--subject", "sources": "--source or --external-source",
                "body": "--body", "body_file": "--body-file", "entity": "--entity",
                "invalidated_if": "--invalidated-if"}


def _check_capture_flags(args) -> None:
    """--claim and --subject are required unless --fields-file gives them."""
    if args.fields_file is None:
        missing = [flag for flag in ("--claim", "--subject") if getattr(args, flag[2:]) is None]
        if missing:
            args.usage_error("the following arguments are required: " + ", ".join(missing))
        return
    both = [flag for name, flag in _FIELD_FLAGS.items() if getattr(args, name) is not None]
    both += ["--pointer"] if args.pointer is not None else []
    if both:
        args.usage_error("--fields-file cannot be combined with " + ", ".join(both))


def _read_fields(args) -> None:
    """Fill the arguments from a --fields-file, so that none of its text is
    in the process list or the shell history. A refusal names a field of
    ours and never repeats what the file holds."""
    from .audit_json import loads

    def refuse(what):
        raise ValueError("--fields-file: " + what) from None

    def strings(value):
        return isinstance(value, list) and all(isinstance(x, str) for x in value)

    try:
        data = loads(_read_text_file(_TextFile("--fields-file", args.fields_file), []))
        json.dumps(data, ensure_ascii=False).encode("utf-8")    # no unpaired surrogates
    except RecursionError:
        refuse("the JSON is nested too deeply")
    except ValueError as exc:
        if str(exc).startswith("--fields-file"):
            raise
        refuse("not one valid JSON object with each field given once")
    if not isinstance(data, dict) or not set(data) <= {"claim", "subject", "sources", "body", "entities",
                                                      "invalidated_if"}:
        refuse("give one JSON object with claim, subject and sources, and optionally body, entities and "
               "invalidated_if")
    for name in ("claim", "subject"):
        if not isinstance(data.get(name), str):
            refuse("%s must be text" % name)
    if not isinstance(data.get("body", ""), str):
        refuse("body must be text")
    for name in ("entities", "invalidated_if"):
        if not strings(data.get(name, [])):
            refuse("%s must be a list of text" % name)
    if not isinstance(data.get("sources"), list) or not data["sources"]:
        refuse("sources must be a list with at least one source")
    args.sources = []
    for n, source in enumerate(data["sources"], 1):
        if (not isinstance(source, dict) or not set(source) <= {"source", "external_source", "quote", "select"}
                or ("source" in source) == ("external_source" in source)):
            refuse("source %d needs either source or external_source, and optionally quote and select" % n)
        ref = source.get("source", source.get("external_source"))
        if not isinstance(ref, str) or not isinstance(source.get("quote", ""), str):
            refuse("source %d: its path and quote must be text" % n)
        if not isinstance(source.get("select", {}), dict):
            refuse("source %d: select must be a JSON object" % n)
        args.sources.append(SourceInput(
            ref=ref, quote=source.get("quote"), select=source.get("select"),
            channel=auth.CHANNEL_EXTERNAL if "external_source" in source else auth.CHANNEL_AGENT))
    args.claim, args.subject, args.body = data["claim"], data["subject"], data.get("body")
    args.entity, args.invalidated_if = data.get("entities"), data.get("invalidated_if")


def _transcript(path, fmt=None):
    """The session transcript an adapter hands over, as kernel turns.

    `--transcript` and `--transcript-format` default to TENDMEM_TRANSCRIPT
    and TENDMEM_TRANSCRIPT_FORMAT, which an adapter's session hook sets.
    Codex's format with no path reads the rollout file of the runtime's
    CODEX_THREAD_ID; without that id a path is required. A transcript that
    was named and cannot be read or parsed refuses the capture."""
    from . import runtime_transcripts as transcripts

    if path is None:
        path = os.environ.get("TENDMEM_TRANSCRIPT") or None
    if fmt is None:
        fmt = os.environ.get("TENDMEM_TRANSCRIPT_FORMAT") or None
        if fmt not in (None, "codex") and path is None:
            # Never ignored: a lost transcript path would silently turn off
            # restatement matching.
            raise ValueError("TENDMEM_TRANSCRIPT_FORMAT is set without TENDMEM_TRANSCRIPT. Set both, or "
                             "unset both to capture without restatement matching")
    if path is None and fmt == "codex":
        thread = os.environ.get("CODEX_THREAD_ID")
        if not thread:
            raise ValueError("the codex transcript format needs CODEX_THREAD_ID, which Codex sets in its "
                             "shell, or a transcript file in --transcript or TENDMEM_TRANSCRIPT. To capture "
                             "without restatement matching, drop --transcript-format and unset "
                             "TENDMEM_TRANSCRIPT_FORMAT")
        path = transcripts.find_codex_transcript(thread)
        if path is None:
            raise ValueError("no Codex session transcript was found for this thread under %s; "
                             "to capture without restatement matching, drop --transcript-format and "
                             "unset TENDMEM_TRANSCRIPT_FORMAT" % os.path.join(transcripts.codex_home(), "sessions"))
    if path is None:
        if fmt is not None:
            raise ValueError("--transcript-format %s needs --transcript FILE" % fmt)
        return None
    if fmt is None:
        fmt = "kernel"
    if fmt not in transcripts.FORMATS:
        raise ValueError("unknown transcript format; one of %s" % ", ".join(transcripts.FORMATS))
    try:
        with open(path, encoding="utf-8") as fh:
            return transcripts.convert(fh.read(), fmt)
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError("the transcript cannot be read: %s" % type(exc).__name__) from None


def cmd_capture(args) -> int:
    from .session import require_capture_on

    _check_capture_flags(args)
    store = _store(args)
    # Check before consuming stdin, body, quote or transcript files.
    require_capture_on(store)
    if args.fields_file is not None:
        _read_fields(args)
    _resolve_text_files(args)
    transcript = _transcript(args.transcript, args.transcript_format)
    inp = CaptureInput(
        claim=args.claim, subject=args.subject, sources=args.sources or [], id=args.id,
        mode=args.mode, status=args.status, type=args.type, stance=args.stance,
        event_stage=args.event_stage, valid_from=args.valid_from,
        invalidated_if=[_invalidation(t) for t in args.invalidated_if or []],
        volatility=args.volatility, consequence=args.consequence,
        readers=args.reader, entities=args.entity or [], derived_from=args.derived_from or [],
        sensitive=args.sensitive,
        body=args.body or "", run_id=args.run_id, pointer=_pointer(args), transcript=transcript,
        hot=bool(getattr(args, "hot", False)),
    )
    return _save_capture(store, inp)


# The capture flag for each record field a refusal can call missing.
_CAPTURE_FLAGS = {
    "invalidated_if": 'say when the claim stops holding, for example --invalidated-if "%s"',
    "access": "name who may read it with --reader NAME",
    "event_stage": "add --event-stage considered, planned, done or cancelled",
}


def _save_capture(store, inp, **kwargs):
    from .schema import missing_fields

    try:
        result = store.capture(inp, **kwargs)
    except SubjectHeld as exc:
        print(str(exc), file=sys.stderr)
        print(exc.existing_id)
        return EXIT_REFUSED
    except CaptureRejected as exc:
        missing = missing_fields(str(exc))
        hints = [hint for field, hint in _CAPTURE_FLAGS.items() if field in missing]
        if not hints:
            raise
        # Only a source with a selector is compared again.
        example = ("source_changed:The cited span changes." if any(s.select for s in inp.sources)
                   else "event:The make target is renamed.")
        hints = [hint.replace("%s", example) for hint in hints]
        raise CaptureRejected("%s. To fix it, %s" % (exc, "; ".join(hints))) from None
    for w in result.warnings:
        print("warning: " + w, file=sys.stderr)
    where = "inbox proposal" if result.inbox else "record"
    print("captured %s %s" % (where, result.id))
    if result.inbox:
        print("From the store directory, review the draft with tendmem inbox show %s" % result.path.stem)
    return 0


def _pointer(args):
    if args.pointer is None:
        if args.pointer_select or args.read_before or args.if_unreadable:
            raise ValueError("--pointer-select, --read-before and --if-unreadable need --pointer")
        if args.mode == "pointer":
            raise ValueError("--mode pointer needs --pointer REF and --pointer-select JSON")
        return None
    if args.mode != "pointer":
        raise ValueError("--pointer needs --mode pointer")
    if not args.pointer_select:
        raise ValueError("--pointer needs --pointer-select")
    pointer = {"ref": args.pointer, "select": args.pointer_select}
    if args.read_before:
        pointer["read_before"] = args.read_before
    if args.if_unreadable:
        pointer["if_unreadable"] = args.if_unreadable
    if args.pointer_note:
        pointer["read"] = args.pointer_note
    return pointer


def _json_out(data) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def cmd_recall(args) -> int:
    from .recall import recall, recall_many, render_result

    store = _store(args)
    if args.batch:
        if args.hot or args.query or not args.json:
            raise StoreError("--batch needs --json and a list of queries on stdin. Omit --hot and positional words")
        try:
            queries = json.loads(_read_text_file(_TextFile("--batch", "-"), []))
        except (ValueError, RecursionError, OSError):
            raise StoreError("expected a UTF-8 JSON list of queries on stdin, up to 2 MiB") from None
        results = recall_many(store, queries, resolve_pointers=args.resolve, fresh=args.fresh,
                              token_budget=args.budget, read_budget=args.read_budget,
                              subject=args.subject, match=args.match, path=args.path)
        _json_out([r.as_json() for r in results])
        return 0
    if args.hot:
        if args.fresh:
            raise StoreError("--fresh cannot be combined with --hot")
        if args.subject is not None or args.path is not None or args.match != "any":
            raise StoreError("--hot cannot be combined with subject, path or match filters")
        return _hot(store, args)
    result = recall(store, " ".join(args.query), resolve_pointers=args.resolve, fresh=args.fresh,
                    token_budget=args.budget, read_budget=args.read_budget,
                    subject=args.subject, match=args.match, path=args.path)
    if args.json:
        _json_out(result.as_json())
    else:
        sys.stdout.write(render_result(result))
    return 0


_FIND_ID = ("This needs a record ID. tendmem recall WORDS shows each current one in brackets, and "
            "tendmem history --believed-at DATE lists those the store held on a day")


def cmd_why(args) -> int:
    from .history import render_why, why

    store = _store(args)
    try:
        result = why(store, args.id)
    except NoRecord as exc:
        raise StoreError("%s. %s" % (exc, _FIND_ID)) from None
    if args.json:
        _json_out(result)
    else:
        sys.stdout.write(render_why(result))
    return 0


def cmd_turns(args) -> int:
    from .turns import find_turns, render_turns

    result = find_turns(_store(args), args.session, args.transcript, fmt=args.transcript_format,
                        query=args.query, first=args.first, last=args.last, role=args.role,
                        limit=args.limit, list_only=args.list)
    if args.json:
        _json_out(result)
    else:
        sys.stdout.write(render_turns(result))
    return 0


def cmd_history(args) -> int:
    from .history import history, render_history

    store = _store(args)
    try:
        result = history(store, args.id, args.valid_at, args.believed_at)
    except NoRecord as exc:
        raise StoreError("%s. %s. --valid-at DATE lists what was true on a day instead"
                         % (exc, _FIND_ID)) from None
    if args.json:
        _json_out(result)
    else:
        sys.stdout.write(render_history(result))
    return 0


def cmd_check(args) -> int:
    from .checking import check_all, check_since

    store = _store(args)
    if args.since:
        report = check_since(store, args.since, args.repo)
        if args.json:
            _json_out(report.as_json())
        else:
            for a in report.affected:
                print("%s: %s" % (a.id, a.state))
            for u in report.unreadable:
                print("unreadable: %s at %s: %s" % (u["id"], u["end"], u["reason"]))
            print("check --since %s: %d records with a changed span, %d candidates"
                  % (args.since, len(report.affected), report.candidates))
        if not report.wrote_checks:
            print("note: the last-check results were not written, because this is not the "
                  "source_root config.yaml names", file=sys.stderr)
        return 0
    result = check_all(store, args.repo, remote_sources=args.remote)
    if args.json:
        _json_out({rid: st.as_json() for rid, st in sorted(result.states.items())})
    else:
        from . import checks, selectors
        for rid, st in sorted(result.states.items()):
            print("%s: %s" % (rid, st.state))
            if any(source.reason == selectors.LEGACY_TYPE for source in st.sources):
                print("  Legacy value type unknown. Inspect with tendmem bind-json %s" % rid)
            elif st.state == checks.UNVERIFIABLE:
                print("  Inspect the source details with tendmem check --json")
        print("check: %d records" % len(result.states))
    if not result.wrote_checks:
        print("note: the last-check results were not written, because this is not the "
              "source_root config.yaml names", file=sys.stderr)
    return 0


def cmd_impact(args) -> int:
    from .checking import EXIT_AFFECTED, EXIT_CONFIG, EXIT_NONE, diff_spans

    try:
        store = _store(args)
        report = diff_spans(store, args.base, "HEAD", args.repo)
    except (StoreError, cfg.ConfigError, ValueError) as exc:
        print("configuration error: %s" % exc, file=sys.stderr)
        return EXIT_CONFIG
    data = report.as_json(ci=args.ci)
    if args.format == "json":
        _json_out(data)
    elif args.format == "markdown":
        print("### Memory impact\n")
        print("%d records with a changed span, %d could not be read.\n"
              % (data["counts"]["affected"], data["counts"]["unreadable"]))
        if data["affected"]:
            print("| Record | Read state |\n|---|---|")
            for a in data["affected"]:
                print("| `%s` | %s |" % (a["id"], a["state"]))
        for u in data["unreadable"]:
            print("- could not read a source of `%s` at %s" % (u["id"], u["end"]))
    else:
        for a in data["affected"]:
            print("%s: %s" % (a["id"], a["state"]))
            for s in a.get("sources", []):
                print("  %s: %s at base, %s at head" % (s["ref"], s["base"], s["head"]))
        for u in data["unreadable"]:
            print("unreadable: %s at %s" % (u["id"], u["end"]))
        print("impact: %d affected, %d candidates, %d unreadable"
              % (data["counts"]["affected"], data["counts"]["candidates"], data["counts"]["unreadable"]))
    # Every affected record counts: matching an affected record to an
    # accepted proposal is not built in this version (IMPLEMENTATION, Slice C
    # gaps).
    return EXIT_AFFECTED if report.affected else EXIT_NONE


def cmd_renew(args) -> int:
    store = _store(args)
    if args.until:
        if len(args.ids) != 1:
            print("a person renews one record at a time: name one id with --until", file=sys.stderr)
            return EXIT_REFUSED
        store.renew_by_person(args.ids[0], args.until, args.confirm_as_person)
        print("renewed %s until %s" % (args.ids[0], args.until))
        return 0
    result = store.renew(args.ids or None)
    for rid in result["renewed"]:
        print("renewed %s" % rid)
    for rid, reason in result["kept"]:
        print("kept %s: %s" % (rid, reason))
    print("renew: %d renewed, %d kept" % (len(result["renewed"]), len(result["kept"])))
    return 0


def cmd_recite(args) -> int:
    try:
        selector = json.loads(args.select)
    except ValueError:
        print("--select must be JSON", file=sys.stderr)
        return EXIT_REFUSED
    result = _store(args).recite(args.id, args.source, selector)
    print("re-cited %s: %s now cites a narrower span (sha256 %s)" % (result["id"], result["ref"], result["sha256"][:12]))
    return 0


def cmd_get(args) -> int:
    store = _store(args)
    if args.frame or args.resolve or args.fresh:
        from .sdk import lookup

        checked = lookup(store, args.id, resolve=args.resolve, fresh=args.fresh)
        if args.json:
            _json_out({"requested": checked.requested, "entry": checked.entry,
                       "reasons": checked.reasons, "frame": checked.render()})
        elif checked.entry is None:
            print("no content: " + "; ".join(checked.reasons), file=sys.stderr)
        else:
            sys.stdout.write(checked.render())
        return EXIT_INELIGIBLE if checked.entry is None else 0
    result = store.get(args.id)
    shown = args.id if valid_id(args.id) else "the requested id"
    if result.record is None:
        print("no content for %s: %s" % (shown, "; ".join(result.reasons)), file=sys.stderr)
        return EXIT_INELIGIBLE
    if result.id != args.id:
        print("%s is not current; showing its eligible successor %s" % (shown, result.id), file=sys.stderr)
    # The effective class is the one shown as authority; a stored class
    # above it appears only as a secondary label (choice 68).
    stored = result.record.get("authority")
    shown_record = dict(result.record, authority=result.authority or stored)
    shown_record["sources"] = _effective_sources(store, result.record, text=not args.json)
    if args.json:
        print(json.dumps({"id": result.id, "labels": result.labels, "authority": result.authority,
                          "stored_authority": stored, "record": shown_record, "body": result.body},
                         indent=2, ensure_ascii=False))
    else:
        note = [x for x in result.labels if x in (SOURCE_CHANGED_LABEL % stored, SOURCE_UNREADABLE_LABEL % stored)]
        if result.authority and stored != result.authority:
            shown_record["authority"] = "%s (%s)" % (result.authority, note[0] if note else "stored %s" % stored)
        others = [x for x in result.labels if x not in note]
        if others:
            sys.stdout.write("[labels: %s]\n" % ", ".join(others))
        sys.stdout.write(render_record_file(shown_record, result.body))
    return 0


def _effective_sources(store, record, text):
    """The record's sources with each class as a read finds it now; a stored
    class above that is kept only as stored_authority (choice 68)."""
    from . import authority as auth

    sources = record.get("sources")
    if not isinstance(sources, list):
        return sources
    live = auth.source_classes(record, store._authority())
    out = []
    for i, s in enumerate(sources):
        cls = s.get("authority") if isinstance(s, dict) else None
        if isinstance(s, dict) and i < len(live) and cls in auth.RANK and auth.RANK[cls] > auth.RANK[live[i]]:
            if text:
                s = dict(s, authority="%s (stored %s)" % (live[i], cls))
            else:
                s = dict(s, authority=live[i], stored_authority=cls)
        out.append(s)
    return out


def cmd_registry(args) -> int:
    store = _store(args)
    if args.registry_cmd == "approve":
        return _print_change(store.registry_approve())
    state = store.registry()
    on = bool(store.config["modules"].get("authority") and store.config["modules"].get("source-registry"))
    if args.json:
        _json_out({"module_on": on, "present": state.present, "approved": state.approved,
                   "digest": state.digest, "approved_digest": state.approved_digest,
                   "problems": list(state.problems),
                   "entries": [{"subject_prefix": e.subject_prefix, "ref": e.ref, "select": e.select,
                                "structured": list(e.structured), "reader": e.reader, "inert": e.inert}
                               for e in state.entries]})
        return 0
    if not on:
        print("the source-registry module is off; nothing is a system of record")
    print(state.describe())
    for e in state.entries:
        print("- %s -> %s%s, structured: %s%s" % (
            e.subject_prefix, e.ref, " " + json.dumps(e.select, sort_keys=True) if e.select else "",
            ", ".join(e.structured) or "none", " (inert: %s)" % e.inert if e.inert else ""))
    return 0


def cmd_attest(args) -> int:
    store = _store(args)
    preview = store.attest_preview(args.id)
    print("Claim: %s" % preview["claim"])
    for q in preview["quotes"]:
        print("Quote from %s: %s" % (q["ref"], q["quote"]))
    result = store.attest(args.id, args.confirm_as_person)
    print("attested %s: %d session %s attested%s" % (
        result["id"], result["statements"], "quote" if result["statements"] == 1 else "quotes",
        ", claim confirmed" if result["confirmed"] else ""))
    return 0


def cmd_erase(args) -> int:
    result = _store(args).erase(args.id, confirm_as_person=args.confirm_as_person,
                                block_recapture=args.block_recapture, key_unverified=args.key_unverified)
    names = "%s%s" % (result.id, " and %s" % ", ".join(result.cascade) if result.cascade else "")
    if result.local_cleanup:
        # Already erased in git; only this machine's copy was removed.
        print("%s was already erased in git; removed this machine's copy (no commit)" % names)
        for tid, outcome in sorted(result.key_status.items()):
            print("  %s: key %s" % (tid, {"destroyed": "destroyed here and checked",
                                         "unverified": "not found here",
                                         "not_present_here": "not on this machine"}[outcome]))
    elif result.verified:
        print("erased %s" % names)
    else:
        # A plain "erased" only when every key was destroyed and checked here.
        print("marked %s erased in git; not every key was found and removed on this machine" % names)
    for warning in result.warnings:
        print("warning: " + warning)
    if result.receipt is not None:
        print("receipt: %s" % result.receipt.name)
    print("not reached by this erase:")
    for item in result.residue:
        print("  - " + item)
    return 0


def cmd_scrub(args) -> int:
    result = _store(args).scrub(args.ids, confirm_as_person=args.confirm_as_person,
                                rewrite_history=args.rewrite_history)
    print("scrubbed %d paths from every commit; %d commits rewritten" % (len(result.paths), result.rewritten))
    print("receipt: %s" % result.receipt.name)
    from .scrub import BEFORE_PUSH

    print("nothing was pushed. Each remote still holds the old history:")
    for remote in result.remotes:
        print("  - %s (%s): %s" % (remote["name"], remote["outcome"], remote["needs"]))
    for sentence in BEFORE_PUSH:
        print(sentence)
    print("not reached:")
    for item in result.residue:
        print("  - " + item)
    return 0


def cmd_remote(args) -> int:
    from . import remotes

    store = _store(args)
    if args.action == "add":
        remotes.add(store, args.name, args.url)
        print("added remote %s and recorded it in remotes.jsonl" % args.name)
        problem = remotes.private_problem(store)
        if problem:
            print("warning: " + problem, file=sys.stderr)
    elif args.action == "remove":
        note = remotes.remove(store, args.name)
        print("removed remote %s; %s" % (remotes.sanitize_name(args.name), note))
    else:
        for entry in remotes.ledger_state(store):
            print("%s %s added %s%s" % (entry["name"], entry["url"], entry["added_at"],
                                        ", removed %s" % entry["removed_at"] if entry["removed_at"] else ""))
    return 0


def _print_report(report, name) -> int:
    for e in report.errors:
        print("error: " + e)
    for w in report.warnings:
        print("warning: " + w)
    for i in report.info:
        print(i)
    print("%s: %d errors, %d warnings" % (name, len(report.errors), len(report.warnings)))
    return 1 if report.errors else 0


def cmd_lint(args) -> int:
    store = _store(args)
    report = store.lint()
    if store.config["modules"].get("context-drift"):
        from .drift_cli import lint_lines

        report.warnings.extend(lint_lines(store))
    return _print_report(report, "lint")


def cmd_doctor(args) -> int:
    if args.support:
        from .support import report

        summary = report(args.store)
        print(json.dumps(summary, indent=2))
        return int(summary["result"] != "basic_checks_passed")
    return _print_report(_store(args).doctor(), "doctor")


def _init_demo(args) -> int:
    from . import demo

    if (args.profile != "standard" or args.import_mode != "propose" or args.scope != "private"
            or args.scope_name or args.principal != "owner" or args.writers != "one" or args.source_root):
        print("refused: --demo builds its own stores and takes no other init option", file=sys.stderr)
        return EXIT_REFUSED
    _, _, text = demo.run(args.path)
    sys.stdout.write(text)
    return 0


def cmd_mcp(args) -> int:
    from .mcp import serve

    args.runtime = args.runtime or os.environ.get("TENDMEM_RUNTIME") or "mcp"
    try:
        serve(_store(args), sys.stdin.buffer, sys.stdout, allow_requests=args.allow_requests)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    return 0


def cmd_ui(args) -> int:
    from . import demo, ui

    if not 0 <= args.port <= 65535:
        raise ValueError("port must be between 0 and 65535")
    if args.demo:
        if args.store:
            raise ValueError("choose either --store or ui --demo")
        with demo.preview() as store:
            return ui.serve(store, args.port, approve=args.approve)
    store = Store(args.store or os.environ.get("TENDMEM_STORE") or os.getcwd(), runtime=args.runtime)
    if store.config_warning:
        print("warning: " + store.config_warning, file=sys.stderr)
    if not store.config["modules"].get("ui"):
        raise StoreError("ui is off. Enable it with tendmem config set modules.ui true")
    return ui.serve(store, args.port, approve=args.approve)


def cmd_adapter(args) -> int:
    from . import adapters

    if args.adapter_cmd == "session-start":
        return adapters.session_start(_store(args))
    if args.adapter_cmd == "claude-code-start":
        return adapters.claude_code_start(_store, args)
    if args.adapter_cmd == "claude-code-question":
        return adapters.claude_code_question(_store, args)
    raise AssertionError(args.adapter_cmd)


def _hot(store, args) -> int:
    from . import hotset

    if args.query:
        print("recall --hot takes no query", file=sys.stderr)
        return EXIT_REFUSED
    load = hotset.load(store)
    if not load.ok:
        print("refused: %s" % load.reason, file=sys.stderr)
        return EXIT_REFUSED
    if args.json:
        _json_out({"hot_set": load.text, "regenerated": load.regenerated})
    else:
        sys.stdout.write(load.text)
    return 0


def cmd_session(args) -> int:
    from . import session

    store = _store(args)
    if args.session_cmd == "capture-off":
        data = session.turn_off(store)
        who = data["session"] or "this session (the runtime gives no session id)"
        print("capture is off for %s; it reads and recalls, and capture writes nothing. It holds "
              "until a person deletes %s" % (who, session.marker_path(store)))
        return 0
    reason = session.capture_off_reason(store)
    print("capture: off (%s)" % reason if reason else "capture: on")
    return 0


def cmd_sample(args) -> int:
    from . import sample as smp
    from .recall import inline

    store = _store(args)
    drawn = smp.sample(store, args.n, seed=args.seed)
    if args.json:
        _json_out(drawn)
        return 0
    for e in drawn:
        head = [e["id"], e["class"], "recorded %s" % (e["recorded_at"] or "unknown")]
        if e["mode"] == "pointer":
            head.append("pointer; the claim is a label")
        head += e["labels"]
        print("[%s]" % " | ".join(inline(h) for h in head))
        print("  " + inline(" ".join(str(e["claim"] or "").split())))
    print("sample: %d of %d eligible records, weighted toward low-class and recent ones"
          % (len(drawn), smp.total(store)))
    return 0


def _print_change(result) -> int:
    for n in result.get("notes", []):
        print(n)
    if result["status"] == "pending":
        print("pending, needs a person: %s" % "; ".join(result["reasons"]))
        print("request %s. A person confirms it with: tendmem config confirm %s --confirm-as-person"
              % (result["request_id"], result["request_id"]))
    else:
        print(result["status"])
    return 0


def cmd_config(args) -> int:
    store = _store(args)
    if args.config_cmd == "get":
        value = cfg.get_key(store.config, args.key) if args.key else cfg.effective(store.config)
        if isinstance(value, (dict, list)):
            sys.stdout.write(yaml.safe_dump(value, sort_keys=False))
        else:
            print(value)
        if not args.key:
            for req in store.config.get("pending", []):
                print("# pending %s: %s=%s" % (req["id"], req["key"], req["value"]))
        return 0
    if args.config_cmd == "set":
        change = store.config_change(args.key, args.value)
        code = _print_change(change)
        if args.key == cfg.CHAT_KEY and change["status"] == "pending":
            from .review_chat import ASK, TURN_ON

            print("Or, in Claude Code with Tend's hooks, the person can confirm with a click. " + ASK % TURN_ON)
        return code
    if args.config_cmd == "profile":
        return _print_change(store.config_change("profile", args.name))
    if args.config_cmd == "confirm":
        if args.accept_hand_edit:
            store.accept_hand_edit(args.confirm_as_person)
            print("accepted the hand-edited config.yaml")
            return 0
        if not args.request_id:
            print("name a pending request id, or pass --accept-hand-edit", file=sys.stderr)
            return EXIT_REFUSED
        result = store.config_confirm(args.request_id, args.confirm_as_person)
        for n in result.get("notes", []):
            print(n)
        print("confirmed %s" % args.request_id)
        return 0
    raise AssertionError(args.config_cmd)


def cmd_curate(args) -> int:
    from . import curate as cur

    store = _store(args)
    if args.plan and (args.conflict_gone or args.plan_id):
        raise StoreError("request a plan separately from reporting a conflict")
    if args.plan:
        _json_out(cur.plan(store, args.curator, budget_tokens=args.budget, confirm_as_person=args.confirm_as_person))
        return 0
    proposals = None
    if args.proposals:
        try:
            raw = sys.stdin.buffer.read() if args.proposals == "-" else Path(args.proposals).read_bytes()
            proposals = json.loads(raw.decode("utf-8"))
            if not isinstance(proposals, list):
                raise ValueError
        except (OSError, ValueError, RecursionError):
            raise StoreError("--proposals needs a readable UTF-8 JSON list of proposals") from None
    result = cur.curate(store, args.curator, proposals=proposals, model=args.model, budget_tokens=args.budget,
                        confirm_as_person=args.confirm_as_person, conflict_gone=args.conflict_gone,
                        plan_id=args.plan_id)
    pending = [r for r in result.rechecks if r["outcome"] == "pending"]
    counts = {"kept": len(result.items), "refused": len(result.rejected), "stale": 0,
              "rechecks_pending": len(pending)}
    code = _status(len(result.items) + len(result.rechecks) - len(pending), len(result.rejected) + len(pending))
    if args.json:
        _json_out({"run": result.run, "items": result.items, "rejected": result.rejected,
                   "renewable": result.renewable, "not_reached": result.not_reached,
                   "rechecks": result.rechecks, "counts": counts})
        return code
    print("run %s: %d proposals, %d rejected by the gate" % (result.run, len(result.items), len(result.rejected)))
    for item in result.items:
        print("  %s %s %s" % (item["id"], item["action"], item["target"]))
    if result.renewable:
        print("unchanged on re-read, renew with `tendmem renew`: %s" % ", ".join(result.renewable))
    if result.not_reached:
        print("not reached in this pass: %d records" % len(result.not_reached))
    for r in result.rechecks:
        print("recheck %s: %s" % (r["flag"], r["outcome"]))
    print("review it with `tendmem review %s`" % result.run)
    return code


def _status(through: int, problems: int) -> int:
    """0 when nothing was refused or stale; EXIT_PARTIAL when some items went
    through and some did not; EXIT_REFUSED when none went through."""
    if not problems:
        return 0
    return EXIT_PARTIAL if through else EXIT_REFUSED


def _statements(values) -> dict:
    out = {}
    for v in values or []:
        iid, sep, text = v.partition("=")
        if not sep:
            raise ValueError("--statement is ITEM=TEXT")
        out[iid.strip()] = text
    return out


def _resolutions(values) -> dict:
    out = {}
    for v in values or []:
        iid, sep, how = v.partition("=")
        if not sep:
            raise ValueError("--resolve is ITEM=HOW, HOW one of original, retract:never_true, retract:withdrawn, "
                             "confirm or supersede, optionally @ID")
        out[iid.strip()] = how.strip()
    return out


def cmd_review(args) -> int:
    from . import review

    if args.queue:
        from . import review_queue
        if (args.batch or args.chat or args.run is not None or args.outcomes or args.follow_up is not None or args.accept or args.reject
                or args.acknowledge or args.resolve or args.statement or args.successor or args.confirm_successor
                or args.confirm_as_person or args.format not in ("text", "json")):
            raise StoreError("use review --queue without a run or decision options. Use text or json")
        data = review_queue.overview(_store(args))
        if args.format == "json":
            _json_out(data)
        else:
            print(review_queue.render(data))
        return EXIT_PARTIAL if data["partial"] else 0
    if args.batch or args.chat:
        from . import review_batch, review_chat
        if (args.batch and args.chat or args.run is not None or args.outcomes or args.follow_up is not None
                or args.batch and (args.accept or args.reject) or args.acknowledge or args.resolve or args.statement or args.successor or args.confirm_successor
                or args.confirm_as_person or args.format != "text"):
            raise StoreError("use review --batch on its own, and review --chat with only --accept and --reject")
        if args.chat:
            sid = os.environ.get("TENDMEM_SESSION") or os.environ.get("CLAUDE_CODE_SESSION_ID")
            try:
                out = review_chat.show(_store(args), sid, args.accept, args.reject)
            except review_chat.NotRecorded as exc:
                raise StoreError(str(exc)) from None
        else:
            out = review_batch.run(_store(args))
        return _status(out.through, out.problems) or (EXIT_PARTIAL if out.partial else 0)
    if args.run is None:
        raise StoreError("supply a review run ID, or use tendmem review --queue or tendmem review --batch")
    store = _store(args)
    if args.outcomes or args.follow_up is not None:
        from . import follow_up
        if (args.accept or args.reject or args.acknowledge or args.resolve or args.statement or args.successor
                or args.confirm_successor or args.format not in ("text", "json")
                or args.outcomes and (args.follow_up is not None or args.confirm_as_person)):
            raise StoreError("inspect --outcomes separately from decisions or follow-up. Use text or json")
        if args.outcomes:
            data = follow_up.outcomes(store, args.run)
            if args.format == "json":
                _json_out(data)
            else:
                print(follow_up.render(data))
        else:
            result = follow_up.request(store, args.run, args.follow_up, args.confirm_as_person)
            if args.format == "json":
                _json_out({"run": result.run, "item": result.items[0]["id"]})
            else:
                print("Created a fresh flag. Inspect it with tendmem review " + result.run)
        return 0
    if args.format == "html":
        if (args.accept or args.reject or args.acknowledge or args.resolve or args.statement or
                args.successor or args.confirm_successor or args.confirm_as_person):
            raise StoreError("HTML review is read-only. Run review separately to record a decision.")
        from .review_html import render

        sys.stdout.write(render(store, args.run))
        return 0
    if args.accept or args.reject or args.acknowledge or args.resolve:
        out = review.decide(store, args.run, accept=args.accept, reject=args.reject, acknowledge=args.acknowledge,
                            resolve=_resolutions(args.resolve), statements=_statements(args.statement),
                            successors=_statements(args.successor), confirm_as_person=args.confirm_as_person,
                            confirm_successors=args.confirm_successor)
        print("recorded review %d of run %s" % (out["seq"], args.run))
        print("review-sha256 %s" % out["review_sha256"])
        if out.get("report"):
            print("Accepted the conflict report. No record changes to apply.")
        else:
            print("apply it with `tendmem apply %s --confirm %s`" % (args.run, out["review_sha256"]))
        return 0
    if args.statement or args.successor or args.confirm_successor:
        print("refused: --statement, --successor and --confirm-successor go with --accept or --resolve",
              file=sys.stderr)
        return EXIT_REFUSED
    shown = review.show(store, args.run, fmt=args.format)
    if args.format == "json":
        _json_out(shown)
    else:
        sys.stdout.write(shown)
    return 0


def cmd_apply(args) -> int:
    from . import review

    store = _store(args)
    result = review.apply(store, args.run, args.confirm)
    code = _status(len(result.applied), len(result.stale) + len(result.refused))
    if args.json:
        _json_out({"run": result.run, "applied": result.applied, "stale": result.stale, "refused": result.refused,
                   "counts": {"applied": len(result.applied), "refused": len(result.refused),
                              "stale": len(result.stale)}})
        return code
    for iid in result.applied:
        print("applied %s" % iid)
    for s in result.stale:
        print("stale %s: a record or span changed since review; inspect review --queue for the next decision" % s["id"])
    for r in result.refused:
        print("refused %s: %s" % (r["id"], "; ".join(r["reasons"])))
    print("apply: %d applied, %d stale, %d refused" % (len(result.applied), len(result.stale), len(result.refused)))
    return code


def cmd_retract(args) -> int:
    from . import curate as cur

    store = _store(args)
    evidence = [{"ref": ref, "select": sel} if sel is not None else {"ref": ref}
                for ref, sel in (args.evidence or [])]
    result = cur.retract(store, args.id, "withdrawn" if args.withdrawn else "never_true",
                         reason=args.reason, evidence=evidence)
    item = result.items[0]
    print("run %s: %s %s for %s" % (result.run, item["id"], item["action"], args.id))
    print("nothing is retracted until a person reviews it (`tendmem review %s`) and it is applied" % result.run)
    print("to decide several at once, a person can run `tendmem review --batch` in a terminal")
    return 0


def cmd_budget(args) -> int:
    from .curate import flag_only, reset_flag_only

    store = _store(args)
    b = cfg.curation(store.config)
    if args.reset_flag_only:
        if args.usage or args.json or args.intervals:
            raise StoreError("reset flag-only mode separately from budget reports")
        reset_flag_only(store, args.confirm_as_person)
        print("Reset flag-only mode and the acceptance window.")
        return 0
    if args.confirm_as_person:
        raise StoreError("--confirm-as-person requires --reset-flag-only")
    if args.intervals:
        from .intervals import render, suggest

        if args.usage:
            raise StoreError("run --intervals separately from --usage")
        report = suggest(store)
        if args.json:
            _json_out(report)
        else:
            print(render(report))
        return 0
    if args.usage:
        from .ledger import render_usage, usage

        report = usage(store)
        if args.json:
            _json_out(report)
            return 0
        print(render_usage(report))
        return 0
    if args.json:
        _json_out({"budget": b, "curators": cfg.curators(store.config),
                   "accept_floor": cfg.accept_floor(store.config), "flag_only": flag_only(store, "rot")})
        return 0
    if cfg.accept_floor(store.config):
        print("rot acceptance floor %g, flag-only mode %s" %
              (cfg.accept_floor(store.config), "on" if flag_only(store, "rot") else "off"))
    print("per pass: records %d, source reads %d, proposals %d, tokens %d"
          % (b["records"], b["source_reads"], b["proposals"], b["tokens"]))
    return 0


class _EvidenceAction(argparse.Action):
    """--evidence REF, optionally followed by --select JSON for it."""

    def __call__(self, parser, namespace, values, option_string=None):
        items = getattr(namespace, "evidence", None) or []
        if option_string == "--select":
            if not items or items[-1][1] is not None:
                parser.error("--select must follow an --evidence, once")
            items[-1] = (items[-1][0], _selector(parser, values))
        else:
            items.append((values, None))
        namespace.evidence = items


def cmd_export(args) -> int:
    store = _store(args)
    data = store.export()
    if args.out:
        from .recordfile import create_file

        try:
            # Written whole or not at all, and never over an existing file.
            create_file(args.out, data)
        except FileExistsError:
            raise StoreError("%s already exists; export never overwrites a file" % args.out) from None
        print("exported %s to %s" % (store.root, args.out), file=sys.stderr)
    else:
        sys.stdout.flush()
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    return 0


def cmd_restore(args) -> int:
    store = _store(args)
    if args.preview:
        if args.expect is not None or args.confirm_as_person:
            raise StoreError("run --preview separately from --expect or --confirm-as-person")
        from .restore import render_preview
        report = store.preview_restore(args.bundle)
        if args.json:
            _json_out(report)
        else:
            print(render_preview(report))
        return 0
    if args.json:
        raise StoreError("use --json with --preview")
    # Restore is tier 3 (DESIGN section 5): a person, shown the scopes
    # involved, types the confirmation.
    result = store.restore(args.bundle, confirm_as_person=args.confirm_as_person, expect=args.expect)
    print("restored %d records in one commit %s" % (len(result.restored), result.commit[:12]))
    print("checked against the bundle's evidence (basis: export): %d" % len(result.checked))
    if result.not_checked:
        print("not checked, no digest restore can recompute: %s" % ", ".join(result.not_checked))
    if result.sensitive_unchecked:
        print("sensitive stubs, basis: unchecked: %s" % ", ".join(result.sensitive_unchecked))
    if result.below_profile:
        print("below the %s profile: %s" % (store.config["profile"], ", ".join(result.below_profile)))
    if result.inert_confirmations:
        print("confirmations held in the restore receipt, not in the records, until a person "
              "confirms each one here (tendmem restore-confirm ID): %s"
              % ", ".join(result.inert_confirmations))
    for rid, reasons in sorted(result.withheld().items()):
        print("withheld at read now: %s: %s" % (rid, "; ".join(reasons)))
    return 0


def cmd_restore_recover(args) -> int:
    store = _store(args)
    result = store.restore_recover(args.confirm_as_person)
    print("recovered the unfinished restore: removed %d files it had created" % len(result.removed))
    for rel in result.left_staged:
        print("left staged, since the index holds other content than the restore wrote: %s" % rel)
    return 0


def cmd_restore_confirm(args) -> int:
    store = _store(args)
    store.confirm_restored(args.id, args.confirm_as_person)
    print("confirmed the restored confirmation on %s" % args.id)
    return 0


def cmd_migrate(args) -> int:
    from . import migrate as mg

    store = _store(args)
    if args.migrate_cmd is None:
        st = mg.status(store)
        print("store: spec %s" % st["store"])
        print("this tool: spec %s (knows %s)" % (st["tool"], ", ".join(st["known"])))
        if st["problem"]:
            print("refused: %s" % st["problem"], file=sys.stderr)
            return EXIT_REFUSED
        return 0
    if args.migrate_cmd == "plan":
        result = mg.plan(store, args.to)
        counts = [sum(1 for i in result["items"] if i["action"] == a) for a in (mg.RECORD_ACTION, mg.INBOX_ACTION)]
        print("planned a migration from spec %s to spec %s: %d records and %d inbox drafts, none changed"
              % (result["from"], result["to"], counts[0], counts[1]))
        print("run %s" % result["run"])
        print("batch digest %s" % result["batch_sha256"])
        print("review it with `tendmem migrate show %s`; a person applies it with `tendmem migrate apply %s "
              "--confirm <batch digest> --confirm-as-person`" % (result["run"], result["run"]))
        return 0
    if args.migrate_cmd == "show":
        sys.stdout.write(mg.show(store, args.run))
        return 0
    if args.migrate_cmd == "apply":
        result = mg.apply(store, args.run, args.confirm, confirm_as_person=args.confirm_as_person)
        print("migrated the store from spec %s to spec %s (run %s)" % (result["from"], result["to"], result["run"]))
        return 0
    raise AssertionError(args.migrate_cmd)


def _json_arg(text):
    try:
        value = json.loads(text)
    except ValueError:
        raise argparse.ArgumentTypeError("not JSON") from None
    if not isinstance(value, dict):
        raise argparse.ArgumentTypeError("a selector is a JSON object")
    return value


def _add_globals(p) -> None:
    p.add_argument("--store", help="store directory (default: $TENDMEM_STORE or the current directory)")
    p.add_argument("--runtime", help="runtime name for created_by and receipts (default: $TENDMEM_RUNTIME or cli)")


def _add_recall(sub) -> None:
    s = sub.add_parser("recall", help="look up eligible records, with read states")
    s.add_argument("query", nargs="*",
                   help="words to find: the question plus other likely words for the same thing")
    s.add_argument("--batch", action="store_true",
                   help="with --json, read 1 to 32 queries as a JSON array on stdin. Budgets cover the whole batch")
    s.add_argument("--subject", metavar="PREFIX", help="search within one subject subtree")
    s.add_argument("--path", metavar="FILE",
                   help="only memories that cite this file, given from the source root or as an absolute path")
    s.add_argument("--match", choices=("any", "all"), default="any", help="match any or all query words")
    s.add_argument("--hot", action="store_true",
                   help="load the hot set through the kernel (session start); takes no query")
    s.add_argument("--resolve", action="store_true", help="read pointer targets now")
    s.add_argument("--fresh", action="store_true", help="withhold unverified matches and read pointer targets now")
    s.add_argument("--budget", type=int, default=2000, metavar="TOKENS")
    s.add_argument("--read-budget", type=int, default=10, metavar="READS",
                   help="source reads for read-time checks (default 10)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_recall)


class _NotRecall(Exception):
    """The full parser has to read this command line."""


class _RecallParser(argparse.ArgumentParser):
    """No help and no shortened options, so what this accepts, build_parser()
    reads the same way. It exits and prints nothing."""

    def __init__(self, **kwargs):
        super().__init__(**dict(kwargs, add_help=False, allow_abbrev=False))

    def error(self, message):
        raise _NotRecall


def _parse(argv):
    """The parsed command line. Building the full parser loads most of the
    package, so a well-formed recall is read by a parser that knows only
    recall. Everything else, errors and help included, gets the full one."""
    quick = _RecallParser()
    _add_globals(quick)
    _add_recall(quick.add_subparsers(dest="cmd", required=True))
    try:
        return quick.parse_args(argv)
    except _NotRecall:
        return build_parser().parse_args(argv)


def build_parser() -> argparse.ArgumentParser:
    import shutil

    examples = (
        ("Try a temporary example", "tendmem ui --demo"),
        ("See what needs attention", "tendmem --store PATH status"),
        ("Get help with a command", "tendmem COMMAND --help"),
    )
    # Keep each example intact even when the terminal needs stacked rows.
    width = shutil.get_terminal_size().columns
    layout = "{:<27}{}" if width >= 56 else "{}\n  {}"
    intro = "Store memories, check their sources and review changes."
    if width < 56:
        intro = "Store memories and check sources."
    groups = (
        ("Get started", ("init", "ui", "status", "doctor")),
        ("Add memories", ("capture", "suggest", "import", "inbox")),
        ("Find and inspect", ("recall", "get", "why", "history", "turns", "hot", "sample")),
        ("Check sources", ("check", "impact", "renew", "recite", "registry", "context", "attest", "bind-json")),
        ("Review changes", ("curate", "review", "apply", "whatif", "retract", "budget")),
        ("Connect tools", ("connect", "mcp", "adapter", "session", "ci", "drift")),
        ("Manage the store", ("config", "subjects", "lint", "remote", "migrate", "erase", "scrub")),
        ("Export and restore", ("export", "restore", "restore-confirm", "restore-recover")),
    )
    summaries = {}

    class CommandHelp(argparse.RawDescriptionHelpFormatter):
        def add_argument(self, action):
            if action.dest != "cmd":
                return super().add_argument(action)
            # Use argparse's own alignment and wrapping for the command list.
            grouped = {name for _, names in groups for name in names}
            other = sorted(summaries.keys() - grouped)
            for title, names in (*groups, ("Other commands", other)):
                self.start_section(title)
                for name in names:
                    if name in summaries:
                        super().add_argument(argparse.Action([], name, help=summaries[name]))
                self.end_section()

    class CommandParser(argparse.ArgumentParser):
        def _check_value(self, action, value):
            # argparse would list every command. Name the closest one instead.
            if action.dest != "cmd" or value in action.choices:
                return super()._check_value(action, value)
            import difflib

            close = difflib.get_close_matches(value, list(action.choices), n=1)
            self.error("unknown command %r. %s" % (value, "Did you mean %r?" % close[0] if close
                                                   else "Run tendmem --help to see them all."))

    p = CommandParser(
        prog="tendmem", formatter_class=CommandHelp,
        description=intro + "\n\n" + "\n".join(layout.format(*row) for row in examples))
    p.add_argument("--version", action="version", version="tendmem " + __version__)
    _add_globals(p)
    commands = p.add_subparsers(dest="cmd", required=True, title="commands", metavar="COMMAND",
                                 parser_class=argparse.ArgumentParser)

    class CommandList:
        # Keep the summaries alongside the individual parser definitions.
        def add_parser(self, name, **kwargs):
            summaries[name] = kwargs.get("help")
            return commands.add_parser(name, **kwargs)

    sub = CommandList()

    from . import status
    status.add_parser(sub)

    s = sub.add_parser("init", help="create a store")
    s.add_argument("path", nargs="?", help="default: the current directory; with --demo, a new temporary directory")
    s.add_argument("--demo", action="store_true",
                   help="build a scratch store from the vendor-approval eval fixture and walk through it")
    s.add_argument("--profile", choices=cfg.PROFILES, default="standard")
    s.add_argument("--import-mode", choices=cfg.IMPORT_MODES, default="propose")
    s.add_argument("--scope", choices=cfg.SCOPE_LEVELS, default="private")
    s.add_argument("--scope-name", help="default: owner for private, the directory name for project")
    s.add_argument("--principal", default="owner", help="the store owner's principal name")
    s.add_argument("--writers", choices=cfg.WRITERS, default="one",
                   help="several: captures go to inbox/ for a separate apply")
    s.add_argument("--source-root", metavar="PATH",
                   help="the working tree relative locators resolve against (relative to the store)")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("capture", help="capture one record")
    s.add_argument("--claim", help="the fact, in one sentence (required)")
    s.add_argument("--subject", help="what it is about, such as project/build/command (required)")
    s.add_argument("--fields-file", metavar="PATH",
                   help="read the claim, subject and sources from a UTF-8 JSON file, or stdin for -, "
                        "to keep private text off the command line (see docs/EXISTING_MEMORY.md)")
    s.add_argument("--source", action=_SourceAction, dest="sources", metavar="REF",
                   help="a source from the agent's own work (repeatable)")
    s.add_argument("--external-source", action=_SourceAction, dest="sources", metavar="REF",
                   help="a source that came through an external channel; stamped untrusted")
    s.add_argument("--quote", action=_SourceAction, dest="sources", metavar="TEXT",
                   help="verbatim quote for the preceding source")
    s.add_argument("--quote-file", action=_SourceAction, dest="sources", metavar="PATH",
                   help="--quote read from a UTF-8 file, or stdin for -; the text is kept exactly")
    s.add_argument("--select", action=_SourceAction, dest="sources", metavar="JSON",
                   help="selector for the preceding source; the kernel reads and digests the span")
    s.add_argument("--id", help="record id (default: generated from the subject)")
    s.add_argument("--mode", choices=("value", "pointer"), default="value")
    s.add_argument("--pointer", metavar="REF", help="pointer records: where the fact lives")
    s.add_argument("--pointer-select", metavar="JSON", type=_json_arg, help="pointer records: the selector")
    s.add_argument("--pointer-note", metavar="TEXT", help="pointer records: optional note for people")
    s.add_argument("--read-before", choices=("answer", "act"))
    s.add_argument("--if-unreadable", choices=("say_unknown", "ask"))
    s.add_argument("--status", choices=("active",), default="active")
    s.add_argument("--type", choices=("episodic", "semantic", "procedural"))
    s.add_argument("--stance", choices=("asserted", "reported"))
    s.add_argument("--event-stage", choices=("considered", "planned", "done", "cancelled"))
    s.add_argument("--valid-from", metavar="YYYY-MM-DD")
    s.add_argument("--invalidated-if", action="append", metavar="KIND:DETAIL",
                   help="e.g. \"event:The target is renamed\" or \"date_reached:2027-01-31 Why it expires\" (repeatable)")
    s.add_argument("--volatility", choices=cfg.VOLATILITY)
    s.add_argument("--consequence", choices=cfg.CONSEQUENCE)
    s.add_argument("--reader", action="append", help="access.readers entry (repeatable)")
    s.add_argument("--derived-from", action="append", metavar="ID",
                   help="eligible parent ID (repeatable, requires access-inheritance). A source is still required")
    s.add_argument("--entity", action="append")
    body = s.add_mutually_exclusive_group()
    body.add_argument("--body", help="markdown body for people")
    body.add_argument("--body-file", metavar="PATH", help="--body read from a UTF-8 file, or stdin for -")
    s.add_argument("--run-id")
    s.add_argument("--hot", action="store_true",
                   help="give the record a line in the hot set; refused over the hot set budget "
                        "and for a sensitive record")
    s.add_argument("--sensitive", dest="sensitive", action="store_true", default=None,
                   help="keep the text in the encrypted sidecar, out of git, so it can be erased")
    s.add_argument("--not-sensitive", dest="sensitive", action="store_false",
                   help="keep the text in git even if it holds a personal-data shape")
    s.add_argument("--transcript", metavar="FILE",
                   help="the session transcript as JSONL, from the runtime's adapter; read for "
                        "restatement taint only, which can only lower a class (default: $TENDMEM_TRANSCRIPT)")
    s.add_argument("--transcript-format", choices=("kernel", "claude-code", "codex"),
                   help="the transcript's shape (default: $TENDMEM_TRANSCRIPT_FORMAT, else kernel); "
                        "codex with no --transcript reads the rollout of $CODEX_THREAD_ID, and is refused "
                        "without it")
    s.set_defaults(func=cmd_capture, usage_error=s.error)

    s = sub.add_parser("attest", help="a person attests a record's session quotes and confirms its claim")
    s.add_argument("id")
    s.add_argument("--confirm-as-person", action="store_true")
    s.set_defaults(func=cmd_attest)

    s = sub.add_parser("registry", help="show the source registry, or ask a person to approve sources.yaml")
    s.add_argument("registry_cmd", nargs="?", choices=("show", "approve"), default="show")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_registry)

    s = sub.add_parser("get", help="read one eligible record by id")
    s.add_argument("id")
    s.add_argument("--json", action="store_true")
    s.add_argument("--frame", action="store_true", help="check sources and render a recall frame")
    s.add_argument("--resolve", action="store_true", help="read a pointer target now (implies --frame)")
    s.add_argument("--fresh", action="store_true",
                   help="withhold unless sources verify now and any pointer resolves (implies --frame)")
    s.set_defaults(func=cmd_get)

    _add_recall(sub)

    s = sub.add_parser("why", help="explain one record (history-class output, not evidence)")
    s.add_argument("id")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_why)

    s = sub.add_parser("history", help="history reads: a record id, --valid-at, or --believed-at")
    s.add_argument("id", nargs="?")
    when = s.add_mutually_exclusive_group()
    when.add_argument("--valid-at", metavar="DATE", help="what was true on DATE, across the store")
    when.add_argument("--believed-at", metavar="DATE", help="what the store held on DATE, across the store")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_history)

    s = sub.add_parser("turns", help="inspect eligible cited turns in one explicit local transcript")
    s.add_argument("--session", required=True, help="session ID used in the source locator")
    s.add_argument("--transcript", required=True, metavar="FILE")
    s.add_argument("--transcript-format", choices=("kernel", "claude-code", "codex"), default="kernel")
    mode = s.add_mutually_exclusive_group(required=True)
    mode.add_argument("--query", help="literal case-insensitive text")
    mode.add_argument("--list", action="store_true", help="show citations without turn text")
    mode.add_argument("--first", type=int, help="one-based turn number")
    s.add_argument("--last", type=int, help="inclusive end of a window, up to 50 turns")
    s.add_argument("--role", choices=("user", "assistant", "tool"))
    s.add_argument("--limit", type=int, default=10, help="maximum results, 1 to 50")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_turns)

    s = sub.add_parser("check", help="re-read sources and record the last check; changes no record")
    s.add_argument("--since", metavar="REF", help="only records whose span changed since REF")
    s.add_argument("--repo", metavar="PATH", help="source repository (default: source_root)")
    s.add_argument("--remote", action="store_true",
                   help="also re-read remote sources through their readers (remote-readers)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("impact", help="records whose selected spans a diff changes")
    s.add_argument("--base", required=True, metavar="REF")
    s.add_argument("--ci", action="store_true", help="ids, states and counts only; exit 0, 1 or 2")
    s.add_argument("--format", choices=("text", "json", "markdown"), default="text")
    s.add_argument("--repo", metavar="PATH", help="source repository (default: source_root)")
    s.set_defaults(func=cmd_impact)

    from .ci_cli import add_parsers as _ci_parsers
    from .drift_cli import add_parsers as _drift_parsers

    _ci_parsers(sub, _store)
    _drift_parsers(sub, _store)

    s = sub.add_parser("renew", help="move review dates forward after an unchanged re-read")
    s.add_argument("ids", nargs="*")
    s.add_argument("--until", metavar="DATE", help="a person sets this review date for one record")
    s.add_argument("--confirm-as-person", action="store_true")
    s.set_defaults(func=cmd_renew)

    s = sub.add_parser("recite", help="narrow a pointer record's source span inside the place it "
                                      "points to, after a kernel re-read")
    s.add_argument("id")
    s.add_argument("--source", required=True, metavar="REF", help="the source locator, which is the pointer's")
    s.add_argument("--select", required=True, metavar="JSON", help="the narrower selector")
    s.set_defaults(func=cmd_recite)

    s = sub.add_parser("erase", help="destroy a sensitive record's text and key (a person confirms)")
    s.add_argument("id")
    s.add_argument("--block-recapture", action="store_true",
                   help="keep a store-keyed digest so the same claim cannot be captured again")
    s.add_argument("--key-unverified", action="store_true",
                   help="erase although no key for the record's local entry was found; any other copy "
                        "of the entry together with its key stays readable")
    s.add_argument("--confirm-as-person", action="store_true")
    s.set_defaults(func=cmd_erase)

    s = sub.add_parser("scrub", help="break-glass: rewrite git history so the named records' paths "
                                     "exist in no commit (a person confirms; never pushes)")
    s.add_argument("ids", nargs="+")
    s.add_argument("--rewrite-history", action="store_true",
                   help="required: says you know every commit id from the first affected commit changes")
    s.add_argument("--confirm-as-person", action="store_true")
    s.set_defaults(func=cmd_scrub)

    s = sub.add_parser("remote", help="add or remove a git remote of the store, kept in remotes.jsonl")
    rsub = s.add_subparsers(dest="action", required=True)
    r = rsub.add_parser("add")
    r.add_argument("name")
    r.add_argument("url")
    r = rsub.add_parser("remove")
    r.add_argument("name")
    rsub.add_parser("list")
    s.set_defaults(func=cmd_remote)

    s = sub.add_parser("lint", help="check every record against the schema and file rules")
    s.set_defaults(func=cmd_lint)
    s = sub.add_parser("doctor", help="check the store's layout, git and configuration")
    s.add_argument("--support", action="store_true",
                   help="print limited installation and layout checks as JSON, without sending data")
    s.set_defaults(func=cmd_doctor)
    _add_cli_surface(sub)
    from . import bind_json, context_store, dependencies, hot_budget, imports, inbox, subject_registry, suggest
    bind_json.add_parser(sub)
    hot_budget.add_parser(sub)
    context_store.add_parser(sub)
    dependencies.add_parser(sub)
    imports.add_parser(sub)
    inbox.add_parser(sub)
    suggest.add_parser(sub)
    subject_registry.add_parser(sub)

    s = sub.add_parser("curate", help="run a curator pass; writes proposals, never records")
    s.add_argument("curator", choices=("lint", "rot", *cfg.CURATORS_BUILT))
    s.add_argument("--plan", action="store_true", help="print the prompt, its digest and the selection; write nothing")
    s.add_argument("--conflict-gone", metavar="RUN#ITEM", help="report a due contradiction for human review")
    s.add_argument("--plan-id", help="current plan digest required with --conflict-gone")
    s.add_argument("--proposals", help="a JSON list of proposals (file or - for stdin), taken through the gate")
    s.add_argument("--model", help="the model the runtime reports (recorded, labelled unverified)")
    s.add_argument("--budget", type=int, help="token cap for this pass (default: curation.tokens; above it "
                   "needs --confirm-as-person)")
    s.add_argument("--confirm-as-person", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_curate)

    s = sub.add_parser("review", help="show a run's proposals, or record a person's decisions on them")
    s.add_argument("run", nargs="?")
    s.add_argument("--queue", action="store_true", help="show pending work and apply failures across runs")
    s.add_argument("--batch", action="store_true",
                   help="go through waiting changes at a terminal and confirm your decisions once")
    s.add_argument("--chat", action="store_true",
                   help="list waiting changes for an agent to show, or pass on the numbers the person named with "
                   "--accept and --reject. The person confirms with a click in Claude Code")
    s.add_argument("--format", choices=("text", "diff", "json", "html"), default="text")
    s.add_argument("--outcomes", action="store_true", help="show checked apply outcomes without changing any decision")
    s.add_argument("--follow-up", metavar="ITEM", help="request a fresh flag for a stale or refused item")
    s.add_argument("--accept", action="append", default=[], metavar="ITEM")
    s.add_argument("--reject", action="append", default=[], metavar="ITEM")
    s.add_argument("--acknowledge", action="append", default=[], metavar="ITEM", help="close a flag, write nothing")
    s.add_argument("--resolve", action="append", default=[], metavar="ITEM=HOW",
                   help="resolve a flag: original (no override), retract:never_true, retract:withdrawn, confirm or supersede, "
                   "optionally @ID of the flag's target or a record it cites")
    s.add_argument("--successor", action="append", default=[], metavar="ITEM=CLAIM",
                   help="the successor's claim for a supersede resolution")
    s.add_argument("--statement", action="append", default=[], metavar="ITEM=TEXT",
                   help="your statement, in your own words, for an item you accept or resolve; required for "
                   "an item held for a person and for every resolution")
    s.add_argument("--confirm-successor", action="append", default=[], metavar="ITEM",
                   help="confirm the exact wording of an item's successor claim: needed when your statement "
                   "does not quote it, and keeps a registered source's standing. Needs --statement for the item")
    s.add_argument("--confirm-as-person", action="store_true")
    s.set_defaults(func=cmd_review)

    s = sub.add_parser("apply", help="apply one reviewed decision record, re-running the gate")
    s.add_argument("run")
    s.add_argument("--confirm", required=True, metavar="REVIEW_SHA256")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_apply)

    s = sub.add_parser("retract", help="propose retracting a record (review and apply follow)")
    s.add_argument("id")
    kind = s.add_mutually_exclusive_group(required=True)
    kind.add_argument("--withdrawn", action="store_true")
    kind.add_argument("--never-true", action="store_true")
    s.add_argument("--reason")
    s.add_argument("--evidence", action=_EvidenceAction, metavar="REF")
    s.add_argument("--select", action=_EvidenceAction, metavar="JSON")
    s.set_defaults(func=cmd_retract, evidence=None)

    s = sub.add_parser("budget", help="the curation budget")
    s.add_argument("--json", action="store_true")
    s.add_argument("--reset-flag-only", action="store_true", help="restart the acceptance window as a person")
    s.add_argument("--confirm-as-person", action="store_true")
    s.add_argument("--usage", action="store_true", help="weekly maintenance estimates from pass receipts")
    s.add_argument("--intervals", action="store_true", help="suggest review intervals from current local evidence")
    s.set_defaults(func=cmd_budget)

    s = sub.add_parser("export", help="write the store as one bundle")
    s.add_argument("--out", metavar="FILE", help="write to FILE, which must not exist (default: stdout)")
    s.set_defaults(func=cmd_export)
    s = sub.add_parser("restore", help="restore a bundle into an empty store (a person confirms)")
    s.add_argument("bundle", metavar="BUNDLE")
    s.add_argument("--preview", action="store_true", help="check the bundle and destination without restoring")
    s.add_argument("--json", action="store_true", help="print preview counts and digests as JSON")
    s.add_argument("--expect", metavar="SHA256", help="require a matching preview digest before confirmation")
    s.add_argument("--confirm-as-person", action="store_true")
    s.set_defaults(func=cmd_restore)
    s = sub.add_parser("restore-confirm", help="a person confirms a restored record's confirmation here")
    s.add_argument("id")
    s.add_argument("--confirm-as-person", action="store_true")
    s.set_defaults(func=cmd_restore_confirm)

    s = sub.add_parser("restore-recover", help="a person clears a restore that did not finish")
    s.add_argument("--confirm-as-person", action="store_true")
    s.set_defaults(func=cmd_restore_recover)

    s = sub.add_parser("migrate", help="move the store between spec minor versions, as a reviewed batch")
    msub = s.add_subparsers(dest="migrate_cmd")
    m = msub.add_parser("plan", help="write a migration batch for review; changes nothing")
    m.add_argument("--to", required=True, help="the spec version to move to, such as 1.0")
    m = msub.add_parser("show", help="print a migration batch")
    m.add_argument("run")
    m = msub.add_parser("apply", help="a person applies a reviewed migration batch")
    m.add_argument("run")
    m.add_argument("--confirm", required=True, help="the batch digest `migrate plan` printed")
    m.add_argument("--confirm-as-person", action="store_true")
    s.set_defaults(func=cmd_migrate)

    s = sub.add_parser("config", help="read or change configuration")
    csub = s.add_subparsers(dest="config_cmd", required=True)
    c = csub.add_parser("get")
    c.add_argument("key", nargs="?")
    c = csub.add_parser("set")
    c.add_argument("key")
    c.add_argument("value")
    c = csub.add_parser("profile")
    c.add_argument("name", choices=cfg.PROFILES)
    c = csub.add_parser("confirm", help="a person confirms a pending change")
    c.add_argument("request_id", nargs="?")
    c.add_argument("--confirm-as-person", action="store_true")
    c.add_argument("--accept-hand-edit", action="store_true")
    s.set_defaults(func=cmd_config)
    return p


def _add_cli_surface(sub) -> None:
    """Read interfaces, sample, the hot set load, and adapter entry points."""

    from . import connect
    connect.add_parser(sub, _store)

    s = sub.add_parser("mcp", help="serve MCP over stdio (read-only by default)")
    s.add_argument("--allow-requests", action="store_true",
                   help="also accept inbox drafts, gated proposals and protection requests")
    s.set_defaults(func=cmd_mcp)

    s = sub.add_parser("ui", help="explore memories and source checks in a local browser")
    s.add_argument("--demo", action="store_true", help="explore a temporary vendor approval store")
    s.add_argument("--port", type=int, default=0, help="loopback port (default: choose a free port)")
    s.add_argument("--approve", action="store_true",
                   help="also accept or reject review items in the page, on a free port (a person starts it at a terminal)")
    s.set_defaults(func=cmd_ui)

    s = sub.add_parser("sample", help="a random sample of eligible records for a person to look at")
    s.add_argument("-n", type=int, default=10, metavar="N", help="how many (default 10)")
    s.add_argument("--seed", type=int, help="repeat a draw")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_sample)

    s = sub.add_parser("adapter", help="entry points the runtime adapters in adapters/ call")
    s.add_argument("adapter_cmd", choices=("claude-code-start", "claude-code-question", "session-start"))
    s.set_defaults(func=cmd_adapter)

    s = sub.add_parser("session", help="this session's capture switch: status, or capture-off")
    s.add_argument("session_cmd", choices=("status", "capture-off"))
    s.set_defaults(func=cmd_session)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = _parse(argv)
    # Everything the kernel prints is escaped (textsafe): stored and source
    # text can never move the cursor or start a line that looks like a frame.
    saved = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = SafeStream(sys.stdout), SafeStream(sys.stderr)
    try:
        return _run(args)
    finally:
        sys.stdout, sys.stderr = saved


def _run(args) -> int:
    storelock.command = getattr(args, "cmd", None)
    try:
        return args.func(args)
    except PersonRequired as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return EXIT_PERSON
    except NoStore as exc:
        print("refused: %s" % exc, file=sys.stderr)
        print("Create a store with tendmem init, or choose one with tendmem --store PATH. To look around "
              "first, run tendmem ui --demo", file=sys.stderr)
        return EXIT_REFUSED
    except (StoreError, cfg.ConfigError, ValueError) as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return EXIT_REFUSED
    except PermissionError as exc:
        # A store under a read-only sandbox, or one another account owns.
        print("refused: access denied%s" % (": %s" % exc.filename if exc.filename else ""), file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
