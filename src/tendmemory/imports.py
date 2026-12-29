"""Explicit, preview-first import of ordinary local notes.

Never infer a principal, a rule, a hot hint, or a verification from foreign
metadata. Every write goes through capture with an external source and a
verbatim quote. Inbox review reselects that quote before activation.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import stat
import sys

import yaml

from . import authority, gate, selectors
from . import config as cfg
from .credentials import find_credentials
from .proposals import digest
from .reader import MAX_BYTES
from .recordfile import split_record_file
from .session import CaptureOff
from .sidecar import personal_data_shapes
from .spans import span_digest
from .store import CONTRADICTION_ON, CONTRADICTION_RUN, CaptureInput, SourceInput, Store, StoreError, _is_junction, refuses_unfinished_restore
from .textsafe import fold, line

_MAX_FILES = 50
_MAX_ITEMS = 500
_MAX_BATCH = 20
_MAX_TEXT = 500
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_FENCE = re.compile(r"^((?:>\s*|(?:[-*+]|\d+[.)])\s+)*)(`{3,}|~{3,})")
_RULE_FILES = {"agents.md", "claude.md"}
# --by-note: a runtime's memory directory, one row per file, never staged.
_MAX_NOTES = 2000
_MAX_NOTES_BYTES = 16 * 1024 * 1024
# Work spent checking one note's frontmatter: each step through its nodes,
# and each character of the text and of the key and value pairs checked. Longer
# frontmatter is not parsed at all: parsing it is slower than any check here.
_MAX_WORK = 256 * 1024
# The same for every note in one survey together.
_MAX_SURVEY_WORK = 32 * _MAX_WORK
_INDEX_FILE = "memory.md"
_NOTE_KINDS = {"feedback": "rule", "project": "fact", "reference": "fact", "user": "fact"}
_HELD = {"split": "split into shorter, non-empty notes",
         "rule": "instruction file, review separately",
         "duplicate": "already seen"}


def _check_text(text):
    # Test decoded JSON as well as the original file. Escapes may hide a
    # personal-data shape in the original, and quotes can include a whole row.
    if (not isinstance(text, str) or "\x00" in text or find_credentials(text)
            or personal_data_shapes(text)):
        raise StoreError("import withheld: non-text, credential or personal-data pattern")
    text.encode("utf-8")  # exclude unpaired surrogates


def _local(store, root, name):
    _check_text(name)
    if root.ref_problem(name) or root.link_problem(name):
        raise StoreError("import requires a plain path relative to the configured source root")
    kind, _, path = gate.locate(store, name)
    if kind != "ok":
        raise StoreError("import cannot read a memory store or a path outside the source root")
    return path


def _files(store, ref):
    root = store.source_root(remote_sources=False)
    path = _local(store, root, ref)
    if path.is_dir():
        refs = []
        for child in path.iterdir():
            if child.suffix.lower() == ".md" and not child.name.startswith("."):
                refs.append(ref + "/" + child.name)
                if len(refs) > _MAX_FILES:
                    raise StoreError("use a directory with at most %d Markdown files" % _MAX_FILES)
        refs.sort()
        if not refs:
            raise StoreError("no Markdown files in this directory")
    else:
        refs = [ref]
    total = 0
    for name in refs:
        path = _local(store, root, name)
        info = path.stat()
        if not path.is_file() or info.st_nlink != 1:
            raise StoreError("import needs a regular file without links")
        if path.suffix.lower() not in (".md", ".json", ".jsonl"):
            raise StoreError("choose a Markdown file or directory, JSON memories or an MCP JSONL file")
        if total + info.st_size > MAX_BYTES:
            raise StoreError("split the import into batches of at most 2 MiB")
        read = root.read(name)
        if not read.ok:
            raise StoreError("import needs a readable UTF-8 source of at most 2 MiB")
        total += max(info.st_size, len(read.text.encode("utf-8")))
        if total > MAX_BYTES:
            raise StoreError("split the import into batches of at most 2 MiB")
        _check_text(read.text)
        if gate._history_class(read.text):
            raise StoreError("history output cannot be imported")
        yield name, selectors.normalize_newlines(read.text)


def _markdown(text):
    """Paragraphs and list items. Metadata, headings and code fences are not claims."""
    lines = text.split("\n")
    start = 0
    if lines[0].strip() == "---":
        try:
            start = next(i for i in range(1, len(lines)) if lines[i].rstrip() in {"---", "..."}) + 1
        except StopIteration:
            raise StoreError("unterminated Markdown frontmatter") from None
    first = fence = None
    depth = 0
    for pos in range(start, len(lines) + 1):
        value = lines[pos].strip() if pos < len(lines) else ""
        marker = _FENCE.match(value)
        if fence:
            # A shorter marker, a list example, or a marker with an info
            # string inside the block cannot close it.
            if (marker and marker.end() == len(value) and marker[2].startswith(fence)
                    and "".join(marker[1].split()) == ">" * depth):
                fence = None
            continue
        skip = not value or value.startswith("#") or marker
        if first is not None and (skip or _BULLET.match(value)):
            span = "\n".join(lines[first:pos])
            claim = " ".join(_BULLET.sub("", span, count=1).split())
            if claim:
                yield claim, {"kind": "lines", "from": first + 1, "to": pos}, span
            first = None
        if marker:
            fence = marker[2]
            depth = marker[1].count(">")
        elif not skip and first is None:
            first = pos
    if fence:
        raise StoreError("unterminated Markdown code fence")


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise StoreError("duplicate JSON key in import")
    return result


def _json(text):
    def refuse(_):
        raise ValueError
    data = json.loads(text, object_pairs_hook=_object, parse_constant=refuse)
    # Scan the decoded document even when only a few fields become claims.
    pending = [data]
    while pending:
        part = pending.pop()
        if isinstance(part, dict):
            # The JSON delimiter after a quoted key conceals assignments
            # from a plain-text credential scan.
            for key, value in part.items():
                if isinstance(value, (str, int, float)):
                    _check_text(f"{key}={value}")
            pending.extend(part.keys())
            pending.extend(part.values())
        elif isinstance(part, list):
            pending.extend(part)
        elif isinstance(part, str):
            if gate._history_class(part):
                raise StoreError("history output cannot be imported")
            _check_text(part)
    return data


def _memories(text):
    data = _json(text)
    path = "$"
    if isinstance(data, dict):
        data = data.get("memories")
        path += ".memories"
    if not isinstance(data, list):
        raise StoreError("expected a JSON array or an object with a memories array")
    for index, row in enumerate(data):
        key = "%s[%d]" % (path, index)
        if isinstance(row, dict):
            fields = [k for k in ("memory", "content", "text") if k in row]
            if len(fields) != 1:
                raise StoreError("each memory needs one text field: memory, content or text")
            key += "." + fields[0]
            row = row[fields[0]]
        if not isinstance(row, str) or not row.strip():
            raise StoreError("each memory must contain non-empty text")
        yield row.strip(), {"kind": "json_path", "path": key}, row


def _graph(text):
    for number, raw in enumerate(text.split("\n"), 1):
        if not raw.strip():
            continue
        obj = _json(raw)
        selector = {"kind": "lines", "from": number, "to": number}
        if isinstance(obj, dict):
            if obj.get("type") == "entity":
                name, observations = obj.get("name"), obj.get("observations")
                if (isinstance(name, str) and name.strip() and isinstance(observations, list)
                        and all(isinstance(o, str) and o.strip() for o in observations)):
                    for observation in observations:
                        # An oversized line is always held. Avoid repeatedly
                        # expanding and scanning a long name for every item.
                        claim = name + ": " + observation if len(raw) <= _MAX_TEXT else ""
                        yield claim, selector, raw
                    if not observations:
                        yield name, selector, raw
                    continue
            if obj.get("type") == "relation":
                if all(isinstance(obj.get(k), str) and obj[k].strip() for k in ("from", "relationType", "to")):
                    yield "{from} {relationType} {to}".format_map(obj), selector, raw
                    continue
        raise StoreError("expected an MCP entity or relation on line %d" % number)


def _known(store):
    """Suppress repeats without showing stored content or unlocking private records."""
    claims = set()
    for _, path in store.iter_record_files():
        record, _ = split_record_file(store._read_record_text(path))
        if not isinstance(record, dict):
            raise StoreError("cannot check an unreadable record for duplicates")
        if isinstance(record.get("claim"), str) and not record.get("sensitive"):
            claims.add(fold(record["claim"]))
    for _, record in store._inbox_records():
        if isinstance(record.get("claim"), str) and not record.get("sensitive"):
            claims.add(fold(record["claim"]))
    return claims


def _short(value):
    # Keep generated identifiers opaque, stable across retries and free of
    # phone-number patterns. Never used to establish authority.
    return digest(value)[:24].translate(str.maketrans("0123456789", "ghijklmnop"))


def _preview(store, ref):
    store._require_receipted_config()
    if not store.config["modules"].get("import-restore"):
        raise StoreError("import requires the import-restore module")
    claims = _known(store)
    items = []
    files = 0
    for name, text in _files(store, ref):
        files += 1
        path = Path(name)
        suffix = path.suffix.lower()
        parse = {".jsonl": _graph, ".md": _markdown, ".json": _memories}[suffix]
        for claim, selector, quote in parse(text):
            if len(items) >= _MAX_ITEMS:
                raise StoreError("split the import into batches of at most %d entries" % _MAX_ITEMS)
            _check_text(claim)
            key = fold(claim)
            if not key or len(claim) > _MAX_TEXT or len(quote) > _MAX_TEXT:
                state = "split"
            elif path.name.casefold() in _RULE_FILES:
                state = "rule"
            elif key in claims:
                state = "duplicate"
            else:
                state = "ready"
                claims.add(key)
            item = {"item": len(items) + 1, "source": name, "select": selector, "state": state,
                    "claim": claim if state == "ready" else None}
            if state == "ready":
                item["quote"] = quote
            items.append(item)
    ready = sum(i["state"] == "ready" for i in items)
    report = {"files": files, "items": items, "ready": ready, "held": len(items) - ready,
              "config_sha256": store._config_digest(), "authority": "untrusted", "mode": "inbox"}
    report["sha256"] = digest(report)
    return report


class _Work:
    """What one survey may still spend on checking frontmatter."""
    def __init__(self):
        self.left = _MAX_SURVEY_WORK


class _OverWork(Exception):
    """The notes' frontmatter takes more checking than one survey does."""


def _front(text, work):
    """The frontmatter's {key: node}, once every scalar in it passes the
    text checks, alone and beside the text of every key it sits under. Reads
    the parsed nodes and never loads them: loading expands merge keys without
    limit and drops all but the last value of a repeated key. Parsing and
    checking are both spent from `work`."""
    lines = text.split("\n")
    if lines[0].strip() != "---":
        return {}
    # The same delimiters _markdown accepts, and the same refusal.
    end = next((i for i in range(1, len(lines)) if lines[i].rstrip() in {"---", "..."}), None)
    if end is None:
        raise StoreError("unterminated Markdown frontmatter")
    front = "\n".join(lines[1:end])
    if len(front) > _MAX_WORK:
        raise StoreError("import withheld: frontmatter is too large to check")
    work.left -= len(front)
    if work.left < 0:
        raise _OverWork
    try:
        root = yaml.compose(front, yaml.SafeLoader)
    except yaml.YAMLError:
        # Its type is lost and its escapes are unread, so it can't be listed.
        raise StoreError("import withheld: frontmatter is not valid YAML") from None
    except RecursionError:
        raise StoreError("import withheld: frontmatter is nested too deeply") from None
    left = _MAX_WORK  # nesting and aliases can repeat a small key or value very many times

    def spend(amount=1):
        nonlocal left
        work.left -= amount
        left -= amount
        if left < 0 or work.left < 0:
            raise _OverWork if work.left < 0 else StoreError("import withheld: frontmatter is too large to check")

    for node in _nodes(root, spend):
        if isinstance(node, yaml.ScalarNode):
            if node.tag == "tag:yaml.org,2002:binary":
                raise StoreError("import withheld: binary frontmatter")
            spend(len(node.value))
            _check_text(node.value)
        elif isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                names = []
                for part in _nodes(key, spend):
                    if isinstance(part, yaml.ScalarNode):
                        spend(len(part.value))
                        names.append(part.value)
                if not isinstance(key, yaml.ScalarNode):  # YAML allows [api, key] as a key
                    names.append("-".join(names))
                for part in _nodes(value, spend):
                    if isinstance(part, yaml.ScalarNode):
                        for name in names:
                            spend(1 + len(name) + len(part.value))
                            _check_text("%s: %s" % (name, part.value))
    return _mapping(root)


def _nodes(root, spend):
    """Every node at or under root, once and in order: an alias shares its
    node. Each step is spent, a repeat that is skipped too."""
    stack, seen = [root], set()
    while stack:
        spend()
        node = stack.pop()
        if node is None or id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        if isinstance(node, yaml.MappingNode):
            for key, value in reversed(node.value):
                stack += (value, key)
        elif isinstance(node, yaml.SequenceNode):
            stack += reversed(node.value)


def _mapping(node):
    if not isinstance(node, yaml.MappingNode):
        return {}
    return {key.value: value for key, value in node.value if isinstance(key, yaml.ScalarNode)}


def _string(node):
    """A string scalar on one line, or None. One that is cut ends in "..."."""
    if isinstance(node, yaml.ScalarNode) and node.tag == "tag:yaml.org,2002:str":
        text = " ".join(node.value.split())
        return (text if len(text) <= _MAX_TEXT else text[:_MAX_TEXT - 3] + "...") or None
    return None


def _type(node):
    """A note's type as text. A list, an empty one too, is shown as one, so it
    matches no known type. Past five entries it says it goes on."""
    if isinstance(node, yaml.SequenceNode):
        shown = [_string(item) or "?" for item in node.value[:5]]
        return "[%s]" % ", ".join(shown + ["..."] * (len(node.value) > 5))
    return _string(node)


def _size(path, name):
    """How many bytes the survey reads of this file: none of the index, a
    link, a hard-linked file, one over the reader's limit or one whose name is
    withheld, which it only counts."""
    try:
        _check_text(name)
    except (StoreError, ValueError):
        return 0
    info = path.lstat()
    if path.name.casefold() == _INDEX_FILE:
        return 0
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_BYTES:
        return 0
    return info.st_size


def _shown(note):
    """The line the survey prints for a note. `_note` checks this same text,
    because fields that pass alone can join into a credential here."""
    label = ": ".join(x for x in (note["name"], note["description"]) if x) or "(no name or description)"
    return "%-8s %-10s %s  %s" % (note["kind"], line(note["type"] or "-"), line(note["source"]), line(label))


class _OverBudget(Exception):
    """The notes hold more than one survey reads."""


def _note(store, root, name, budget, work):
    """One row of the survey. The file's own name and its text are shown only
    when the name and the whole file pass the importer's checks, decoded
    frontmatter included. Any failure below, the name's included, returns the
    one `withheld` row, which carries neither: the file is only counted.
    Reads the way `_files` does. Returns the row and the file's size."""
    size = 0
    withheld = {"source": None, "kind": "withheld", "type": None, "name": None, "description": None}
    try:
        _check_text(name)
        path = _local(store, root, name)
        info = path.stat()
        if not path.is_file() or info.st_nlink != 1:
            return withheld, size
        row = dict(withheld, source=name, kind="untyped")
        folded = path.name.casefold()
        if folded == _INDEX_FILE:  # only counted, so it is not even read
            return dict(row, kind="index"), size
        if info.st_size > MAX_BYTES:
            return withheld, size
        read = root.read(name)
        size = max(info.st_size, len(read.text.encode("utf-8")) if read.ok else 0)
        if size > budget:  # it can have grown since the folder was listed
            raise _OverBudget
        if not read.ok:
            return withheld, size
        if gate._history_class(read.text):
            return withheld, size
        _check_text(read.text)
        text = selectors.normalize_newlines(read.text)
        front = _front(text, work)
        for _ in _markdown(text):  # plain import refuses a code fence that never closes
            pass
        kind = _type(front.get("type")) or _type(_mapping(front.get("metadata")).get("type"))
        row.update(type=kind, kind="rule" if folded in _RULE_FILES else _NOTE_KINDS.get(kind, "untyped"),
                   name=_string(front.get("name")), description=_string(front.get("description")))
        _check_text(_shown(row))
        return row, size
    except (StoreError, ValueError, OSError):
        return withheld, size


def _survey(store, ref):
    store._require_receipted_config()
    if not store.config["modules"].get("import-restore"):
        raise StoreError("import requires the import-restore module")
    root = store.source_root(remote_sources=False)
    folder = _local(store, root, ref)
    if not folder.is_dir():
        raise StoreError("--by-note needs a directory of Markdown notes")
    too_much = "use a directory with at most %d Markdown files and %d MiB in total" % (
        _MAX_NOTES, _MAX_NOTES_BYTES // (1024 * 1024))
    found, total = [], 0
    for child in folder.iterdir():
        if child.suffix.lower() != ".md" or child.name.startswith("."):
            continue
        # A link to a folder, or a Windows junction, is counted as withheld.
        if child.is_dir() and not child.is_symlink() and not _is_junction(child):
            continue
        total += _size(child, ref + "/" + child.name)
        found.append(child.name)
        if len(found) > _MAX_NOTES or total > _MAX_NOTES_BYTES:
            raise StoreError(too_much)
    if not found:
        raise StoreError("no Markdown files in this directory")
    work = _Work()
    notes, budget = [], _MAX_NOTES_BYTES  # counted again as read: a file can grow after its size was taken
    for name in sorted(found):
        try:
            note, size = _note(store, root, ref + "/" + name, budget, work)
        except _OverBudget:
            raise StoreError(too_much) from None
        except _OverWork:
            raise StoreError("the frontmatter in this folder is too large to check together. "
                             "Sort the notes in smaller folders") from None
        budget -= size
        notes.append(note)
    kinds = ("rule", "fact", "untyped", "index", "withheld")
    notes.sort(key=lambda note: kinds.index(note["kind"]))  # stable: by file name within a kind
    counts = {kind: sum(n["kind"] == kind for n in notes) for kind in kinds}
    return {"notes": notes, "counts": counts, "authority": "untrusted", "mode": "survey",
            "config_sha256": store._config_digest()}


def survey(store, ref):
    """What a runtime's memory directory holds, one row per note file: its
    frontmatter name, description and type, and whether that type marks a
    rule or a fact. Read-only, and it stages nothing: the type is foreign
    metadata, so it sorts notes for a person and decides nothing."""
    return preview(store, ref, report_of=_survey)


@refuses_unfinished_restore
def preview(store, ref, *, report_of=None):
    try:
        # A long-lived Store can predate a module or source-root change.
        # Reopen without taking a write lock and bind the plan to that config.
        before = store._config_digest()
        view = Store(store.root, clock=store.clock, runtime=store.runtime)
        report = (report_of or _preview)(view, ref)
        if report["config_sha256"] != before:
            raise StoreError("configuration changed during import. Preview again")
        return report
    except (ValueError, OSError, RecursionError, OverflowError):
        raise StoreError("could not read import safely. Check the path, encoding and JSON format") from None


def stage(store, ref, sha256, numbers=None):
    """Repeat the preview. One independently durable inbox commit per draft."""
    plan = preview(store, ref)
    if plan["sha256"] != sha256:
        raise StoreError("import preview changed. Preview again before staging")
    ready = {item["item"]: item for item in plan["items"] if item["state"] == "ready"}
    if numbers is not None and not isinstance(numbers, (list, tuple)):
        raise StoreError("choose distinct ready item numbers from the preview")
    chosen = tuple(ready if numbers is None else numbers)
    if (not chosen or any(type(n) is not int or n not in ready for n in chosen)
            or len(chosen) != len(set(chosen))):
        raise StoreError("choose distinct ready item numbers from the preview")
    if len(chosen) > _MAX_BATCH:
        raise StoreError("stage at most %d entries at once with repeated --item NUMBER" % _MAX_BATCH)
    staged = []
    for number in chosen:
        item = ready[number]
        key = _short(fold(item["claim"]))
        expected = span_digest(item["quote"], json_string=True if item["select"]["kind"] == "json_path" else None)
        source = SourceInput(item["source"], quote=item["quote"], select=item["select"], expected_sha256=expected,
                             channel=authority.CHANNEL_EXTERNAL)
        request = CaptureInput(item["claim"], "import/" + key, [source], id="import-" + key,
                               run_id="import-" + _short(sha256),
                               invalidated_if=[{"kind": "source_changed", "detail": "The imported note changes."}])
        try:
            result = store.capture(request, proposal_only=True, expected_config=plan["config_sha256"])
        except CaptureOff:
            return {"staged": staged, "stopped_at": number,
                    "reason": "capture is off. Check TENDMEM_CAPTURE and the store's capture-off switch"}
        except (StoreError, ValueError, OSError, RecursionError, OverflowError):
            return {"staged": staged, "stopped_at": number,
                    "reason": "capture refused or interrupted. Check store health and preview again"}
        staged.append({"item": number, "draft": result.path.stem})
    return {"staged": staged, "stopped_at": None}


def _command(args):
    from .cli import EXIT_PARTIAL, EXIT_REFUSED, _json_out, _store

    store = _store(args)
    if args.by_note:
        if args.stage is not None or args.item:
            raise StoreError("--by-note only lists notes. Stage items from a plain import preview")
        report = survey(store, args.path)
        if args.json:
            _json_out(report)
            return 0
        print("Notes by type · untrusted data · no writes")
        for note in report["notes"]:
            if note["kind"] in ("index", "withheld"):
                continue
            print(_shown(note))
        print("{rule} rules, {fact} facts, {untyped} with no known type. {index} index files skipped, "
              "{withheld} withheld.".format(**report["counts"]))
        if report["counts"]["withheld"]:
            print("Withheld files are unreadable, links, over 2 MiB, have frontmatter or a code block that "
                  "never closes or cannot be checked, or have a "
                  "name or text that looks like personal data or a credential. Their names are not shown.")
        print("Types come from each note and prove nothing. Nothing was staged.")
        return 0
    if args.stage is None:
        if args.item:
            raise StoreError("--item requires --stage and the preview digest")
        report = preview(store, args.path)
        if args.json:
            _json_out(report)
            return 0
        print("Import preview · untrusted data · no writes")
        for item in report["items"]:
            label = item["claim"] or "(" + _HELD[item["state"]] + ")"
            print("%3d  %-10s %s  %s" % (item["item"], item["state"], line(item["source"]), line(label)))
            if item.get("quote") != item["claim"]:
                print("                  Evidence entering Git  %s" % line(item["quote"]))
        print("%d files, %d ready for the inbox, %d held" % (report["files"], report["ready"], report["held"]))
        if any(i["state"] == "rule" for i in report["items"]):
            print("Instruction files require separate review. No rules will be staged.")
        if report["ready"]:
            print("Repeat this import with --stage %s" % report["sha256"])
            print("Use --item NUMBER for each note to keep (up to %d). Staged notes enter Git history." % _MAX_BATCH)
            if report["ready"] <= _MAX_BATCH:
                print("Omitting --item stages every ready note.")
            else:
                print("This batch requires an item selection. Preview again after staging.")
        return 0
    result = stage(store, args.path, args.stage, args.item)
    unchecked = bool(result["staged"]) and not cfg.curator_enabled(store.config, "contradiction")
    if args.json:
        if unchecked:
            result["contradiction_checks"] = "off"
        _json_out(result)
    else:
        if result["staged"]:
            print("From the store directory, inspect each draft in a private terminal.")
        for item in result["staged"]:
            print("Item %d → tendmem inbox show %s" % (item["item"], item["draft"]))
        if result["stopped_at"]:
            print("Stopped at item %d. %s" % (result["stopped_at"], result["reason"]))
    if unchecked:
        print("Contradiction checks are off, so nothing looks for imported memories that disagree. After you "
              "apply these, from the store directory turn them on with %s, then give your agent the plan from %s"
              % (CONTRADICTION_ON, CONTRADICTION_RUN), file=sys.stderr)
    if result["stopped_at"]:
        return EXIT_PARTIAL if result["staged"] else EXIT_REFUSED
    return 0


def add_parser(sub):
    parser = sub.add_parser("import", help="preview local notes and stage selected reports in the inbox")
    parser.add_argument("path", help="Markdown file or directory, JSON memories or MCP JSONL under source_root")
    parser.add_argument("--stage", metavar="SHA256", help="stage ready notes from this exact preview into Git")
    parser.add_argument("--item", action="append", type=int, metavar="NUMBER",
                        help="stage only this item (repeatable). Default is all ready items, up to 20")
    parser.add_argument("--by-note", action="store_true",
                        help="only list a memory directory's notes by type: rules, facts and untyped")
    parser.add_argument("--json", action="store_true")
    parser.set_defaults(func=_command)
