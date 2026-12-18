"""Review one old, ambiguous JSON-path digest at a time.

A matching display digest says nothing about the original type. Binding
affirms a type now, through a separate human decision and gated apply.
No renewal, inference from a quote, or change to the claim or its class.
"""
from __future__ import annotations

import hashlib
import json
import os

from . import selectors
from .credentials import credential_findings, find_credentials
from .eligibility import eligibility_reasons
from .proposals import BIND_TYPES, digest, record_file, valid_binding
from .reader import is_local_ref, is_remote_ref
from .recordfile import parsed_file_errors, split_record_file
from .sidecar import capture_text, personal_data_shapes
from .store import RECORD_DIRS, StoreError, refuses_unfinished_restore

NOTICE = ("The original type is unknown. Check the claim and source history before choosing "
          "the current type. Leave uncertain values unverified.")
_CHANGED = "source, record or type differs from the preview. Run tendmem bind-json ID again"


def _ordinary(store, rid):
    """Do not follow successors, open sidecars or fetch remote evidence."""
    directory, path = record_file(store, rid)
    problem = "bind-json needs one active, ordinary value record with agent-report sources"
    if (directory != "records" or not rid.isprintable()
            or sum(os.path.lexists(store.root / d / path.name) for d in RECORD_DIRS) != 1):
        raise StoreError(problem)
    try:
        raw = path.read_bytes()
        record, body = split_record_file(raw.decode("utf-8"))
        if (record.get("id") != rid or record.get("sensitive") or record.get("status") != "active"
                or record.get("mode") != "value" or record.get("authority") != "agent_report"
                or record.get("derived_from") or record.get("confirmation")
                or parsed_file_errors(record, body) or store._validate_for_profile(record)
                or eligibility_reasons(record, store.today(), store._parent, False)
                or any(s.get("authority") != "agent_report" or is_remote_ref(s.get("ref"))
                       for s in record["sources"])
                or credential_findings(record, body)
                or any(personal_data_shapes(t) for t in capture_text(record, body))):
            raise StoreError(problem)
    except (OSError, ValueError, TypeError, RecursionError):
        raise StoreError(problem) from None
    return record, hashlib.sha256(raw).hexdigest()


def _candidate(store, record, base, index):
    from .gate import locate

    if not 0 <= index < len(record["sources"]):
        return None
    source = record["sources"][index]
    selector, ref = source.get("select") or {}, source.get("ref")
    if (selector.get("kind") != "json_path" or not is_local_ref(ref) or not source.get("sha256")
            or locate(store, ref)[0] != "ok"):
        return None
    root = store.source_root(remote_sources=False)
    if root.link_problem(ref):
        return None
    read = root.read(ref)
    if not read.ok:
        return None
    selected = selectors.select(read.text, selector, ref)
    if (not selected.ok or not selected.legacy_digest(source["sha256"])
            or ("quote" in source and source["quote"] != selected.span)
            or find_credentials(selected.span) or personal_data_shapes(selected.span)):
        return None
    # Use the exact stored locator and selector. Never commit the live value.
    evidence = {"ref": ref, "select": selector, "sha256": selected.sha256}
    binding = {"source": index, "type": selected.value_type}
    binding["preview_sha256"] = digest({"action": "bind-json", "base": base, "source": index,
                                        "root": root.root.as_posix(), "type": selected.value_type,
                                        "evidence": evidence})
    return {"action": "amend", "target": record["id"], "base_sha256": base,
            "bind_json": binding, "evidence": [evidence]}


@refuses_unfinished_restore
def preview(store, rid):
    record, base = _ordinary(store, rid)
    rows = []
    for index in range(len(record["sources"])):
        candidate = _candidate(store, record, base, index)
        if candidate:
            source = record["sources"][index]
            rows.append(dict(candidate["bind_json"], ref=source["ref"], select=source["select"]))
    return {"id": rid, "sources": rows, "notice": NOTICE}


def checked(store, item):
    """Rebuild the candidate for gate, review and write planning alike."""
    binding = item["bind_json"]
    if not valid_binding(binding):
        raise StoreError("invalid JSON type binding")
    record, base = _ordinary(store, item["target"])
    index = binding["source"]
    candidate = _candidate(store, record, base, index)
    evidence = item.get("evidence") or []
    if (not candidate or base != item["base_sha256"] or binding != candidate["bind_json"]
            or len(evidence) != 1 or "quote" in evidence[0]
            or any(evidence[0].get(k) != v for k, v in candidate["evidence"][0].items())):
        raise StoreError(_CHANGED)
    sources = list(record["sources"])
    sources[index] = dict(sources[index], sha256=candidate["evidence"][0]["sha256"])
    updated = dict(record, sources=sources)
    if store.stamp_authority(updated) != updated:
        raise StoreError("binding would change authority. Review the record separately")
    return updated


def propose(store, rid, index, kind, preview_sha256):
    from .curate import write_request_run

    def proposal():
        # Recheck under the store lock. Bind one source per reviewed run.
        wanted = {"source": index, "type": kind, "preview_sha256": preview_sha256}
        if not valid_binding(wanted):
            raise StoreError("--propose requires --source INDEX --type TYPE --preview SHA256")
        record, base = _ordinary(store, rid)
        item = _candidate(store, record, base, index)
        if not item or item["bind_json"] != wanted:
            raise StoreError(_CHANGED)
        return item

    return write_request_run(store, "propose", proposal)


def summary(item):
    binding = item["bind_json"]
    return f'Bind {item["target"]} source {binding["source"]} as {binding["type"]}. Keep the review date.'


def confirm(store, item, confirm_as_person):
    from .person import require_person

    checked(store, item)
    binding = item["bind_json"]
    phrase = f'{item["target"]} source {binding["source"]} {binding["type"]}'
    source = item["evidence"][0]
    detail = json.dumps({"ref": source["ref"], "select": source["select"]}, sort_keys=True)
    require_person(confirm_as_person, phrase, "Accepting this source amendment",
                   detail=f"{NOTICE}\n{summary(item)}\n{detail}", consequence="binds the current value type")


def _command(args):
    from .cli import _json_out, _store

    store = _store(args)
    if args.propose:
        result = propose(store, args.id, args.source, args.type, args.preview)
        if args.json:
            _json_out({"run": result.run, "item": result.items[0]["id"]})
        else:
            print("Proposed one amendment. Review it with tendmem review " + result.run)
        return 0
    if any(v is not None for v in (args.source, args.type, args.preview)):
        raise StoreError("to stage a reviewed amendment, include --propose")
    result = preview(store, args.id)
    if args.json:
        _json_out(result)
    elif not result["sources"]:
        print("No matching legacy JSON-path sources. Inspect tendmem check --json for other issues.")
    else:
        print(NOTICE)
        print("Run the proposal command from the store directory only after inspecting the source.")
        for row in result["sources"]:
            detail = json.dumps({"ref": row["ref"], "select": row["select"]}, sort_keys=True)
            print(f'Source {row["source"]} (zero-based) · {row["type"]} · {detail}')
            print(f'tendmem bind-json {args.id} --propose --source {row["source"]} '
                  f'--type {row["type"]} --preview {row["preview_sha256"]}')
    return 0


def add_parser(sub):
    parser = sub.add_parser("bind-json", help="preview or propose binding one ambiguous legacy JSON/YAML value type")
    parser.add_argument("id", help="exact active record id")
    parser.add_argument("--propose", action="store_true", help="stage one amendment for human review")
    parser.add_argument("--source", type=int, metavar="INDEX", help="zero-based source index from preview")
    parser.add_argument("--type", choices=BIND_TYPES, help="the type to review")
    parser.add_argument("--preview", metavar="SHA256", help="digest from this source's preview")
    parser.add_argument("--json", action="store_true")
    parser.set_defaults(func=_command)
