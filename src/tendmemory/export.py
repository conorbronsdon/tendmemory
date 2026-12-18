"""Export bundles (docs/MODULES.md section 11, import-restore).

A bundle is one JSON file that holds everything a restore needs, so a restore
never reads the live sources (DESIGN decision 31):

- ``files``: every record file in records/, review/ and history/, keyed by
  its path in the store. An ordinary record is its exact text. A sensitive
  stub is rendered again from its validated fields, so nothing outside them
  (a YAML comment, say) can leave the store.
- ``evidence``: per record id, its sources' locators, quotes, selectors and
  span digests, and its ``confirmation`` with a digest of the claim it is
  bound to. Restore checks each record against this.
- ``config``: the exporting store's configuration, projected onto the fields
  listed in CONFIG_FIELDS. Pending requests and anything else are left out.
- ``receipts``: the receipts that wrote records, which in this version are
  ``restore`` receipts only (capture writes none, and config receipts write
  no record), projected onto RECEIPT_FIELDS.
- ``manifest``: the exporting store's profile, scope, modules, record count
  and a digest of every file and receipt.
- ``payload_sha256``: a digest over everything else, so a truncated or edited
  bundle is refused before anything is read from it. It is not a signature
  (SPEC section 5): anyone who can edit the bundle can recompute it.

The output is deterministic: keys are sorted, nothing depends on the clock,
the host, or an absolute path, so the same store state gives the same bytes.

Export refuses, naming the record: a sensitive record that is not a valid
stub, a record that is not sensitive but derives from a sensitive one, a
record with a local absolute or home-relative locator, and any credential
shape anywhere in the bundle. There is no ``--with-sensitive`` in this
version, so no sidecar entry is ever exported.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath

from .credentials import find_credentials
from .recordfile import RecordFileError, file_errors, read_text, render_record_file, split_record_file
from .schema import record_errors
from .spans import span_digest
from .store import StoreError

FORMAT = "tendmemory-export"
FORMAT_VERSION = 1
RECORD_DIRS = ("records", "review", "history")
_EVIDENCE_KEYS = ("ref", "quote", "select", "sha256")
CONFIG_FIELDS = ("spec_version", "profile", "scope", "principal", "writers", "import", "modules",
                 "review_days")
RECEIPT_FIELDS = ("kind", "seq", "at", "by", "bundle_sha256", "exported_from", "bundle_files",
                  "bundle_config_sha256", "bundle_receipts", "written", "rewritten",
                  "inert_confirmations", "confirmations", "fixture")
RECEIPT_PATH = re.compile(r"^receipts/[0-9]{6}-[0-9]{8}T[0-9]{6}Z-restore\.json$")
# A locator that names a place on this machine: POSIX or home-relative
# paths, drive letters, UNC paths and file URLs.
_LOCAL = re.compile(r"^(?:/|~|\\\\|[A-Za-z]:[\\/]|file:)", re.IGNORECASE)
_LOCATOR_KEYS = ("ref", "source_ref", "locator")
# A scope level or name, wherever a scope appears in a bundle, its manifest,
# its config or a receipt: lowercase letters, digits, dot, underscore and
# hyphen, starting with a letter or digit. Nothing else passes, so no
# whitespace, separator, control character or path can ride in a scope.
SCOPE_PART = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class ExportError(StoreError, ValueError):
    """A bundle could not be built."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def text_digest(text: str) -> str:
    return _sha(text.encode("utf-8"))


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def value_digest(value) -> str:
    return _sha(canonical(value))


def scope_problems(scope, what="scope") -> list:
    """Why a scope is not a level and a name that both match SCOPE_PART."""
    if not (isinstance(scope, dict) and set(scope) == {"level", "name"}):
        return ["%s must be exactly a level and a name" % what]
    bad = [k for k in ("level", "name") if not (isinstance(scope[k], str) and SCOPE_PART.fullmatch(scope[k]))]
    if bad:
        return ["%s %s must match %s" % (what, " and ".join(bad), SCOPE_PART.pattern)]
    return []


def record_scope_problems(record) -> list:
    """A record's own scope, when it has one, under the same strict rule."""
    if not isinstance(record, dict) or "scope" not in record:
        return []
    return scope_problems(record["scope"], "the record's scope")


def claim_digest(claim) -> str | None:
    """The digest a confirmation is bound to: the span digest of the claim."""
    return span_digest(claim) if isinstance(claim, str) else None


# ------------------------------------------------------------- record rules

def local_locators(record) -> list:
    """Field paths of locators that name a place on this machine."""
    found = []

    def walk(value, path):
        if isinstance(value, dict):
            for k, v in value.items():
                if k in _LOCATOR_KEYS and isinstance(v, str) and _LOCAL.match(v):
                    found.append("/".join(path + (str(k),)))
                walk(v, path + (str(k),))
        elif isinstance(value, list):
            for i, v in enumerate(value):
                walk(v, path + (str(i),))

    walk(record, ())
    return found


def sensitive_descendants(records: dict) -> list:
    """(id, parent id) for each record that is not sensitive but names a
    sensitive record in derived_from. SPEC section 2, writer rule 6, makes
    such a record sensitive; one that is not would carry derived text."""
    out = []
    for rid in sorted(records):
        record = records[rid]
        if record.get("sensitive"):
            continue
        parents = record.get("derived_from")
        for pid in parents if isinstance(parents, list) else []:
            parent = records.get(pid) if isinstance(pid, str) else None
            if isinstance(parent, dict) and parent.get("sensitive"):
                out.append((rid, pid))
    return out


def stub_problems(text: str, record: dict) -> list:
    return file_errors(text) + record_errors(record, "minimal", authority=False)


def evidence_for(record: dict) -> dict | None:
    """The evidence entry for one parsed record, or None for a sensitive stub.

    Only what the record itself carries: this version has no apply receipts
    holding a claim digest, so the digest a confirmation is bound to is
    computed here from the stored claim.
    """
    if record.get("sensitive"):
        return None
    sources = record.get("sources")
    entry = {"sources": []}
    for s in sources if isinstance(sources, list) else []:
        if isinstance(s, dict):
            entry["sources"].append({k: s[k] for k in _EVIDENCE_KEYS if k in s})
        else:
            entry["sources"].append({})
    conf = record.get("confirmation")
    if isinstance(conf, dict):
        entry["confirmation"] = dict(conf, claim_sha256=claim_digest(record.get("claim")))
    return entry


# ------------------------------------------------------- config, receipts

def project_config(config) -> dict | None:
    if not isinstance(config, dict):
        return None
    return {k: copy.deepcopy(config[k]) for k in CONFIG_FIELDS if k in config}


def config_problems(config) -> list:
    """Why a bundle's projected config is not one this version writes."""
    from . import config as cfg

    if config is None:
        return []
    if not isinstance(config, dict):
        return ["config is not a mapping"]
    problems = ["unknown config field"] if set(config) - set(CONFIG_FIELDS) else []
    if "profile" in config and config["profile"] not in cfg.PROFILES:
        problems.append("unknown profile")
    if config.get("scope") is not None:
        problems += scope_problems(config["scope"])
    for key in ("principal", "spec_version"):
        if key in config and not isinstance(config[key], str):
            problems.append("%s must be a string" % key)
    if "writers" in config and config["writers"] not in cfg.WRITERS:
        problems.append("unknown writers value")
    imp = config.get("import")
    if imp is not None and not (isinstance(imp, dict) and set(imp) == {"mode"}
                                and imp["mode"] in cfg.IMPORT_MODES):
        problems.append("import must be a known mode")
    mods = config.get("modules")
    if mods is not None and not (isinstance(mods, dict) and set(mods) <= set(cfg.MODULES)
                                 and all(isinstance(v, bool) for v in mods.values())):
        problems.append("modules must be known names with true or false")
    days = config.get("review_days")
    if days is not None and not (isinstance(days, dict) and all(
            isinstance(row, dict) and all(isinstance(n, int) and not isinstance(n, bool) for n in row.values())
            for row in days.values())):
        problems.append("review_days must hold whole numbers")
    return problems


EXPORTED_FROM_FIELDS = ("source", "profile", "scope", "head")
_SOURCES = ("store", "files")
_HEAD = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def exported_from(manifest) -> dict:
    """What a restore receipt records about the bundle's origin: the
    manifest's source, profile, scope and head, and nothing else."""
    m = manifest if isinstance(manifest, dict) else {}
    out = {k: copy.deepcopy(m.get(k)) for k in EXPORTED_FROM_FIELDS}
    if isinstance(out["scope"], dict):
        out["scope"] = {k: out["scope"].get(k) for k in ("level", "name")}
    return out


def exported_from_problems(value) -> list:
    """Why an exported_from value is not one this version writes. A value
    that names a place on a machine is refused by the rule for locators."""
    from . import config as cfg

    if not (isinstance(value, dict) and set(value) == set(EXPORTED_FROM_FIELDS)):
        return ["exported_from must hold exactly %s" % ", ".join(EXPORTED_FROM_FIELDS)]
    problems = []
    if value["source"] not in _SOURCES:
        problems.append("source must be store or files")
    if value["profile"] not in cfg.PROFILES:
        problems.append("unknown profile")
    problems += scope_problems(value["scope"])
    head = value["head"]
    if head is not None and not (isinstance(head, str) and _HEAD.fullmatch(head)):
        problems.append("head must be a commit id or null")
    return problems


def project_receipt(receipt) -> dict:
    return {k: copy.deepcopy(receipt[k]) for k in RECEIPT_FIELDS if k in receipt}


def receipt_problems(path, receipt) -> list:
    if not (isinstance(path, str) and RECEIPT_PATH.fullmatch(path)):
        return ["a receipt path is not receipts/<seq>-<time>-restore.json"]
    if not isinstance(receipt, dict) or receipt.get("kind") != "restore":
        return ["%s is not a restore receipt" % path]
    if set(receipt) - set(RECEIPT_FIELDS):
        return ["%s has fields a restore receipt does not have" % path]
    if not isinstance(receipt.get("seq"), int) or not isinstance(receipt.get("at"), str):
        return ["%s has no sequence number or time" % path]
    if "exported_from" in receipt:
        problems = exported_from_problems(receipt["exported_from"])
        if problems:
            return ["%s: exported_from: %s" % (path, "; ".join(problems))]
    return []


# ------------------------------------------------------------- the bundle

def strings_with_credentials(value, path=()) -> list:
    """Top-level sections of the bundle where a credential shape appears in
    any key or string. The match and the exact location are never named, as
    a key can carry the credential itself."""
    found = set()

    def walk(v, top):
        if isinstance(v, dict):
            for k, x in v.items():
                if isinstance(k, str) and find_credentials(k):
                    found.add(top)
                walk(x, top)
        elif isinstance(v, list):
            for x in v:
                walk(x, top)
        elif isinstance(v, str) and find_credentials(v):
            found.add(top)

    if isinstance(value, dict):
        for k, v in value.items():
            top = k if isinstance(k, str) and not find_credentials(k) else "a top-level key"
            if top != k:
                found.add(top)
            walk(v, top)
    else:
        walk(value, "bundle")
    return sorted(found)


def serialize(bundle: dict) -> bytes:
    """The bundle's file form: sorted keys, ASCII, LF, a final newline."""
    return (json.dumps(bundle, sort_keys=True, ensure_ascii=True, indent=1) + "\n").encode("ascii")


def payload_digest(bundle: dict) -> str:
    return _sha(canonical({k: v for k, v in bundle.items() if k != "payload_sha256"}))


def assemble(files: dict, manifest: dict, config, receipts: dict) -> dict:
    """Build a bundle from record file texts keyed by store path.

    Every file must parse, since evidence is derived from it; a file that
    does not is an export error, not something to drop silently.
    """
    out_files, evidence, records = {}, {}, {}
    sensitive = 0
    for path in sorted(files):
        try:
            record, _ = split_record_file(files[path])
        except RecordFileError as exc:
            raise ExportError("%s is not a well-formed record file: %s" % (path, exc)) from None
        rid = record.get("id")
        if not isinstance(rid, str):
            raise ExportError("%s has no id" % path)
        if record.get("sensitive"):
            if stub_problems(files[path], record):
                # A sensitive record that is not a clean stub may hold its
                # text in the file. A default export never carries it.
                raise ExportError("%s is marked sensitive but is not a valid stub; a default export "
                                  "never carries sensitive text, so nothing was exported" % rid)
            out_files[path] = render_record_file(record, "")
            sensitive += 1
        else:
            out_files[path] = files[path]
            evidence[rid] = evidence_for(record)
        bad_scope = record_scope_problems(record)
        if bad_scope:
            raise ExportError("record %s: %s; nothing was exported" % (rid, "; ".join(bad_scope)))
        local = local_locators(record)
        if local:
            raise ExportError("record %s has a locator that names a place on this machine (%s); "
                              "nothing was exported" % (rid, ", ".join(local)))
        records[rid] = record
    for rid, pid in sensitive_descendants(records):
        raise ExportError("record %s is not sensitive but derives from the sensitive parent %s; "
                          "nothing was exported" % (rid, pid))
    config = project_config(config)
    problems = config_problems(config)
    if problems:
        raise ExportError("the configuration cannot be exported: %s" % "; ".join(problems))
    receipts = {p: project_receipt(r) for p, r in sorted(receipts.items())}
    for p, r in receipts.items():
        problems = receipt_problems(p, r)
        if problems:
            raise ExportError("; ".join(problems))
    problems = exported_from_problems(exported_from(manifest))
    if problems:
        raise ExportError("the store's source, profile, scope or head cannot be exported: %s"
                          % "; ".join(problems))
    manifest = dict(manifest)
    manifest.update({
        "records": len(out_files),
        "sensitive_stubs": sensitive,
        "with_sensitive": False,
        "files": {p: text_digest(t) for p, t in sorted(out_files.items())},
        "receipts": {p: value_digest(r) for p, r in receipts.items()},
        "config_sha256": value_digest(config) if config is not None else None,
    })
    bundle = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "manifest": manifest,
        "files": dict(sorted(out_files.items())),
        "evidence": evidence,
        "config": config,
        "receipts": receipts,
    }
    where = strings_with_credentials(bundle)
    if where:
        raise ExportError("credential-shaped content in the bundle (%s); nothing was exported"
                          % ", ".join(where))
    bundle["payload_sha256"] = payload_digest(bundle)
    return bundle


def export_store(store) -> dict:
    """The bundle for a store's current files (working tree, not HEAD)."""
    from .store import UNPARSED, _git

    files = {}
    for d in RECORD_DIRS:
        base = store.root / d
        if os.path.lexists(base) and store._crosses_a_link(base / ".gitkeep"):
            raise ExportError("%s is not a plain record directory" % d)
        for p in sorted(base.glob("*.md")):
            try:
                files["%s/%s" % (d, p.name)] = store._read_record_text(p).replace("\r\n", "\n")
            except (OSError, UnicodeError):
                raise ExportError("cannot export unreadable or linked record %s/%s" % (d, p.name)) from None
    receipts = {}
    for p in sorted((store.root / "receipts").glob("*.json")):
        data = store._read_receipt(p)
        if data is UNPARSED:
            # Not a regular file reached through no link, or does not parse.
            raise ExportError("receipt %s is not readable JSON" % p.name)
        if isinstance(data, dict) and data.get("kind") == "restore":
            receipts["receipts/" + p.name] = data
    head = _git(store.root, "rev-parse", "--verify", "-q", "HEAD", check=False).stdout.strip() or None
    cfg_ = store.config
    manifest = {
        "spec_version": cfg_.get("spec_version"),
        "profile": cfg_.get("profile"),
        "scope": dict(cfg_.get("scope") or {}),
        "modules": dict(sorted((cfg_.get("modules") or {}).items())),
        "config_receipted": store.config_warning is None,
        "head": head,
        "source": "store",
    }
    return assemble(files, manifest, cfg_, receipts)


def _fixture_path(record: dict, name: str) -> str:
    status = record.get("status")
    return "%s/%s" % ("records" if status == "active" else "history", name)


def bundle_from_files(paths, scope=None, profile="standard", modules=None) -> dict:
    """A restore bundle from record files on disk, touching no store.

    ``paths`` is a directory (its records/, review/ and history/ are read, or
    its own *.md files when it has none of those), or a list of record files.
    An active record goes to records/, any other to history/, unless it came
    from one of those directories already.

    ``scope`` is the scope of the store the records are taken from, as
    (level, name). A record without its own scope keeps this one when it is
    restored. When it is not given, every record must share one scope.
    """
    if isinstance(paths, (str, Path)):
        root = Path(paths)
        if not root.is_dir():
            raise ExportError("%s is not a directory" % root)
        listed = [p for d in RECORD_DIRS for p in sorted((root / d).glob("*.md"))]
        paths = listed or sorted(root.glob("*.md"))
    return bundle_from_texts([(Path(p), read_text(p)) for p in paths], scope=scope, profile=profile,
                             modules=modules)


def bundle_from_texts(entries, scope=None, profile="standard", modules=None) -> dict:
    """bundle_from_files over texts already read: ``entries`` is a list of
    (path, text). Only the path's file name and parent directory name are
    used, to place the record; nothing is read from disk."""
    files = {}
    scopes = set()
    for p, text in entries:
        p = PurePosixPath(Path(p).as_posix())
        text = text.replace("\r\n", "\n")
        try:
            record, _ = split_record_file(text)
        except RecordFileError as exc:
            raise ExportError("%s is not a well-formed record file: %s" % (p.name, exc)) from None
        parent = p.parent.name
        key = "%s/%s" % (parent, p.name) if parent in RECORD_DIRS else _fixture_path(record, p.name)
        if key in files:
            raise ExportError("two files map to %s" % key)
        files[key] = text
        sc = record.get("scope")
        if isinstance(sc, dict):
            scopes.add((sc.get("level"), sc.get("name")))
    if scope is None:
        if len(scopes) != 1:
            raise ExportError("the records span %d scopes; pass scope=(level, name) for the "
                              "store they are restored into" % len(scopes))
        scope = scopes.pop()
    level, name = scope
    if scope_problems({"level": level, "name": name}):
        raise ExportError("; ".join(scope_problems({"level": level, "name": name})))
    from . import SPEC_VERSION
    from .config import preset_modules

    manifest = {
        "spec_version": SPEC_VERSION,
        "profile": profile,
        "scope": {"level": level, "name": name},
        "modules": dict(sorted((modules or preset_modules(profile)).items())),
        "config_receipted": False,
        "head": None,
        "source": "files",
    }
    return assemble(files, manifest, None, {})
