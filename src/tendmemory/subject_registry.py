"""Local authoring, validation and matching for subjects.yaml (MODULES §8).

A literal path covers only itself. * occupies one segment, and a final **
covers a whole subtree including its root. Require disjoint patterns so a
later edit cannot silently shadow a more specific decision.
"""
from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import spans
from .config import SUBJECT_KEY
from .credentials import find_credentials
from .reader import MAX_BYTES
from .recordfile import parsed_file_errors, split_record_file
from .schema import RECORD_SCHEMA
from .sidecar import personal_data_shapes
from .store import ACTIVE_DIRS, StoreError, _is_junction, refuses_unfinished_restore
from .subjects import _safe_id

_PROPERTIES = RECORD_SCHEMA["properties"]
_SUBJECT = _PROPERTIES["subject"]
_TYPES = _PROPERTIES["type"]["enum"]
_MODES = _PROPERTIES["mode"]["enum"]


@dataclass(frozen=True)
class Rule:
    number: int
    prefix: str
    types: tuple[str, ...]
    mode: str | None


@dataclass
class _Node:
    children: dict[str, _Node] = field(default_factory=dict)
    exact: Rule | None = None
    subtree: Rule | None = None
    sample: Rule | None = None  # First rule at or below this node.

    def intersect(self, parts, i=0) -> Rule | None:
        """Also used for concrete subject lookups, with no wildcards in parts."""
        if self.subtree:
            return self.subtree
        if i == len(parts):
            return self.exact
        part = parts[i]
        if part == "**":
            return self.sample
        keys = self.children if part == "*" else (part, "*")
        for key in keys:
            child = self.children.get(key)
            if child:
                found = child.intersect(parts, i + 1)
                if found:
                    return found
        return None

    def add(self, rule):
        parts = rule.prefix.split("/")
        other = self.intersect(parts)
        if other:
            raise StoreError(f"subjects.yaml entries {other.number} and {rule.number} overlap. "
                             "Combine identical rules or narrow one prefix.")
        node = self
        for part in parts:
            node.sample = node.sample or rule
            if part == "**":
                node.subtree = rule
                return
            node = node.children.setdefault(part, _Node())
        node.sample = node.sample or rule
        node.exact = rule


@dataclass(frozen=True)
class Registry:
    rules: tuple[Rule, ...]
    sha256: str
    _root: _Node = field(repr=False, compare=False)


class _Loader(yaml.SafeLoader):
    """Only ordinary sequences, mappings and strings. Never expand aliases."""

    _tags = {yaml.MappingNode: "map", yaml.SequenceNode: "seq", yaml.ScalarNode: "str"}
    _depth = 0

    def compose_node(self, parent, index):
        if self._depth >= 4:
            raise StoreError("subjects.yaml has too many levels. Use a flat list of rules.")
        if self.check_event(yaml.AliasEvent):
            raise StoreError("subjects.yaml cannot contain YAML aliases")
        self._depth += 1
        node = super().compose_node(parent, index)
        self._depth -= 1
        if node.tag != "tag:yaml.org,2002:" + self._tags[type(node)]:
            raise StoreError(f"subjects.yaml line {node.start_mark.line + 1} needs plain "
                             "lists, mappings and strings. Quote numeric or boolean subjects.")
        return node

    def construct_mapping(self, node, deep=False):
        keys = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.value in keys:
                raise StoreError(f"subjects.yaml line {key.start_mark.line + 1} has a "
                                 "duplicate or invalid field")
            keys.add(key.value)
        return super().construct_mapping(node, deep)


def _valid(subject):
    return (isinstance(subject, str) and len(subject) <= _SUBJECT["maxLength"]
            and re.fullmatch(_SUBJECT["pattern"], subject))


def _rule(number, item):
    where = f"subjects.yaml entry {number}"
    if (not isinstance(item, dict) or not {"prefix", "types"} <= item.keys()
            or item.keys() - {"prefix", "types", "mode"}):
        raise StoreError(f"{where} needs prefix, types and optionally mode")
    prefix, types = item["prefix"], item["types"]
    if not isinstance(prefix, str) or len(prefix) > _SUBJECT["maxLength"]:
        raise StoreError(f"{where} needs a short string prefix")
    parts = prefix.split("/")
    if any(not (_valid(p) or p == "*" or (p == "**" and i == len(parts) - 1))
           for i, p in enumerate(parts)):
        raise StoreError(f"{where} needs a valid subject path. Use * as one segment "
                         "or ** as the last segment.")
    if find_credentials(prefix) or personal_data_shapes(prefix):
        raise StoreError(f"{where} prefix may contain private data")
    if (not isinstance(types, list) or not types or any(t not in _TYPES for t in types)
            or len(types) != len(set(types))):
        raise StoreError(f"{where} needs a nonempty list of unique types from {', '.join(_TYPES)}")
    if "mode" in item and item["mode"] not in _MODES:
        raise StoreError(f"{where} mode must be value or pointer")
    return Rule(number, prefix, tuple(types), item.get("mode"))


def parse(text: str) -> Registry:
    try:
        data = text.encode("utf-8")
        if len(data) > MAX_BYTES:
            raise StoreError(f"subjects.yaml exceeds {MAX_BYTES} bytes")
        if find_credentials(text) or personal_data_shapes(text):
            raise StoreError("subjects.yaml may contain private data. Check comments as well as rules.")
        items = yaml.load(text, Loader=_Loader)  # noqa: S506 - restricted SafeLoader
    except (yaml.YAMLError, RecursionError, ValueError, OverflowError) as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" near line {mark.line + 1}" if mark else ""
        raise StoreError(f"invalid subjects.yaml{where}. Check indentation and quote wildcards.") from None
    if not isinstance(items, list):
        raise StoreError("subjects.yaml must be a YAML list of rules")
    root = _Node()
    rules = tuple(_rule(i, item) for i, item in enumerate(items, 1))
    for rule in rules:
        root.add(rule)
    return Registry(rules, spans.file_digest(data), root)


def load(store, path=None) -> Registry:
    """Read the live file or an explicitly supplied offline candidate."""
    path = store.root / "subjects.yaml" if path is None else Path(path)
    try:
        # A candidate may live outside the store. Inside it, keep the
        # reader away from record directories and private sidecars.
        parent = path.parent.resolve(strict=True)
        if store.root in parent.parents or store.root in Path(os.path.abspath(path)).parent.parents:
            raise StoreError("keep the candidate outside the store or in its top directory")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or _is_junction(path) or info.st_nlink != 1:
            raise OSError
        with path.open("rb") as f:
            data = f.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise StoreError(f"subjects.yaml exceeds {MAX_BYTES} bytes")
        return parse(data.decode("utf-8"))
    except (OSError, UnicodeError, RuntimeError):
        raise StoreError("cannot read subjects.yaml. Supply a plain UTF-8 file or "
                         "start with tendmem subjects draft.") from None


def match(registry: Registry, subject: str, record_type: str, mode: str) -> Rule:
    if not _valid(subject):
        raise StoreError("subject must be a valid normalized path")
    rule = registry._root.intersect(subject.split("/"))
    if not rule:
        raise StoreError("no subjects.yaml rule covers this subject")
    if record_type not in rule.types:
        raise StoreError(f"subjects.yaml entry {rule.number} allows types {', '.join(rule.types)}")
    if mode not in _MODES or rule.mode and mode != rule.mode:
        raise StoreError(f"subjects.yaml entry {rule.number} requires mode {rule.mode or 'value or pointer'}")
    return rule


def _active(store):
    """Fail on incomplete scans. Never hydrate a stub or fetch a source."""
    records, seen, skipped = [], set(), 0
    try:
        for directory in ACTIVE_DIRS:
            folder = store.root / directory
            if store._crosses_a_link(folder / ".gitkeep"):
                raise OSError
            for path in sorted(folder.iterdir()):
                if not path.match("*.md"):
                    continue
                record, body = split_record_file(store._read_record_text(path))
                rid = path.stem
                if (not _safe_id(rid) or rid in seen or record.get("id") != rid
                        or record.get("status") != "active" or parsed_file_errors(record, body)
                        or store._declared_core_errors(record)):
                    raise ValueError
                seen.add(rid)
                if record.get("sensitive"):
                    skipped += 1
                    continue
                subject = record.get("subject")
                if not _valid(subject) or find_credentials(subject) or personal_data_shapes(subject):
                    raise ValueError
                records.append((rid, subject, record.get("type", "semantic"), record["mode"]))
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        raise StoreError("incomplete or unsafe active record metadata. Run tendmem lint "
                         "and check the records and review folders.") from None
    return records, skipped


@refuses_unfinished_restore
def draft(store) -> str:
    records, skipped = _active(store)
    entries = {}
    for rid, subject, kind, mode in records:
        entry = {"prefix": subject, "types": [kind], "mode": mode}
        if entries.setdefault(subject, entry) != entry:
            raise StoreError(f"{rid} shares a subject across scopes with different types or "
                             "modes. Review those records and author that rule manually.")
    header = (f"# Advisory draft from {len(records)} active public records. "
              f"Skipped {skipped} sensitive records. Review before requesting approval.\n")
    text = header + yaml.safe_dump([entries[k] for k in sorted(entries)], sort_keys=False)
    parse(text)  # Never emit a draft too large or ambiguous to use.
    return text


def _check(store, registry):
    records, skipped = _active(store)
    failures, used = [], set()
    for rid, *fields in records:
        try:
            used.add(match(registry, *fields).number)
        except StoreError as exc:
            failures.append({"id": rid, "reason": str(exc)})
    return {"checked": len(records), "matched": len(records) - len(failures),
            "sensitive_skipped": skipped, "violations": failures,
            "unused": [r.number for r in registry.rules if r.number not in used]}


@refuses_unfinished_restore
def _preview(store, args):
    registry = load(store, args.file)
    report = {"advisory": True, "sha256": registry.sha256, "rules": len(registry.rules)}
    if args.subject_cmd == "check":
        return report | _check(store, registry)
    try:
        rule = match(registry, args.subject, args.type, args.mode)
    except StoreError as exc:
        return report | {"matched": False, "reason": str(exc)}
    return report | {"matched": True, "entry": rule.number}


def _cmd(args):
    from .cli import _print_change, _store

    store = _store(args)
    if args.subject_cmd == "draft":
        print(draft(store), end="")
        return 0
    if args.subject_cmd == "request":
        if not store.config["modules"].get("subject-registry"):
            raise StoreError("enable with tendmem config set modules.subject-registry true")
        store._refuse_unfinished_restore()
        return _print_change(store.config_change(SUBJECT_KEY, load(store).sha256))

    result = _preview(store, args)
    check = args.subject_cmd == "check"
    ok = not result["violations"] if check else result["matched"]
    if args.json:
        print(json.dumps(result, sort_keys=True))
    else:
        print(f"Advisory check of {result['rules']} rules, sha256 {result['sha256']}")
        if check:
            print(f"{result['matched']}/{result['checked']} active public records covered. "
                  f"Skipped {result['sensitive_skipped']} sensitive records.")
            for failure in result["violations"]:
                print(f"{failure['id']}: {failure['reason']}")
            if result["unused"]:
                print("Unused entries:", ", ".join(map(str, result["unused"])))
        else:
            print(f"Matches entry {result['entry']}" if ok else result["reason"])
    return 0 if ok else 1


def add_parser(sub):
    parser = sub.add_parser("subjects", help="draft, check and request approval of subject rules")
    parser.set_defaults(func=_cmd)
    commands = parser.add_subparsers(dest="subject_cmd", required=True)
    commands.add_parser("draft", help="print a YAML candidate from active public records")
    commands.add_parser("request", help="ask a person to approve the store's subjects.yaml")
    check = commands.add_parser("check", help="preview coverage of active public records")
    test = commands.add_parser("test", help="try a proposed subject, type and mode")
    test.add_argument("subject")
    test.add_argument("--type", choices=_TYPES, default="semantic")
    test.add_argument("--mode", choices=_MODES, default="value")
    for command in (check, test):
        command.add_argument("--file", type=Path, help="candidate file (default: store subjects.yaml)")
        command.add_argument("--json", action="store_true")
    return commands
