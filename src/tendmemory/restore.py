"""Restore a bundle into an empty store (docs/MODULES.md section 11).

Restore loads this tool's own export. It never reads the live sources: every
check runs against the evidence the bundle carries (DESIGN decision 31).

Order of work, all or nothing:

1. The bundle is verified as a whole before any record is read from it: its
   shape, its payload digest, the record count, and the digest of every file.
   A truncated or edited bundle stops here.
2. Every record is checked in memory, exactly as a read checks a file (the
   file rules, the core schema, id equal to the file name, real dates), plus
   what restore adds: the path is ``records|review|history/<id>.md`` and
   nothing else, no credential shapes, the evidence entry equals what the
   record carries, a confirmation's claim digest matches the claim, one
   active record per subject and scope, and the authority guard below.
3. Only then is anything written: files are staged under the store's .git
   directory, moved into place, and committed as one commit with one
   receipt. Any failure removes everything this restore put in the work
   tree and the index, so the store is left as it was.

The authority guard. A bundle's stamps are the most a record can claim, never
proof of it. For each source the guard takes the stored stamp and lowers it
by everything the kernel can check from the bundle alone: a locator with a URL
scheme is untrusted, the destination's authority module must be on for a top
class, and a top class needs its quote and a claim that is verbatim in it or
confirmed. A record's stored authority must not be higher than the weakest of
those classes and of its derived_from parents, which must be in the bundle.
A bundle that fails this is refused. A record that passes is written as it
was exported; the read path then recomputes its class with no stamp taken as
verification, exactly as for a hand-written file (IMPLEMENTATION.md choice
19), so a restore can never make a record read higher than a file on disk
would.
"""
from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import authority as auth
from .credentials import credential_findings
from .export import FORMAT, FORMAT_VERSION, claim_digest, evidence_for, payload_digest, text_digest
from .recordfile import RecordFileError, file_errors, render_record_file, split_record_file
from .schema import record_errors
from .spans import span_digest
from .store import StoreError

_TOP_KEYS = {"format", "format_version", "manifest", "files", "evidence", "config", "receipts",
             "payload_sha256"}
_PATH = re.compile(r"^(records|review|history)/([^/\\]+)\.md$")
ACTIVE_DIRS = ("records", "review")


def _store_mod():
    from . import store

    return store


class RestoreRefused(StoreError, ValueError):
    """The bundle or the destination was refused. Nothing was written."""


@dataclass
class Planned:
    dir: str
    id: str
    record: dict
    body: str
    rewritten: list
    checked: bool


@dataclass
class RestoreResult:
    bundle_sha256: str
    restored: list
    rewritten: dict
    checked: list
    not_checked: list
    sensitive_unchecked: list
    below_profile: list
    read: dict = field(default_factory=dict)
    commit: str | None = None

    def withheld(self) -> dict:
        return {i: r["reasons"] for i, r in self.read.items() if not r["served"]}

    def capped(self) -> list:
        """Records whose stored class is above what a read recomputes now."""
        return sorted(i for i, r in self.read.items()
                      if any("higher than the recomputed" in x for x in r["reasons"]))


def _refuse(msg):
    raise RestoreRefused(msg)


def _path_label(path) -> str:
    """How a bad bundle path is named: a digest, never the path itself."""
    data = path.encode("utf-8", "replace") if isinstance(path, str) else repr(path).encode()
    return "path sha256 %s" % text_digest(data.decode("utf-8", "replace"))[:12]


# ----------------------------------------------------------------- bundle

def read_bundle(data) -> dict:
    """Parse and verify a bundle given as bytes, a file path, or a parsed dict."""
    if isinstance(data, (str, os.PathLike)):
        try:
            data = Path(data).read_bytes()
        except OSError as exc:
            _refuse("could not read the bundle: %s" % (exc.strerror or type(exc).__name__))
    if isinstance(data, (bytes, bytearray)):
        try:
            data = json.loads(bytes(data).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            _refuse("the bundle is not complete JSON (truncated or not a bundle); nothing was written")
    bundle = data
    if not isinstance(bundle, dict) or set(bundle) != _TOP_KEYS:
        _refuse("the bundle does not have the export's shape; nothing was written")
    if bundle["format"] != FORMAT or bundle["format_version"] != FORMAT_VERSION:
        _refuse("not a %s version %d bundle" % (FORMAT, FORMAT_VERSION))
    if bundle["payload_sha256"] != payload_digest(bundle):
        _refuse("the bundle's payload digest does not match its content (truncated or edited); "
                "nothing was written")
    m, files, receipts = bundle["manifest"], bundle["files"], bundle["receipts"]
    if not (isinstance(m, dict) and isinstance(files, dict) and isinstance(receipts, dict)
            and isinstance(bundle["evidence"], dict)):
        _refuse("the bundle's manifest, files, evidence or receipts are malformed")
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in list(files.items()) + list(receipts.items())):
        _refuse("bundle files must map paths to text")
    if m.get("records") != len(files):
        _refuse("the manifest lists %r records and the bundle holds %d; nothing was written"
                % (m.get("records"), len(files)))
    if m.get("files") != {p: text_digest(t) for p, t in files.items()}:
        _refuse("the bundle's files do not match the manifest's digests; nothing was written")
    if m.get("receipts") != {p: text_digest(t) for p, t in receipts.items()}:
        _refuse("the bundle's receipts do not match the manifest's digests")
    config = bundle["config"]
    if config is not None and (not isinstance(config, str) or m.get("config_sha256") != text_digest(config)):
        _refuse("the bundle's config does not match the manifest's digest")
    scope = m.get("scope")
    if not (isinstance(scope, dict) and isinstance(scope.get("level"), str)
            and isinstance(scope.get("name"), str)):
        _refuse("the manifest names no exporting scope, so restore cannot tell whether it "
                "would widen the audience")
    return bundle


# --------------------------------------------------------- authority guard

def bundle_source_class(source, claim, authority_on: bool, confirmed: bool, sensitive: bool) -> str:
    """The most a source can be, judged from the bundle alone.

    The stored stamp is taken as a ceiling and lowered by every check the
    kernel can run without the source itself. On a sensitive stub the source
    carries no locator or quote (they live in the sidecar), so only the stamp
    and the authority module apply.
    """
    if not isinstance(source, dict):
        return "untrusted"
    stored = source.get("authority", "agent_report")
    if not isinstance(stored, str) or stored not in auth.RANK:
        return "untrusted"
    if sensitive:
        if stored in auth.TOP_CLASSES and not authority_on:
            return "agent_report"
        return stored
    ref, quote = source.get("ref", ""), source.get("quote")
    if not isinstance(ref, str) or (quote is not None and not isinstance(quote, str)):
        return "untrusted"
    channel = auth.CHANNEL_EXTERNAL if stored == "untrusted" else auth.CHANNEL_AGENT
    claimed = auth.Verification(registry_match=stored == "system_of_record",
                                principal_quote=stored == "principal_statement")
    kernel = auth.stamp_source(ref, channel, quote, claim if isinstance(claim, str) else "",
                               claimed, authority_on, confirmed)
    return auth.weakest([stored, kernel])


def bundle_class(record: dict, lookup, authority_on: bool, _seen=frozenset()) -> str:
    """Weakest of a record's bundle source classes and its parents' classes,
    each parent capped by its own stored authority. Fails closed."""
    rid = record.get("id")
    if not isinstance(rid, str) or rid in _seen:
        return "untrusted"
    seen = _seen | {rid}
    sources = record.get("sources")
    if not isinstance(sources, list) or not sources:
        return "untrusted"
    confirmed = isinstance(record.get("confirmation"), dict)
    sensitive = record.get("sensitive") is True
    classes = [bundle_source_class(s, record.get("claim"), authority_on, confirmed, sensitive)
               for s in sources]
    parents = record.get("derived_from") or []
    if not isinstance(parents, list):
        return "untrusted"
    for pid in parents:
        parent = lookup(pid)
        if not isinstance(parent, dict):
            classes.append("untrusted")
            continue
        pcls = [bundle_class(parent, lookup, authority_on, seen)]
        stored = parent.get("authority")
        if stored is not None:
            pcls.append(stored if stored in auth.RANK else "untrusted")
        classes.append(auth.weakest(pcls))
    return auth.weakest(classes)


def authority_guard(record: dict, lookup, authority_on: bool) -> list:
    """Reasons the record's stored authority exceeds its bundled evidence."""
    recomputed = bundle_class(record, lookup, authority_on)
    reasons = []
    try:
        auth.check_stored(record.get("authority"), recomputed)
    except auth.AuthorityError as exc:
        reasons.append("%s (from the bundled evidence)" % exc)
    stamped = copy.deepcopy(record)
    for s in stamped.get("sources") or []:
        if isinstance(s, dict):
            s["authority"] = bundle_source_class(
                s, record.get("claim"), authority_on, isinstance(record.get("confirmation"), dict),
                record.get("sensitive") is True)
    stamped["authority"] = auth.weakest([recomputed] + (
        [record["authority"]] if record.get("authority") in auth.RANK else []))
    if record_errors(stamped, "minimal", authority=False):
        reasons.append("fails the core schema with authority recomputed from the bundle as %s"
                       % recomputed)
    return reasons


# ------------------------------------------------------------------- plan

def _digest_checked(record: dict) -> bool:
    """True when every source carries a quote whose span digest the bundle
    lets restore recompute. A source with no quote, or a selector whose
    digest is over a span the bundle does not carry, cannot be checked."""
    sources = record.get("sources")
    if not isinstance(sources, list) or not sources:
        return False
    for s in sources:
        if not (isinstance(s, dict) and isinstance(s.get("quote"), str)
                and isinstance(s.get("sha256"), str) and span_digest(s["quote"]) == s["sha256"]):
            return False
    return True


def plan(bundle: dict, config: dict, at: str) -> list:
    """Check every record and return what restore would write. Writes nothing."""
    store = _store_mod()
    authority_on = bool(config["modules"].get("authority"))
    parsed = {}
    for path in sorted(bundle["files"]):
        m = _PATH.match(path) if isinstance(path, str) else None
        if not m:
            _refuse("a bundle file is not at records|review|history/<id>.md (%s); nothing was "
                    "written" % _path_label(path))
        d, rid = m.group(1), m.group(2)
        if not store.valid_id(rid) or store.unsafe_id(rid):
            _refuse("a bundle file name is not a usable record id (%s); nothing was written"
                    % _path_label(path))
        if rid in parsed:
            _refuse("record %s appears twice in the bundle" % rid)
        text = bundle["files"][path]
        try:
            record, body = split_record_file(text)
        except RecordFileError as exc:
            _refuse("%s: %s" % (path, exc))
        found = credential_findings(record, body)
        if found:
            _refuse("%s: credential-shaped content in %s; nothing was written"
                    % (path, ", ".join(sorted({w for w, _ in found}))))
        errors = file_errors(text)
        if errors:
            _refuse("%s: %s" % (path, "; ".join(errors)))
        if record.get("id") != rid:
            _refuse("%s: the file name does not equal the record's id" % path)
        errors = record_errors(record, "minimal", authority=False) + store.impossible_dates(record)
        if errors:
            _refuse("%s fails the core schema: %s" % (path, "; ".join(errors)))
        status = record.get("status")
        if (d in ACTIVE_DIRS) != (status == "active"):
            _refuse("%s: a %s record cannot be in %s/" % (path, status, d))
        parsed[rid] = (d, record, body)

    evidence = bundle["evidence"]
    expected_ids = {rid for rid, (_, r, _) in parsed.items() if r.get("sensitive") is not True}
    if set(evidence) != expected_ids:
        _refuse("the bundle's evidence does not cover exactly its non-sensitive records")
    for rid in sorted(parsed):
        _, record, _ = parsed[rid]
        conf = record.get("confirmation")
        if record.get("sensitive") is True or not isinstance(conf, dict):
            continue
        bound = evidence[rid].get("confirmation") if isinstance(evidence[rid], dict) else None
        if not isinstance(bound, dict) or bound.get("claim_sha256") != claim_digest(record.get("claim")):
            _refuse("%s: its confirmation is not bound to its claim in the bundled evidence" % rid)
    for rid in sorted(expected_ids):
        if evidence[rid] != evidence_for(parsed[rid][1]):
            _refuse("%s: the bundled evidence does not match the record" % rid)

    holders = {}
    scope = config["scope"]
    for rid in sorted(parsed):
        d, record, _ = parsed[rid]
        if d in ACTIVE_DIRS and record.get("status") == "active" and isinstance(record.get("subject"), str):
            sc = record.get("scope") if isinstance(record.get("scope"), dict) else scope
            key = (record["subject"], sc.get("level"), sc.get("name"))
            if key in holders:
                _refuse("records %s and %s are both active on one subject in one scope"
                        % (holders[key], rid))
            holders[key] = rid

    def lookup(pid):
        hit = parsed.get(pid) if isinstance(pid, str) else None
        return hit[1] if hit else None

    out = []
    for rid in sorted(parsed):
        d, record, body = parsed[rid]
        for pid in record.get("derived_from") or []:
            if lookup(pid) is None:
                _refuse("%s: derived_from parent %s is not in the bundle" % (rid, pid))
        reasons = authority_guard(record, lookup, authority_on)
        if reasons:
            _refuse("%s: %s; nothing was written" % (rid, "; ".join(reasons)))
        out.append(_rewrite(d, rid, record, body, at))
    return out


def _rewrite(d, rid, record, body, at) -> Planned:
    """DESIGN section 4, review dates, the restore row. next_review is kept;
    only last_verified is written."""
    new = copy.deepcopy(record)
    review = new.get("review")
    before = copy.deepcopy(review.get("last_verified")) if isinstance(review, dict) else None
    checked = False
    if record.get("sensitive") is True:
        lv = {"basis": "unchecked"}
    elif _digest_checked(record):
        lv, checked = {"at": at, "basis": "export"}, True
    else:
        lv = None
    if lv is not None:
        new.setdefault("review", {})["last_verified"] = lv
    elif isinstance(review, dict):
        review.pop("last_verified", None)
    after = new.get("review", {}).get("last_verified") if isinstance(new.get("review"), dict) else None
    rewritten = ["review.last_verified"] if before != after else []
    return Planned(d, rid, new, body, rewritten, checked)


# ------------------------------------------------------------------ write

def destination_problems(store) -> list:
    """Why the store is not an empty restore target."""
    problems = []
    for d in ("records", "review", "history"):
        if any((store.root / d).glob("*.md")):
            problems.append("%s/ holds records" % d)
    for d in ("inbox", "proposals"):
        if any(p.name != ".gitkeep" for p in (store.root / d).iterdir()):
            problems.append("%s/ is not empty" % d)
    for p in sorted((store.root / "receipts").iterdir()):
        try:
            kind = json.loads(p.read_text(encoding="utf-8")).get("kind") if p.is_file() else None
        except (OSError, ValueError, AttributeError):
            kind = None
        if p.name != ".gitkeep" and kind != "config":
            problems.append("receipts/ holds a %s receipt" % (kind or "non-config"))
            break
    dirty = _store_mod()._git(store.root, "status", "--porcelain", "--untracked-files=all", "--",
                              "records", "review", "history", "inbox", "proposals", "receipts",
                              check=False).stdout.strip()
    if dirty:
        problems.append("the store has uncommitted changes")
    return problems


def _rmtree(path: Path) -> None:
    def unlock(func, p, _exc):
        with contextlib.suppress(OSError):
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            func(p)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=unlock)
    else:
        shutil.rmtree(path, onerror=unlock)


def restore(store, data) -> RestoreResult:
    """Restore a bundle into an empty store, as one commit, or not at all."""
    sm = _store_mod()
    bundle = read_bundle(data)
    with store._lock():
        store._require_receipted_config()
        config = store.config
        if not config["modules"].get("import-restore"):
            _refuse("the import-restore module is off in this store; turn it on with "
                    "`tendmem config set modules.import-restore true`")
        problems = destination_problems(store)
        if problems:
            _refuse("restore writes only into an empty store: %s" % "; ".join(problems))
        src, dst = bundle["manifest"]["scope"], config["scope"]
        if (src.get("level"), src.get("name")) != (dst.get("level"), dst.get("name")):
            # On the file backend a store's audience is its boundary. This
            # version has no reader set or access module to show that a
            # different store is no wider, so any change of scope is refused.
            _refuse("the bundle was exported from scope %s/%s and this store is %s/%s; restore "
                    "would change who can read every record, and nothing was written"
                    % (src.get("level"), src.get("name"), dst.get("level"), dst.get("name")))
        at = sm._ts(store.clock())
        planned = plan(bundle, config, at)
        texts = [(p, render_record_file(p.record, p.body)) for p in planned]
        _write_all(store, bundle, planned, texts)
    result = RestoreResult(
        bundle_sha256=bundle["payload_sha256"],
        restored=[p.id for p in planned],
        rewritten={p.id: p.rewritten for p in planned if p.rewritten},
        checked=[p.id for p in planned if p.checked],
        not_checked=[p.id for p in planned if not p.checked and p.record.get("sensitive") is not True],
        sensitive_unchecked=[p.id for p in planned if p.record.get("sensitive") is True],
        below_profile=[p.id for p in planned if store._validate_for_profile(p.record)],
    )
    for p in planned:
        got = store.get(p.id)
        result.read[p.id] = {"served": got.id == p.id, "authority": got.authority,
                             "labels": got.labels, "reasons": got.reasons}
    result.commit = sm._git(store.root, "rev-parse", "HEAD").stdout.strip()
    return result


def _write_all(store, bundle, planned, texts) -> None:
    sm = _store_mod()
    root = store.root
    head = sm._git(root, "rev-parse", "HEAD").stdout.strip()
    staging = Path(tempfile.mkdtemp(dir=str(root / ".git"), prefix="tendmem-restore-"))
    moved, receipt = [], None
    try:
        for p, text in texts:
            (staging / p.dir).mkdir(exist_ok=True)
            with open(staging / p.dir / (p.id + ".md"), "x", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        for p, _ in texts:
            dst = root / p.dir / (p.id + ".md")
            if os.path.lexists(dst):
                raise sm.StoreError("%s/%s.md appeared during restore; nothing was overwritten"
                                    % (p.dir, p.id))
            os.rename(staging / p.dir / (p.id + ".md"), dst)
            moved.append(dst)
        m = bundle["manifest"]
        receipt = store._write_receipt({
            "kind": "restore", "by": store.runtime,
            "bundle_sha256": bundle["payload_sha256"],
            "exported_from": {"source": m.get("source"), "profile": m.get("profile"),
                              "scope": m.get("scope"), "head": m.get("head")},
            "bundle_files": m.get("files"),
            "bundle_config_sha256": m.get("config_sha256"),
            "bundle_receipts": m.get("receipts"),
            "written": {"%s/%s.md" % (p.dir, p.id): text_digest(t) for p, t in texts},
            "rewritten": {p.id: p.rewritten for p, _ in texts if p.rewritten},
        })
        msg = ("tendmem restore: %d records\n\nrecords: %d\nbundle-sha256: %s\nreceipt: %s"
               % (len(texts), len(texts), bundle["payload_sha256"], receipt.name))
        store._commit(["records", "review", "history", receipt], msg)
    except BaseException as exc:
        _roll_back(store, head, moved, receipt)
        if isinstance(exc, OSError):
            raise StoreError("restore could not write the store (%s); nothing was kept"
                             % (exc.strerror or exc)) from exc
        raise
    finally:
        _rmtree(staging)


def _roll_back(store, head, moved, receipt) -> None:
    """Put the store back as it was: HEAD, index and work tree."""
    sm = _store_mod()
    root = store.root
    now = sm._git(root, "rev-parse", "HEAD", check=False).stdout.strip()
    if now and now != head:
        # The commit landed and a later step failed: move the branch back.
        sm._git(root, "reset", "-q", "--soft", head, check=False)
    paths = [p for p in moved] + ([receipt] if receipt else [])
    if paths:
        store._unstage(paths)
    for p in paths:
        with contextlib.suppress(FileNotFoundError):
            os.remove(p)
