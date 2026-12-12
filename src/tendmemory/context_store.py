"""Draft local workspace source-registry entries from explicit paths (MODULES §5).

Only file metadata is needed. Never infer a selector from source text: once
approved, even a free-text heading pinned by the registry can carry authority.
"""
from __future__ import annotations

import json
import re
import stat

import yaml

from . import gate, reader, registry
from .credentials import find_credentials
from .schema import RECORD_SCHEMA
from .sidecar import personal_data_shapes
from .store import StoreError, refuses_unfinished_restore

_MAX_FILES = 16
_SUBJECT = RECORD_SCHEMA["properties"]["subject"]
_EXTENSIONS = (".md", ".markdown", ".json", ".yaml", ".yml", ".txt")
_GUIDANCE = (
    "Proposal only. Checked file metadata. No source content read, files written or trust granted.",
    "Each prefix covers itself and descendants. No selectors or structured fields are approved here.",
    "Review file ownership and existing sources.yaml entries. Do not register files an agent edits.",
    "To inspect one span separately, use tendmem suggest --source PATH --claim TEXT.",
    "Pinning a free-text selector can grant authority after approval. Review before merging.",
)


def _metadata(store, root, ref, where):
    if (not reader.is_local_ref(ref)
            or not ref.lower().endswith(_EXTENSIONS)
            or any(not re.fullmatch(r"[\w][\w. -]*", part) or part.endswith((" ", "."))
                   for part in ref.split("/"))):
        raise StoreError(f"{where} needs a relative Markdown, JSON, YAML or text file path "
                         "under source_root without hidden components or templates")
    try:
        if root.ref_problem(ref) or root.link_problem(ref):
            raise OSError
        kind, _, path = gate.locate(store, ref)
        if kind != "ok":
            raise OSError
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
            raise OSError
        return info.st_size
    except (OSError, ValueError, RuntimeError):
        raise StoreError(f"{where} needs a nonempty regular file under source_root, "
                         "outside memory stores and without links") from None


@refuses_unfinished_restore
def draft(store, *, states=(), decision_log=None):
    """Return proposed prefixes and paths without reading or merging sources.yaml."""
    if store.config_warning:
        raise StoreError("check the store configuration with tendmem doctor before drafting entries")
    if not all(store.config["modules"].get(k) for k in ("authority", "source-registry")):
        raise StoreError("context draft needs authority and source-registry enabled. "
                         "Review these switches with tendmem config get.")
    files = list(states)
    if decision_log is not None:
        files.append(decision_log)
    if not 1 <= len(files) <= _MAX_FILES:
        raise StoreError(f"designate 1 to {_MAX_FILES} files with --state or --decision-log")
    try:
        root = store.source_root(remote_sources=False)
        if root.problem() or root.root_link_problem():
            raise OSError
    except (OSError, ValueError, RuntimeError):
        raise StoreError("check the configured source_root directory and remove any links") from None

    entries, seen, total = [], set(), 0
    for n, (prefix, ref) in enumerate(files, 1):
        where = f"entry {n}"
        if len(prefix) > _SUBJECT["maxLength"] or not re.fullmatch(_SUBJECT["pattern"], prefix):
            raise StoreError(f"{where} needs a literal lower-case subject path without wildcards")
        if len(ref) > 512 or any(find_credentials(s) or personal_data_shapes(s) for s in (prefix, ref)):
            raise StoreError(f"{where} needs short, non-sensitive names for both prefix and path")
        if ref.casefold() in seen:
            raise StoreError(f"{where} repeats a file path. Include each file once.")
        for i, existing in enumerate(entries, 1):
            other = existing["subject_prefix"]
            if registry.prefix_matches(other, prefix) or registry.prefix_matches(prefix, other):
                raise StoreError(f"entries {i} and {n} overlap. Use separate subject subtrees.")
        seen.add(ref.casefold())
        total += _metadata(store, root, ref, where)
        if total > reader.MAX_BYTES:
            raise StoreError("choose at most 2 MiB of workspace files per draft")
        entries.append({"subject_prefix": prefix, "ref": ref, "structured": []})

    # Round-trip through the same parser a person will use during review.
    parsed, problems = registry.parse(_yaml(entries))
    if (problems or len(parsed) != len(entries)
            or any(e.inert or e.select or e.structured or e.ref != item["ref"]
                   or e.subject_prefix != item["subject_prefix"] for e, item in zip(parsed, entries))):
        raise StoreError("cannot represent these paths as local source registry entries")
    return {"advisory": True, "entries": entries, "guidance": list(_GUIDANCE)}


def _yaml(entries):
    header = "".join("# " + note + "\n" for note in _GUIDANCE)
    return header + yaml.safe_dump(entries, sort_keys=False, width=1024)


def _cmd(args):
    from .cli import _store

    if len(args.decision_log) > 1:
        raise StoreError("use --decision-log once per draft")
    log = args.decision_log[0] if args.decision_log else None
    result = draft(_store(args), states=args.state, decision_log=log)
    if args.json:
        print(json.dumps(result))
    else:
        print(_yaml(result["entries"]), end="")
    return 0


def add_parser(sub):
    parser = sub.add_parser("context", help="propose local workspace sources without reading their contents")
    commands = parser.add_subparsers(dest="context_cmd", required=True)
    command = commands.add_parser("draft", help="print a proposed sources.yaml fragment")
    command.add_argument("--state", nargs=2, action="append", metavar=("PREFIX", "REF"), default=[],
                         help="literal subject prefix and state file under source_root (repeatable)")
    command.add_argument("--decision-log", nargs=2, action="append", default=[], metavar=("PREFIX", "REF"),
                         help="literal subject prefix and decision log under source_root")
    command.add_argument("--json", action="store_true", help="return entries and review guidance as JSON")
    command.set_defaults(func=_cmd)
