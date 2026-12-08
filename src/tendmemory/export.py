"""Export bundles (docs/MODULES.md section 11, import-restore).

A bundle is one JSON file that holds everything a restore needs, so a restore
never reads the live sources (DESIGN decision 31):

- ``files``: every record file in records/, review/ and history/, as its exact
  text, keyed by its path in the store.
- ``evidence``: per record id, its sources' locators, quotes, selectors and
  span digests, and its ``confirmation`` with a digest of the claim it is
  bound to. Restore checks each record against this.
- ``config`` and ``receipts``: the exporting store's config.yaml and receipts,
  as text. Restore keeps them as digests on its own receipt; it never installs
  them, so a bundle cannot change the destination's configuration.
- ``manifest``: the exporting store's profile, scope (its audience on the file
  backend), modules, record count and a digest of every file.
- ``payload_sha256``: a digest over everything else, so a truncated or edited
  bundle is refused before anything is read from it. It is not a signature
  (SPEC section 5): anyone who can edit the bundle can recompute it.

The output is deterministic: keys are sorted, nothing depends on the clock,
the host, or an absolute path, so the same store state gives the same bytes.

Sensitive records are exported as their stubs alone, with no evidence entry.
The sensitive-sidecar module is not in this version, so there is no
``--with-sensitive`` and no sidecar content can be exported.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .recordfile import RecordFileError, file_errors, read_text, split_record_file
from .schema import record_errors
from .spans import span_digest
from .store import StoreError

FORMAT = "tendmemory-export"
FORMAT_VERSION = 1
RECORD_DIRS = ("records", "review", "history")
_EVIDENCE_KEYS = ("ref", "quote", "select", "sha256")


class ExportError(StoreError, ValueError):
    """A bundle could not be built."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def text_digest(text: str) -> str:
    return _sha(text.encode("utf-8"))


def claim_digest(claim) -> str | None:
    """The digest a confirmation is bound to: the span digest of the claim."""
    return span_digest(claim) if isinstance(claim, str) else None


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")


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


def serialize(bundle: dict) -> bytes:
    """The bundle's file form: sorted keys, ASCII, LF, a final newline."""
    return (json.dumps(bundle, sort_keys=True, ensure_ascii=True, indent=1) + "\n").encode("ascii")


def payload_digest(bundle: dict) -> str:
    return _sha(canonical({k: v for k, v in bundle.items() if k != "payload_sha256"}))


def assemble(files: dict, manifest: dict, config_text, receipts: dict) -> dict:
    """Build a bundle from record file texts keyed by store path.

    Every file must parse, since evidence is derived from it; a file that
    does not is an export error, not something to drop silently.
    """
    evidence = {}
    sensitive = 0
    for path in sorted(files):
        try:
            record, _ = split_record_file(files[path])
        except RecordFileError as exc:
            raise ExportError("%s is not a well-formed record file: %s" % (path, exc)) from None
        rid = record.get("id")
        if not isinstance(rid, str):
            raise ExportError("%s has no id" % path)
        if record.get("sensitive") and (file_errors(files[path])
                                        or record_errors(record, "minimal", authority=False)):
            # A sensitive record that is not a clean stub may hold its text
            # in the file. A default export never carries it (MODULES
            # section 11), so the export stops instead. Nothing is echoed.
            raise ExportError("%s is marked sensitive but is not a valid stub; a default export "
                              "never carries sensitive text, so nothing was exported" % path)
        entry = evidence_for(record)
        if entry is None:
            sensitive += 1
        else:
            evidence[rid] = entry
    manifest = dict(manifest)
    manifest.update({
        "records": len(files),
        "sensitive_stubs": sensitive,
        "with_sensitive": False,
        "files": {p: text_digest(t) for p, t in sorted(files.items())},
        "receipts": {p: text_digest(t) for p, t in sorted(receipts.items())},
        "config_sha256": text_digest(config_text) if isinstance(config_text, str) else None,
    })
    bundle = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "manifest": manifest,
        "files": dict(sorted(files.items())),
        "evidence": evidence,
        "config": config_text,
        "receipts": dict(sorted(receipts.items())),
    }
    bundle["payload_sha256"] = payload_digest(bundle)
    return bundle


def export_store(store) -> dict:
    """The bundle for a store's current files (working tree, not HEAD)."""
    from .store import _git

    files = {}
    for d in RECORD_DIRS:
        for p in sorted((store.root / d).glob("*.md")):
            files["%s/%s" % (d, p.name)] = read_text(p).replace("\r\n", "\n")
    receipts = {"receipts/" + p.name: read_text(p).replace("\r\n", "\n")
                for p in sorted((store.root / "receipts").glob("*.json"))}
    config_path = store.root / "config.yaml"
    config_text = read_text(config_path).replace("\r\n", "\n") if config_path.is_file() else None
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
    return assemble(files, manifest, config_text, receipts)


def _fixture_path(record: dict, name: str) -> str:
    status = record.get("status")
    return "%s/%s" % ("records" if status == "active" else "history", name)


def bundle_from_files(paths, scope=None, profile="standard", modules=None) -> dict:
    """A restore bundle from record files on disk, touching no store.

    For eval fixtures: ``paths`` is a directory (its records/, review/ and
    history/ are read, or its own *.md files when it has none of those), or a
    list of record files, such as a manifest variant's ``store`` list. An
    active record goes to records/, any other to history/, unless it came
    from one of those directories already.

    ``scope`` is the audience of the store the records are taken from, as
    (level, name). Restore refuses a bundle whose scope differs from the
    destination's. When it is not given, every record must share one scope.
    """
    if isinstance(paths, (str, Path)):
        root = Path(paths)
        if not root.is_dir():
            raise ExportError("%s is not a directory" % root)
        listed = [p for d in RECORD_DIRS for p in sorted((root / d).glob("*.md"))]
        paths = listed or sorted(root.glob("*.md"))
    files = {}
    scopes = set()
    for p in paths:
        p = Path(p)
        text = read_text(p).replace("\r\n", "\n")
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
    if not (isinstance(level, str) and isinstance(name, str) and re.match(r"^\S+$", name)):
        raise ExportError("scope must be (level, name)")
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
