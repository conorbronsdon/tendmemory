"""Restore a bundle into an empty store (docs/MODULES.md section 11).

Restore loads this tool's own export. It never reads the live sources: every
check runs against the evidence the bundle carries (DESIGN decision 31).

Order of work, all or nothing:

1. The bundle is verified as a whole before any record is read from it: its
   shape, its payload digest, the record count, the digest of every file and
   receipt, a credential scan of every key and string in it, and the shape
   of its projected config and receipts. A truncated or edited bundle stops
   here.
2. Every record is checked in memory, exactly as a read checks a file (the
   file rules, the core schema, id equal to the file name, real dates), plus
   what restore adds: the path is ``records|review|history/<id>.md`` and
   nothing else, no local absolute locator, the evidence entry equals what
   the record carries, a confirmation's claim digest matches the claim, one
   active record per subject and scope, no record that is not sensitive
   deriving from a sensitive one, and the authority guard below.
3. A person confirms, shown the scopes involved (tier 3, DESIGN section 5).
4. Only then is anything written. See _write_all for the order and what an
   interrupted restore leaves.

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

Confirmations. A confirmation in a bundle is never written into a record
file. Restore keeps it in its receipt, with the digest of the claim it was
bound to, and reports ``confirmation`` among the fields it rewrote. A person
moves it into the record with Store.confirm_restored (``tendmem
restore-confirm ID --confirm-as-person``), which checks the claim digest
first. No read consults receipts: a record on disk carries no confirmation a
person has not given in this store, and a lost receipt loses the
confirmation. Only evalsupport.restore_fixture, whose content is pinned to the
repository's committed tree, writes confirmations directly.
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
from .export import (
    FORMAT, FORMAT_VERSION, claim_digest, config_problems, evidence_for, exported_from,
    exported_from_problems, local_locators, payload_digest, receipt_problems, record_scope_problems, sensitive_descendants, strings_with_credentials, text_digest,
    value_digest,
)
from .recordfile import RecordFileError, file_errors, read_text, render_record_file, split_record_file
from .schema import record_errors
from .spans import span_digest
from .store import StoreError

_TOP_KEYS = {"format", "format_version", "manifest", "files", "evidence", "config", "receipts",
             "payload_sha256"}
_PATH = re.compile(r"^(records|review|history)/([^/\\]+)\.md$")
ACTIVE_DIRS = ("records", "review")
MARKER = "tendmem-restore.marker"
EPOCH = "tendmem-restore.epoch"
UNFINISHED = "a restore did not finish"


def _store_mod():
    from . import store

    return store


def _checkpoint(name: str) -> None:
    """Called before and after every write. Tests inject faults here."""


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
    inert_confirmations: list = field(default_factory=list)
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
    return "path sha256 %s" % text_digest(path if isinstance(path, str) else repr(path))[:12]


# ---------------------------------------------------------- unfinished

def marker_path(root) -> Path:
    return Path(root) / ".git" / MARKER


def epoch_path(root) -> Path:
    return Path(root) / ".git" / EPOCH


def restore_epoch(root) -> int:
    """The restore epoch: how many times a restore has started, finished or
    rolled back in this store. The file is never deleted. Missing means 0;
    unreadable means -1, which never equals a reading taken before."""
    try:
        text = epoch_path(root).read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return 0
    except (OSError, UnicodeDecodeError):
        return -1
    return int(text) if text.isdigit() else -1


def bump_epoch(root) -> None:
    """Advance the epoch, atomically. A read that saw another value refuses."""
    from .recordfile import replace_file

    replace_file(epoch_path(root), ("%d\n" % (max(restore_epoch(root), 0) + 1)).encode("ascii"))


def unfinished(root) -> str | None:
    """Why the store cannot be used, if a restore did not finish."""
    marker = marker_path(root)
    if not os.path.lexists(marker):
        return None
    return ("%s: %s is present, so the files it lists may be a partial restore. A person "
            "recovers the store with `tendmem restore-recover --confirm-as-person`" % (UNFINISHED, marker))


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
    where = strings_with_credentials(bundle)
    if where:
        _refuse("credential-shaped content in the bundle (%s); nothing was written" % ", ".join(where))
    m, files, receipts = bundle["manifest"], bundle["files"], bundle["receipts"]
    if not (isinstance(m, dict) and isinstance(files, dict) and isinstance(receipts, dict)
            and isinstance(bundle["evidence"], dict)):
        _refuse("the bundle's manifest, files, evidence or receipts are malformed")
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
        _refuse("bundle files must map paths to text")
    if m.get("records") != len(files):
        _refuse("the manifest lists %r records and the bundle holds %d; nothing was written"
                % (m.get("records"), len(files)))
    if m.get("files") != {p: text_digest(t) for p, t in files.items()}:
        _refuse("the bundle's files do not match the manifest's digests; nothing was written")
    if m.get("receipts") != {p: value_digest(r) for p, r in receipts.items()}:
        _refuse("the bundle's receipts do not match the manifest's digests")
    for p, r in receipts.items():
        problems = receipt_problems(p, r)
        if problems:
            _refuse("the bundle carries a receipt this version does not export: %s" % "; ".join(
                x.replace(p, _path_label(p)) for x in problems))
    config = bundle["config"]
    if config_problems(config):
        _refuse("the bundle's config is not one this version exports: %s"
                % "; ".join(config_problems(config)))
    if config is not None and m.get("config_sha256") != value_digest(config):
        _refuse("the bundle's config does not match the manifest's digest")
    scope = m.get("scope")
    if not (isinstance(scope, dict) and isinstance(scope.get("level"), str)
            and isinstance(scope.get("name"), str)):
        _refuse("the manifest names no exporting scope")
    problems = exported_from_problems(exported_from(m))
    if problems:
        _refuse("the manifest's source, profile, scope or head is not one this version exports: %s"
                % "; ".join(problems))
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
    sensitive = bool(record.get("sensitive"))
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
                bool(record.get("sensitive")))
    stamped["authority"] = auth.weakest([recomputed] + (
        [record["authority"]] if record.get("authority") in auth.RANK else []))
    if record_errors(stamped, "minimal", authority=False):
        reasons.append("fails the core schema with authority recomputed from the bundle as %s"
                       % recomputed)
    return reasons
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
    exported_scope = dict(bundle["manifest"]["scope"])
    parsed = {}
    for path in sorted(bundle["files"]):
        m = _PATH.fullmatch(path) if isinstance(path, str) else None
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
        bad_scope = record_scope_problems(record)
        if bad_scope:
            _refuse("%s: %s; nothing was written" % (rid, "; ".join(bad_scope)))
        local = local_locators(record)
        if local:
            _refuse("%s: a locator names a place on the exporting machine (%s)" % (rid, ", ".join(local)))
        parsed[rid] = (d, record, body)

    for rid, pid in sensitive_descendants({k: v[1] for k, v in parsed.items()}):
        _refuse("%s is not sensitive but derives from the sensitive parent %s; nothing was written"
                % (rid, pid))

    evidence = bundle["evidence"]
    expected_ids = {rid for rid, (_, r, _) in parsed.items() if not r.get("sensitive")}
    if set(evidence) != expected_ids:
        _refuse("the bundle's evidence does not cover exactly its non-sensitive records")
    for rid in sorted(parsed):
        _, record, _ = parsed[rid]
        if "confirmation" in record:
            # What restore accepts, restore-confirm must accept: the same
            # projection and validators, applied here, up front.
            held = {"confirmation": record["confirmation"], "claim_sha256": claim_digest(record.get("claim"))}
            problems = _store_mod().held_confirmation_problems(held)
            if problems:
                _refuse("%s: its confirmation could never be confirmed after restore (%s); "
                        "nothing was written" % (rid, "; ".join(problems)))
        conf = record.get("confirmation")
        if record.get("sensitive") or not isinstance(conf, dict):
            continue
        bound = evidence[rid].get("confirmation") if isinstance(evidence[rid], dict) else None
        if not isinstance(bound, dict) or bound.get("claim_sha256") != claim_digest(record.get("claim")):
            _refuse("%s: its confirmation is not bound to its claim in the bundled evidence" % rid)
    for rid in sorted(expected_ids):
        if evidence[rid] != evidence_for(parsed[rid][1]):
            _refuse("%s: the bundled evidence does not match the record" % rid)

    holders = {}
    for rid in sorted(parsed):
        d, record, _ = parsed[rid]
        if d in ACTIVE_DIRS and record.get("status") == "active" and isinstance(record.get("subject"), str):
            sc = record.get("scope") if isinstance(record.get("scope"), dict) else exported_scope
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
        out.append(_rewrite(d, rid, record, body, at, exported_scope))
    return out


def _rewrite(d, rid, record, body, at, exported_scope) -> Planned:
    """DESIGN section 4, review dates, the restore row: next_review is kept,
    last_verified is written. A record with no scope of its own is given the
    exporting store's scope, so its audience never changes with the store it
    lands in."""
    new = copy.deepcopy(record)
    rewritten = []
    if "scope" not in new:
        new["scope"] = dict(exported_scope)
        rewritten.append("scope")
    review = new.get("review")
    before = copy.deepcopy(review.get("last_verified")) if isinstance(review, dict) else None
    checked = False
    if record.get("sensitive"):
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
    if before != after:
        rewritten.append("review.last_verified")
    return Planned(d, rid, new, body, rewritten, checked)


def audience_detail(bundle, config, planned, held=()) -> str:
    """What the person confirming a restore is shown about who can read it.
    Every field is a single line: line() escapes line breaks as well as
    controls, so no field can start a line that looks like a prompt."""
    from .textsafe import line

    src, dst = bundle["manifest"]["scope"], config["scope"]
    lines = [
        "Restoring %d records exported from scope %s/%s (profile %s) into this store, scope %s/%s."
        % (len(planned), line(src.get("level")), line(src.get("name")),
           line(bundle["manifest"].get("profile")), line(dst.get("level")), line(dst.get("name"))),
    ]
    differ = ["%s (%s/%s)" % (line(p.id), line(p.record["scope"].get("level")),
                              line(p.record["scope"].get("name")))
              for p in planned if isinstance(p.record.get("scope"), dict)
              and (p.record["scope"].get("level"), p.record["scope"].get("name"))
              != (dst.get("level"), dst.get("name"))]
    if differ:
        lines.append("Records whose scope differs from this store's: %s." % ", ".join(differ))
    else:
        lines.append("Every record's scope is this store's scope.")
    lines.append("Reader sets cannot be verified in this version: a scope name is not an identity, "
                 "and anyone who can read this store's files can read every record in it.")
    if held:
        lines.append("Confirmations on %d records are kept out of the records, in the restore receipt, "
                     "until a person confirms each one here (tendmem restore-confirm ID)." % len(held))
    return "\n".join(lines)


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


def restore(store, data, confirm_as_person: bool = False) -> RestoreResult:
    """Restore a bundle into an empty store, as one commit, or not at all.
    Tier 3: a person confirms at an interactive terminal."""
    from .person import require_person

    bundle = read_bundle(data)

    def approve(detail, count):
        require_person(confirm_as_person, "restore",
                       "Restoring %d records into %s" % (count, store.root), detail=detail)

    return _restore(store, bundle, approve, accept_confirmations=False, fixture=None)


def _restore(store, bundle, approve, accept_confirmations: bool, fixture) -> RestoreResult:
    """The restore itself. ``approve`` is the person check; only
    evalsupport.restore_fixture passes None, for content pinned to the
    repository. In-process code can always write files directly, so this is
    a gate on the library and command line surface, not a sandbox."""
    sm = _store_mod()
    bundle = read_bundle(bundle)
    with store._lock():
        store._require_receipted_config()
        config = store.config
        if not config["modules"].get("import-restore"):
            _refuse("the import-restore module is off in this store; turn it on with "
                    "`tendmem config set modules.import-restore true`")
        problems = destination_problems(store)
        if problems:
            _refuse("restore writes only into an empty store: %s" % "; ".join(problems))
        at = sm._ts(store.clock())
        planned = plan(bundle, config, at)
        inert = {}
        if not accept_confirmations:
            for p in planned:
                if "confirmation" in p.record:
                    inert[p.id] = {"confirmation": p.record.pop("confirmation"),
                                   "claim_sha256": claim_digest(p.record.get("claim"))}
                    p.rewritten.append("confirmation")
        if approve is not None:
            approve(audience_detail(bundle, config, planned, inert), len(planned))
        texts = [(p, render_record_file(p.record, p.body)) for p in planned]
        _write_all(store, bundle, texts, inert, fixture)
    result = RestoreResult(
        bundle_sha256=bundle["payload_sha256"],
        restored=[p.id for p in planned],
        rewritten={p.id: p.rewritten for p in planned if p.rewritten},
        checked=[p.id for p in planned if p.checked],
        not_checked=[p.id for p in planned if not p.checked and not p.record.get("sensitive")],
        sensitive_unchecked=[p.id for p in planned if p.record.get("sensitive")],
        below_profile=[p.id for p in planned if store._validate_for_profile(p.record)],
        inert_confirmations=sorted(inert),
    )
    for p in planned:
        got = store.get(p.id)
        result.read[p.id] = {"served": got.id == p.id, "authority": got.authority,
                             "labels": got.labels, "reasons": got.reasons}
    result.commit = sm._git(store.root, "rev-parse", "HEAD").stdout.strip()
    return result


def _publish(dst: Path, data: bytes, created: list) -> None:
    """Create dst exclusively. It is tracked as ours from the moment the
    exclusive create succeeds, before a byte is written, and never before."""
    try:
        fd = os.open(str(dst), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
    except FileExistsError:
        raise StoreError("%s appeared in the store during restore; nothing was overwritten"
                         % dst.name) from None
    created.append(dst)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def _write_all(store, bundle, texts, inert, fixture) -> None:
    """Stage, mark, publish, commit, unmark.

    Everything, the receipt included, is first written to a fresh staging
    directory inside .git. Then a marker is created in .git, listing every
    path about to appear; while it exists, reads, lint, doctor and every
    write refuse the store. The restore epoch (.git/tendmem-restore.epoch)
    moves just before the marker is created and again just before it is
    removed, at the finish or at rollback, so a read that began before a
    restore and ends after it refuses too. A failure to move it at the end
    rolls the restore back. Each file is published by exclusive creation and
    tracked before it is written. One commit follows, and the marker is
    removed last. Any failure inside the process resets HEAD, unstages and
    removes exactly the files this restore created, then removes the marker.
    A process killed partway leaves the marker, so a partial prefix is never
    read as a store.
    """
    sm = _store_mod()
    root = store.root
    head = sm._git(root, "rev-parse", "HEAD").stdout.strip()
    marker = marker_path(root)
    staging = Path(tempfile.mkdtemp(dir=str(root / ".git"), prefix="tendmem-restore-"))
    created, marked = [], False
    try:
        m = bundle["manifest"]
        seq = len(store._receipt_paths()) + 1
        moment = store.clock()
        receipt_rel = "receipts/%06d-%s-restore.json" % (seq, moment.strftime("%Y%m%dT%H%M%SZ"))
        receipt = {
            "kind": "restore", "by": store.runtime, "seq": seq, "at": sm._ts(moment),
            "bundle_sha256": bundle["payload_sha256"],
            "exported_from": exported_from(m),
            "bundle_files": m.get("files"),
            "bundle_config_sha256": m.get("config_sha256"),
            "bundle_receipts": m.get("receipts"),
            "written": {"%s/%s.md" % (p.dir, p.id): sm.sha256_bytes(t.encode("utf-8")) for p, t in texts},
            "rewritten": {p.id: p.rewritten for p, _ in texts if p.rewritten},
            "inert_confirmations": dict(sorted(inert.items())),
            "confirmations": ("accepted: content pinned to the committed fixture %s" % fixture
                              if fixture else "held here, not in the records, until a person "
                              "confirms each one (tendmem restore-confirm ID)"),
        }
        if fixture:
            receipt["fixture"] = fixture
        outputs = [("%s/%s.md" % (p.dir, p.id), t.encode("utf-8")) for p, t in texts]
        outputs.append((receipt_rel, (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode("utf-8")))
        _checkpoint("staging")
        for rel, data in outputs:
            staged = staging / rel
            staged.parent.mkdir(exist_ok=True)
            with open(staged, "xb") as fh:
                fh.write(data)
            _checkpoint("staged")
        _checkpoint("marker")
        # The epoch moves before the marker appears, and again before the
        # marker goes, at the finish or at rollback: the marker is always
        # removed last. A read that saw neither at its start sees one of them
        # at its end (IMPLEMENTATION.md choice 50).
        bump_epoch(root)
        fd = os.open(str(marker), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
        marked = True
        with os.fdopen(fd, "wb") as fh:
            # What restore-recover needs: the commit to return to and each
            # file's digest, so it removes only files nobody has changed.
            fh.write((json.dumps({"head": head, "paths": [rel for rel, _ in outputs],
                                  "files": {rel: sm.sha256_bytes(data) for rel, data in outputs}},
                                 indent=2) + "\n").encode("utf-8"))
        _checkpoint("marked")
        for rel, _ in outputs:
            _checkpoint("publish")
            _publish(root / rel, (staging / rel).read_bytes(), created)
            _checkpoint("published")
        _checkpoint("commit")
        msg = ("tendmem restore: %d records\n\nrecords: %d\nbundle-sha256: %s\nreceipt: %s"
               % (len(texts), len(texts), bundle["payload_sha256"], Path(receipt_rel).name))
        store._commit(["records", "review", "history", receipt_rel], msg)
        _checkpoint("committed")
        # A failure here rolls the commit back like any other.
        bump_epoch(root)
        os.remove(marker)
        marked = False
    except BaseException as exc:
        clean = _roll_back(store, head, created, marker if marked else None)
        if isinstance(exc, OSError):
            raise StoreError("restore could not write the store (%s); %s"
                             % (exc.strerror or exc, "nothing was kept" if clean else
                                "it could not be fully undone, so the unfinished-restore marker "
                                "stays and the store is refused until a person clears it")) from exc
        raise
    finally:
        _rmtree(staging)


def _roll_back(store, head, created, marker) -> bool:
    """Put the store back: HEAD, the index, and exactly the files this
    restore created. Then the epoch moves, and the marker goes last, only
    when everything else is undone and the epoch has moved. Returns False
    when something could not be undone; the marker then stays."""
    sm = _store_mod()
    root = store.root
    ok = True
    now = sm._git(root, "rev-parse", "HEAD", check=False).stdout.strip()
    if now and now != head:
        # The commit landed: move the branch back without touching ORIG_HEAD.
        ok = sm._git(root, "update-ref", "-m", "tendmem restore: roll back", "HEAD", head, now,
                     check=False).returncode == 0 and ok
    if created:
        store._unstage(created)
    for p in reversed(created):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
        except OSError:
            ok = False
    if marker is not None and ok:
        try:
            bump_epoch(root)
        except OSError:
            ok = False
    if marker is not None and ok:
        with contextlib.suppress(FileNotFoundError):
            os.remove(marker)
    return ok


_COMMIT = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def recover(store, confirm_as_person: bool = False) -> list:
    """Clear a restore that did not finish and whose marker stayed, without
    letting a read that overlapped it pass. Tier 3: a person confirms. Under
    the store lock, in order:

    1. read the marker: the commit before the restore and the digest of
       every file the restore was to publish;
    2. check each of those files that exists still has that digest, so a
       file anyone changed since is never removed (refuses otherwise);
    3. move HEAD back to the commit before the restore if the restore commit
       landed (only when HEAD is that one restore commit);
    4. unstage and remove exactly those files;
    5. move the restore epoch;
    6. remove the marker, last.

    If any step fails, the marker stays and the error names the step.
    Returns the paths removed."""
    from .person import require_person
    from .export import RECEIPT_PATH

    sm = _store_mod()
    root = store.root
    marker = marker_path(root)

    def stop(step, why):
        raise StoreError("restore-recover stopped at %s: %s. The marker stays, so the store is still "
                         "refused" % (step, why))

    with store._lock(unfinished_restore_ok=True):
        if not os.path.lexists(marker):
            raise StoreError("no unfinished restore to recover: %s is not present" % marker)
        step = "step 1, reading the marker"
        try:
            info = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            stop(step, "it cannot be read (%s)" % type(exc).__name__)
        head = info.get("head") if isinstance(info, dict) else None
        files = info.get("files") if isinstance(info, dict) else None
        if not (isinstance(head, str) and _COMMIT.fullmatch(head)):
            stop(step, "it does not name the commit before the restore")
        if not isinstance(files, dict) or not all(
                isinstance(rel, str) and (_PATH.fullmatch(rel) or RECEIPT_PATH.fullmatch(rel))
                and isinstance(d, str) and re.fullmatch(r"[0-9a-f]{64}", d) for rel, d in files.items()):
            stop(step, "it does not list the restore's files with their digests, so they cannot be "
                 "checked; this marker predates restore-recover")
        paths = sorted(files)
        require_person(confirm_as_person, "recover",
                       "Recovering an unfinished restore in %s" % root,
                       detail="Removes these files if unchanged, and returns HEAD to %s:\n%s"
                       % (head, "\n".join("    " + rel for rel in paths)))

        step = "step 2, checking the restored files"
        changed = []
        for rel in paths:
            p = root / rel
            if not os.path.lexists(p):
                continue
            try:
                same = (not p.is_symlink() and p.is_file()
                        and sm.sha256_bytes(p.read_bytes()) == files[rel])
            except OSError:
                same = False
            if not same:
                changed.append(rel)
        if changed:
            stop(step, "changed since the restore published them: %s" % ", ".join(changed))

        step = "step 3, moving HEAD back"
        now = sm._git(root, "rev-parse", "HEAD", check=False).stdout.strip()
        if now != head:
            parent = sm._git(root, "rev-parse", "HEAD^", check=False).stdout.strip()
            subject = sm._git(root, "log", "-1", "--format=%s", "HEAD", check=False).stdout.strip()
            if parent != head or not subject.startswith("tendmem restore:"):
                stop(step, "HEAD is not the restore commit on top of %s" % head)
            if sm._git(root, "update-ref", "-m", "tendmem restore-recover", "HEAD", head, now,
                       check=False).returncode != 0:
                stop(step, "git could not move HEAD")

        step = "step 4, removing the restored files"
        store._unstage([root / rel for rel in paths])
        failed = []
        for rel in reversed(paths):
            try:
                os.remove(root / rel)
            except FileNotFoundError:
                pass
            except OSError:
                failed.append(rel)
        if failed:
            stop(step, "could not remove %s" % ", ".join(failed))

        step = "step 5, moving the restore epoch"
        try:
            bump_epoch(root)
        except OSError as exc:
            stop(step, exc.strerror or str(exc))

        step = "step 6, removing the marker"
        try:
            os.remove(marker)
        except OSError as exc:
            stop(step, exc.strerror or str(exc))
    return paths
