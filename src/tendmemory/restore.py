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

Fixtures. evalsupport.restore_fixture also restores ``verbatim``: after the
same checks, each record file is written as the bundled text, which is the
committed fixture blob, and nothing is rewritten (no ``review.last_verified``,
no ``scope``; a record with no scope of its own is refused). So the files
equal the committed blobs the eval-only attestation compares them with
(choice 65).
"""
from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import secrets
import shutil
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import audit_json, authority as auth
from .credentials import credential_findings
from .export import (
    FORMAT, FORMAT_VERSION, claim_digest, config_problems, evidence_for, exported_from,
    exported_from_problems, local_locators, payload_digest, receipt_problems, record_scope_problems, sensitive_descendants, strings_with_credentials, text_digest,
    value_digest,
)
from .recordfile import RecordFileError, file_errors, read_text, render_record_file, replace_file, split_record_file
from .spans import quote_matches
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
    # Set by evalsupport.restore_fixture only: the eval-only pinned registry
    # approval and attestations it ran after the restore, and why any refused.
    registry_approved: bool | None = None
    registry_refused: str | None = None
    attested: list = field(default_factory=list)
    attest_refused: dict = field(default_factory=dict)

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
    try:
        return _read_bundle(data)
    except (RecursionError, OverflowError, UnicodeError):
        _refuse("the bundle exceeds the supported nesting or encoding limits")


def _read_bundle(data):
    if isinstance(data, (str, os.PathLike)):
        try:
            data = Path(data).read_bytes()
        except OSError as exc:
            _refuse("could not read the bundle: %s" % (exc.strerror or type(exc).__name__))
    if isinstance(data, (bytes, bytearray)):
        try:
            data = audit_json.loads(bytes(data).decode("utf-8"))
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


def bundle_class(record: dict, lookup, authority_on: bool, _seen=frozenset(), *, memo=None) -> str:
    """Weakest of a record's bundle source classes and its parents' classes,
    each parent capped by its own stored authority. Fails closed."""
    def classes(row):
        sources = row.get("sources")
        if not isinstance(sources, list) or not sources:
            return ["untrusted"]
        confirmed = isinstance(row.get("confirmation"), dict)
        sensitive = bool(row.get("sensitive"))
        return [bundle_source_class(s, row.get("claim"), authority_on, confirmed, sensitive)
                for s in sources]

    return auth.inherited_class(record, lookup, classes, _seen, memo)


def authority_guard(record: dict, lookup, authority_on: bool, declared=None, *, memo=None) -> list:
    """Reasons the record's stored authority exceeds its bundled evidence.
    The core schema is the one at ``declared``, the destination store's
    spec version."""
    recomputed = bundle_class(record, lookup, authority_on, memo=memo)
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
    from .migrate import declared_errors

    if declared_errors(stamped, "minimal", False, declared):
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
        if not isinstance(s, dict) or not quote_matches(s):
            return False
    return True



def plan(bundle: dict, config: dict, at: str, verbatim: bool = False) -> list:
    """Check every record and return what restore would write. Writes nothing.
    ``verbatim`` (evalsupport.restore_fixture only) plans every record as it
    is, with nothing rewritten, and refuses a record with no scope."""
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
        # The core schema at the version the destination store declares, so
        # a later minor's field never lands in a store declared earlier.
        from .migrate import declared_errors

        errors = (declared_errors(record, "minimal", False, config.get("spec_version"))
                  + store.impossible_dates(record))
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

    out, memo = [], {}
    for rid in sorted(parsed):
        d, record, body = parsed[rid]
        for pid in record.get("derived_from") or []:
            if lookup(pid) is None:
                _refuse("%s: derived_from parent %s is not in the bundle" % (rid, pid))
        reasons = authority_guard(record, lookup, authority_on, config.get("spec_version"), memo=memo)
        if reasons:
            _refuse("%s: %s; nothing was written" % (rid, "; ".join(reasons)))
        if verbatim:
            if "scope" not in record:
                _refuse("%s: a fixture record must carry its own scope; nothing was written" % rid)
            out.append(Planned(d, rid, record, body, [], _digest_checked(record)))
        else:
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
    for d in ("records", "review", "history", "inbox", "proposals", "receipts"):
        if store._crosses_a_link(store.root / d / "file"):
            return ["%s/ is not an ordinary directory" % d]
    for d in ("records", "review", "history"):
        if any((store.root / d).glob("*.md")):
            problems.append("%s/ holds records" % d)
    for d in ("inbox", "proposals"):
        if any(p.name != ".gitkeep" for p in (store.root / d).iterdir()):
            problems.append("%s/ is not empty" % d)
    for p in sorted((store.root / "receipts").iterdir()):
        data = store._read_receipt(p)
        kind = data.get("kind") if isinstance(data, dict) else None
        if p.name != ".gitkeep" and kind != "config":
            problems.append("receipts/ holds a %s receipt" % (kind or "non-config"))
            break
    dirty = _store_mod()._git(store.root, "status", "--porcelain", "--untracked-files=all", "--",
                              "records", "review", "history", "inbox", "proposals", "receipts",
                              check=False, extra_env={"GIT_OPTIONAL_LOCKS": "0"})
    if dirty.returncode:
        problems.append("cannot check the destination with git status")
    elif dirty.stdout.strip():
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


def _prepare(store, bundle, accept_confirmations=False, verbatim=False):
    """Run the same checks and transformations for preview and publication."""
    sm = _store_mod()
    store._require_receipted_config()
    config = store.config
    if not config["modules"].get("import-restore"):
        _refuse("the import-restore module is off in this store; turn it on with "
                "`tendmem config set modules.import-restore true`")
    problems = destination_problems(store)
    if problems:
        _refuse("restore writes only into an empty store: %s" % "; ".join(problems))
    at = sm._ts(store.clock())
    planned = plan(bundle, config, at, verbatim)
    inert = {}
    if not accept_confirmations:
        for p in planned:
            if "confirmation" in p.record:
                inert[p.id] = {"confirmation": p.record.pop("confirmation"),
                               "claim_sha256": claim_digest(p.record.get("claim"))}
                p.rewritten.append("confirmation")
    from . import subject_policy
    policy = subject_policy.approved(store, config)
    if policy is not None:
        for p in planned:
            if p.record.get("status") == "active":
                subject_policy.check(policy, p.record)
    return planned, inert


def _binding(store, bundle):
    return value_digest({
        "bundle": bundle["payload_sha256"], "config": store._config_digest(),
        "head": _store_mod()._git(store.root, "rev-parse", "HEAD").stdout.strip(),
        "destination": str(store.root.resolve()),
    })


def preview(store, data):
    """Summarize a verified restore without publishing records or calling live readers."""
    from .hot_budget import estimate_restore

    bundle = read_bundle(data)
    with store._lock():
        planned, inert = _prepare(store, bundle)
        destination = store.config["scope"]
        return {
            "preview_sha256": _binding(store, bundle),
            "bundle_sha256": bundle["payload_sha256"],
            "records": len(planned),
            "history": sum(p.dir == "history" for p in planned),
            "startup_estimate": estimate_restore(store, planned),
            "different_scope": sum(p.record.get("scope") != destination for p in planned),
            "evidence_checked": sum(bool(p.checked) for p in planned),
            "sensitive_stubs": sum(bool(p.record.get("sensitive")) for p in planned),
            "below_profile": sum(bool(store._validate_for_profile(p.record)) for p in planned),
            "rewritten": sum(bool(p.rewritten) for p in planned),
            "held_confirmations": len(inert),
        }


def render_preview(report):
    from .hot_budget import restore_warning

    startup = report["startup_estimate"]
    lines = [
        "Restore preview · no records written",
        "Records: {records} ({history} historical) · rewritten: {rewritten}",
        "Evidence checked within export: {evidence_checked} · sensitive stubs: {sensitive_stubs}",
        "Below destination profile: {below_profile} · held confirmations: {held_confirmations}",
        "Scope differs from destination: {different_scope}",
        restore_warning(startup) or "Startup estimate: {startup_estimate[lines]} lines, {startup_estimate[bytes]} bytes",
        "Anyone with file access can read ordinary records. No live sources were checked.",
        "Review the destination and scopes before confirming. To require this preview, add",
        "--expect {preview_sha256} --confirm-as-person",
    ]
    return "\n".join(lines).format(**report)


def restore(store, data, confirm_as_person: bool = False, *, expect=None) -> RestoreResult:
    """Restore a bundle into an empty store, as one commit, or not at all.
    Tier 3: a person confirms at an interactive terminal."""
    from .person import require_person

    bundle = read_bundle(data)

    def approve(detail, count):
        require_person(confirm_as_person, "restore",
                       "Restoring %d records into %s" % (count, store.root), detail=detail)

    return _restore(store, bundle, approve, accept_confirmations=False, fixture=None, expect=expect)


def _restore(store, bundle, approve, accept_confirmations: bool, fixture, verbatim: bool = False, *, expect=None) -> RestoreResult:
    """The restore itself. ``approve`` is the person check; only
    evalsupport.restore_fixture passes None, for content pinned to the
    repository, and only it passes ``verbatim``, which writes each record
    file as the bundled text. In-process code can always write files
    directly, so this is a gate on the library and command line surface, not
    a sandbox."""
    if verbatim and not accept_confirmations:
        # A verbatim record is written as its bundled text, so a confirmation
        # cannot be made inert without rewriting the file.
        _refuse("a verbatim restore must accept the bundled confirmations")
    bundle = read_bundle(bundle)
    with store._lock():
        from . import subject_policy
        planned, inert = _prepare(store, bundle, accept_confirmations, verbatim)
        config = store.config
        if expect is not None and _binding(store, bundle) != expect:
            _refuse("bundle or destination changed since preview. Run restore --preview again")
        if approve is not None:
            before = store._config_digest()
            binding = _binding(store, bundle)
            from .hot_budget import estimate_restore, restore_warning

            detail = audience_detail(bundle, config, planned, inert)
            warning = restore_warning(estimate_restore(store, planned))
            approve(detail + ("\n" + warning if warning else ""), len(planned))
            try:
                if not store._is_plain_file(store.root / "config.yaml") or store._config_digest() != before:
                    _refuse("config.yaml changed during restore confirmation. Check it and preview again")
                subject_policy.approved(store, config)
                if binding != _binding(store, bundle) or destination_problems(store):
                    _refuse("destination changed during restore confirmation. Check the empty store again")
            except OSError:
                _refuse("cannot recheck the destination during restore confirmation. Preview again")
        texts = [(p, bundle["files"]["%s/%s.md" % (p.dir, p.id)] if verbatim
                  else render_record_file(p.record, p.body)) for p in planned]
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
    read_back(store, result)
    return result


def read_back(store, result: RestoreResult) -> None:
    """What a default read does with each restored record now, and HEAD."""
    # One guarded read for the whole result so a chain of n restored
    # records does not reopen and verify its ancestors n times.
    epoch = store._read_begin()
    memo = store._new_read_memo()
    for rid in result.restored:
        got = store._get(rid, memo)
        result.read[rid] = {"served": got.id == rid, "authority": got.authority,
                            "labels": got.labels, "reasons": got.reasons}
    result.commit = _store_mod()._git(store.root, "rev-parse", "HEAD").stdout.strip()
    store._read_end(epoch)


def publish_temp(dst: Path, nonce: str) -> Path:
    """The temporary file restore writes dst through: beside it, named after
    it and after this restore's nonce, so no other file has its name and
    restore-recover removes only a file this restore created."""
    return dst.parent / (".%s.tendmem-restore-%s" % (dst.name, nonce))


def staging_name(nonce: str) -> str:
    return "tendmem-restore-" + nonce


NONCE_TRAILER = "Tendmem-Restore"


def file_identity(path) -> dict | None:
    """A file's identity, which a rename or a hard link keeps: its device
    and inode (on Windows, the volume serial and file index). None when the
    platform gives no usable inode."""
    st = os.stat(path)
    if not st.st_ino:
        return None
    return {"dev": int(st.st_dev), "ino": int(st.st_ino)}


def _publish(dst: Path, data: bytes, created: list, nonce: str, record_identity) -> None:
    """Publish dst atomically and exclusively: the complete bytes are written
    and fsynced to a temporary file beside it, which is then moved into place
    with a primitive that never replaces (a hard link then unlink on POSIX,
    os.rename on Windows, which fails if the target exists). So dst never
    exists half-written and is never overwritten. The temporary file is
    tracked as ours once its exclusive create succeeds, and dst once the
    move succeeds. Between the fsync and the move, record_identity gets the
    temporary file's identity, which the moved file keeps: recovery counts
    the destination as the restore's only by that identity."""
    from .recordfile import _write_fd

    tmp = publish_temp(dst, nonce)
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
    except FileExistsError:
        raise StoreError("%s appeared in the store during restore; nothing was overwritten"
                         % tmp.name) from None
    created.append(tmp)
    try:
        _write_fd(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    record_identity(file_identity(tmp))
    try:
        if os.name == "nt":
            os.rename(tmp, dst)
        else:
            os.link(tmp, dst)
    except FileExistsError:
        raise StoreError("%s appeared in the store during restore; nothing was overwritten"
                         % dst.name) from None
    created.append(dst)


def _write_all(store, bundle, texts, inert, fixture) -> None:
    """Stage, mark, publish, commit, unmark.

    Everything, the receipt included, is first written to a fresh staging
    directory inside .git. Then a marker is created in .git, listing every
    path about to appear; while it exists, reads, lint, doctor and every
    write refuse the store. The restore epoch (.git/tendmem-restore.epoch)
    moves just before the marker is created and again just before it is
    removed, at the finish or at rollback, so a read that began before a
    restore and ends after it refuses too. A failure to move it at the end
    rolls the restore back. Each file is published atomically and
    exclusively through a temporary file beside it (_publish). One commit
    follows, its id is recorded in the marker, and the marker is removed
    last. Any failure inside the process resets HEAD, unstages and
    removes exactly the files this restore created, then removes the marker.
    A process killed partway leaves the marker, so a partial prefix is never
    read as a store.
    """
    sm = _store_mod()
    root = store.root
    head = sm._git(root, "rev-parse", "HEAD").stdout.strip()
    marker = marker_path(root)
    # One random nonce per restore names the staging directory and every
    # temporary file, and goes into the marker and the restore commit, so
    # restore-recover acts only on what this restore made.
    nonce = secrets.token_hex(16)
    staging = root / ".git" / staging_name(nonce)
    os.mkdir(staging)
    created, marked = [], False
    try:
        m = bundle["manifest"]
        seq = store._parsed_receipt_count() + 1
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
        # What restore-recover needs: the commit to return to, each file's
        # digest, and the staging directory that proves what restore wrote;
        # the restore commit is added the moment it lands.
        marker_info = {"head": head, "paths": [rel for rel, _ in outputs],
                       "files": {rel: sm.sha256_bytes(data) for rel, data in outputs},
                       "staging": staging.name, "nonce": nonce}
        # The first thing in the staging directory: a manifest naming its
        # nonce, so restore-recover can tell it from a look-alike.
        with open(staging / STAGING_MANIFEST, "xb") as fh:
            fh.write(_marker_bytes({"nonce": nonce, "paths": [rel for rel, _ in outputs]}))
            fh.flush()
            os.fsync(fh.fileno())
        marker_info["published"], marker_info["publishing"] = [], None
        _checkpoint("staging")
        for rel, data in outputs:
            staged = staging / rel
            staged.parent.mkdir(exist_ok=True)
            with open(staged, "xb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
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
            fh.write(_marker_bytes(marker_info))
        _checkpoint("marked")
        for rel, _ in outputs:
            _checkpoint("publish")

            # Recorded as being published, with the temporary file's
            # identity, after the temporary file is written and before the
            # move; recorded as published the moment it is in place.
            # Recovery counts the destination as the restore's only by that
            # identity, never by content.
            def record_identity(identity, rel=rel):
                if identity is not None:
                    marker_info["publishing"] = dict(identity, path=rel)
                    replace_file(marker, _marker_bytes(marker_info))

            _publish(root / rel, (staging / rel).read_bytes(), created, nonce, record_identity)
            _checkpoint("moved")
            marker_info["published"].append(rel)
            marker_info["publishing"] = None
            replace_file(marker, _marker_bytes(marker_info))
            # Keep the original inode allocated until the marker no longer
            # relies on its identity. Otherwise an unlink and recreation
            # after a crash can reuse the same inode for a user's copy.
            if os.name != "nt":
                os.remove(publish_temp(root / rel, nonce))
            _checkpoint("published")
        _checkpoint("commit")
        msg = ("tendmem restore: %d records\n\nrecords: %d\nbundle-sha256: %s\nreceipt: %s\n%s: %s"
               % (len(texts), len(texts), bundle["payload_sha256"], Path(receipt_rel).name,
                  NONCE_TRAILER, nonce))
        # The exact commit dates, recorded before committing: a commit
        # amended before its id is recorded has another committer date.
        stamp = sm._ts(store.clock())
        marker_info["commit_time"] = stamp
        marker_info["commit_message_sha256"] = sm.sha256_bytes(msg.strip().encode("utf-8"))
        replace_file(marker, _marker_bytes(marker_info))
        dates = {"GIT_AUTHOR_DATE": _git_date(stamp), "GIT_COMMITTER_DATE": _git_date(stamp)}
        store._commit(["records", "review", "history", receipt_rel], msg, dates=dates)
        _checkpoint("committed")
        # The restore commit, recorded at once, so recovery can tell it from
        # any other commit.
        marker_info["commit"] = sm._git(root, "rev-parse", "HEAD").stdout.strip()
        replace_file(marker, _marker_bytes(marker_info))
        _checkpoint("recorded")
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
        # A kept marker keeps the staging directory: it is what proves to
        # restore-recover which files this restore wrote.
        if not os.path.lexists(marker):
            _rmtree(staging)


STAGING_MANIFEST = ".tendmem-staging.json"


def _git_date(stamp: str) -> str:
    """A UTC stamp (2026-11-19T10:00:00Z) as a git date."""
    return stamp[:-1] + " +0000"


def commit_epoch(stamp):
    """Seconds since the epoch for a UTC stamp, or None if it is not one."""
    from datetime import datetime, timezone

    if not (isinstance(stamp, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
                                                    stamp)):
        return None
    return int(datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())


def _marker_bytes(info: dict) -> bytes:
    return (json.dumps(info, indent=2, sort_keys=True) + "\n").encode("utf-8")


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
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_NONCE = re.compile(r"^[0-9a-f]{32}$")
_STAGING = re.compile(r"^tendmem-restore-[0-9a-f]{32}$")
_REPARSE_POINT = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT: a junction or a symlink on Windows


def _git_bytes(root, *args):
    """A git command's raw stdout, for blob content compared byte for byte."""
    import subprocess

    sm = _store_mod()
    proc = subprocess.run(["git", "-C", str(root), *sm._store_git_args(root), *args], cwd=str(root),
                          capture_output=True, env=sm.git_env(), stdin=subprocess.DEVNULL)
    return proc.stdout if proc.returncode == 0 else None


def _link_problem(base: Path, rel: str):
    """Why rel under base cannot be trusted as a plain path, or None. Every
    component is checked with lstat: none may be a symlink or a junction,
    every parent must be a directory, and the whole must resolve inside
    base. A component that does not exist ends the walk: nothing below it
    exists either."""
    cur = base
    parts = rel.split("/")
    for i, part in enumerate(parts):
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return None
        except OSError as exc:
            return "%s cannot be checked (%s)" % (rel, type(exc).__name__)
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & _REPARSE_POINT:
            return "%s passes through a link or junction at %s" % (rel, "/".join(parts[: i + 1]))
        if i < len(parts) - 1 and not stat.S_ISDIR(st.st_mode):
            return "%s: %s is not a directory" % (rel, "/".join(parts[: i + 1]))
        if i == len(parts) - 1 and not stat.S_ISREG(st.st_mode):
            return "%s is not a regular file" % rel
    real_base = os.path.realpath(base)
    real = os.path.realpath(base / rel)
    if os.path.commonpath([real_base, real]) != real_base:
        return "%s resolves outside the store" % rel
    return None


def _plain_dir(path: Path) -> bool:
    """path is a directory, itself no link or junction."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and not (getattr(st, "st_file_attributes", 0) & _REPARSE_POINT)


def _plain_bytes(base: Path, rel: str):
    """The bytes at base/rel, or None if it does not exist. Raises
    ValueError if any component is a link or junction (_link_problem)."""
    problem = _link_problem(base, rel)
    if problem:
        raise ValueError(problem)
    p = base / rel
    if not os.path.lexists(p):
        return None
    return p.read_bytes()


@dataclass
class RecoverResult:
    removed: list = field(default_factory=list)
    left_staged: list = field(default_factory=list)


def _staging_candidates(root) -> list:
    git_dir = Path(root) / ".git"
    if os.path.lexists(marker_path(root)):
        return []
    try:
        names = sorted(os.listdir(git_dir))
    except OSError:
        return []
    return [n for n in names if _STAGING.fullmatch(n)]


def _is_restore_staging(git_dir: Path, name: str) -> bool:
    """name is a plain directory whose staging manifest, the first thing a
    restore writes into it, names the nonce in its name."""
    if not _plain_dir(git_dir / name):
        return False
    try:
        data = _plain_bytes(git_dir / name, STAGING_MANIFEST)
        manifest = json.loads(data.decode("utf-8")) if data is not None else None
    except (ValueError, OSError, UnicodeDecodeError):
        return False
    return isinstance(manifest, dict) and staging_name(str(manifest.get("nonce"))) == name


def leftover_staging(root) -> list:
    """Staging directories a restore left in .git with no marker: harmless,
    since no read consults them, and cleared by restore-recover. Only a
    directory whose staging manifest names its own nonce counts."""
    git_dir = Path(root) / ".git"
    return [n for n in _staging_candidates(root) if _is_restore_staging(git_dir, n)]


def foreign_staging(root) -> list:
    """Directories named like restore staging but without a manifest naming
    them: doctor reports them, and restore-recover leaves them alone."""
    git_dir = Path(root) / ".git"
    return [n for n in _staging_candidates(root) if not _is_restore_staging(git_dir, n)]


def recover(store, confirm_as_person: bool = False) -> list:
    """Clear a restore that did not finish and whose marker stayed, without
    letting a read that overlapped it pass. Tier 3: a person confirms.

    Recovery trusts the store's own .git bookkeeping: the marker, the
    staging directory and the commit. A process able to forge those can
    already delete the files itself, so forgery is out of scope, as it is
    for every receipt (SECURITY.md). What recovery rules out is acting on a
    coincidence: each restore has a random nonce, and recovery acts only
    when the marker, the staging directory's name, every temporary file's
    name and the restore commit's `Tendmem-Restore:` trailer all carry it.

    Under the store lock, in order:

    1. read the marker: the nonce, the commit before the restore, each
       file's digest, the staging directory, and the restore commit once it
       landed; the staging directory must be named for the nonce;
    2. prove the restore's own write set. If HEAD is the commit before the
       restore, the commit did not land: the write set is the staging
       directory, each file with the marker's digest. Otherwise HEAD's
       parent must be the commit before the restore, its message must carry
       the nonce, HEAD must be the recorded restore commit when one was
       recorded, and every file must be one HEAD added, with the marker's
       digest; with no commit recorded, HEAD must add exactly the marker's
       files and change nothing else;
    3. check every path component for links and junctions, that each file
       still present has its digest, and that each temporary file named for
       the nonce holds a prefix of its bytes;
    4. move HEAD back if the restore commit landed;
    5. unstage and remove exactly those files and temporary files;
    6. move the restore epoch;
    7. remove the marker;
    8. remove the staging directory, best effort: a leftover one with no
       marker is harmless, doctor reports it, and restore-recover with no
       marker clears it.

    Steps 1 to 3 change nothing. If any of steps 1 to 7 fails, the marker
    stays and the error names the step; running restore-recover again
    resumes, since the staging directory, the proof for a commit that is no
    longer HEAD, goes last. Returns what was removed."""
    from .person import require_person
    from .export import RECEIPT_PATH

    sm = _store_mod()
    root = store.root
    git_dir = root / ".git"
    marker = marker_path(root)

    def stop(step, why):
        raise StoreError("restore-recover stopped at %s: %s. The marker stays, so the store is still "
                         "refused; fix the cause and run it again" % (step, why))

    with store._lock(unfinished_restore_ok=True):
        if not os.path.lexists(marker):
            left = leftover_staging(root)
            if not left:
                raise StoreError("no unfinished restore to recover: %s is not present" % marker)
            require_person(confirm_as_person, "recover",
                           "Removing what a finished restore left in %s" % git_dir,
                           detail="\n".join("    .git/" + n for n in left))
            for n in left:
                _rmtree(git_dir / n)
            return RecoverResult(removed=[".git/" + n for n in left])

        step = "step 1, reading the marker"
        try:
            info = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            stop(step, "it cannot be read (%s)" % type(exc).__name__)
        if not isinstance(info, dict):
            stop(step, "it is not a restore marker")
        nonce, head, files = info.get("nonce"), info.get("head"), info.get("files")
        recorded, staging = info.get("commit"), info.get("staging")
        published, commit_time = info.get("published"), info.get("commit_time")
        publishing, message_sha = info.get("publishing"), info.get("commit_message_sha256")
        if not (isinstance(nonce, str) and _NONCE.fullmatch(nonce)):
            stop(step, "it carries no restore nonce, so nothing can be tied to this restore")
        if staging != staging_name(nonce):
            stop(step, "the staging directory it names is not the one for its nonce")
        if not (isinstance(head, str) and _COMMIT.fullmatch(head)):
            stop(step, "it does not name the commit before the restore")
        if recorded is not None and not (isinstance(recorded, str) and _COMMIT.fullmatch(recorded)):
            stop(step, "the restore commit it records is not a commit id")
        if not (isinstance(files, dict) and files and all(
                isinstance(rel, str) and (_PATH.fullmatch(rel) or RECEIPT_PATH.fullmatch(rel))
                and isinstance(d, str) and _DIGEST.fullmatch(d) for rel, d in files.items())):
            stop(step, "it does not list the restore's files with their digests")
        if not (isinstance(published, list) and all(isinstance(p, str) and p in files for p in published)):
            stop(step, "it does not record which of its files were published")
        if publishing is not None and not (
                isinstance(publishing, dict) and set(publishing) == {"path", "dev", "ino"}
                and publishing["path"] in files and publishing["path"] not in published
                and all(isinstance(publishing[k], int) and not isinstance(publishing[k], bool)
                        for k in ("dev", "ino")) and publishing["ino"] > 0):
            stop(step, "the file it records as being published is not one of its unpublished files "
                 "with a file identity")
        if message_sha is not None and not (isinstance(message_sha, str) and _DIGEST.fullmatch(message_sha)):
            stop(step, "the commit message digest it records is not a digest")
        if commit_time is not None and commit_epoch(commit_time) is None:
            stop(step, "the commit time it records is not a UTC timestamp")
        paths = sorted(files)

        step = "step 2, proving what the restore wrote"
        got = sm._git(root, "rev-parse", "HEAD", check=False)
        now = got.stdout.strip()
        if got.returncode != 0 or not _COMMIT.fullmatch(now):
            stop(step, "git could not read HEAD")
        expected = {}  # rel -> the exact bytes the restore wrote
        if now == head:
            # The commit did not land, or a recovery already moved HEAD
            # back: the staging directory is the proof.
            if not _plain_dir(git_dir / staging):
                stop(step, "the staging directory for this nonce is missing or not a plain directory")
            for rel in paths:
                try:
                    data = _plain_bytes(git_dir / staging, rel)
                except (ValueError, OSError) as exc:
                    stop(step, str(exc))
                if data is None or sm.sha256_bytes(data) != files[rel]:
                    stop(step, "%s is not in the staging set the restore wrote" % rel)
                expected[rel] = data
        else:
            parent = sm._git(root, "rev-parse", "HEAD^", check=False).stdout.strip()
            if parent != head:
                stop(step, "HEAD is neither the commit before the restore nor a commit on top of it")
            log = sm._git(root, "log", "-1", "--format=%ct%n%B", now, check=False)
            if log.returncode != 0:
                stop(step, "git could not read HEAD's message")
            committed_at, _, message = log.stdout.partition("\n")
            if "%s: %s" % (NONCE_TRAILER, nonce) not in [ln.strip() for ln in message.splitlines()]:
                stop(step, "HEAD's message does not carry this restore's nonce")
            if recorded is None and (message_sha is None
                                     or sm.sha256_bytes(message.strip().encode("utf-8")) != message_sha):
                stop(step, "no restore commit was recorded, and HEAD's message is not the one the "
                     "restore wrote")
            if recorded is None and (commit_epoch(commit_time) is None
                                     or committed_at.strip() != str(commit_epoch(commit_time))):
                stop(step, "no restore commit was recorded, and HEAD's committer date is not the "
                     "commit time the marker recorded (an amended commit has another)")
            if recorded is not None and now != recorded:
                stop(step, "HEAD is %s, not the restore commit %s the marker recorded" % (now, recorded))
            diff = sm._git(root, "diff", "--no-renames", "--name-status", head, now, check=False)
            changes = [line.split("\t", 1) for line in diff.stdout.splitlines() if line]
            if diff.returncode != 0 or any(len(c) != 2 for c in changes):
                stop(step, "git could not compare HEAD with the commit before the restore")
            added = {path for kind, path in changes if kind == "A"}
            if recorded is None and (len(added) != len(changes) or added != set(paths)):
                stop(step, "no restore commit was recorded, and HEAD does not add exactly the "
                     "marker's files and nothing else")
            for rel in paths:
                if rel not in added:
                    stop(step, "%s is not among the files the restore commit added" % rel)
                data = _git_bytes(root, "cat-file", "blob", "%s:%s" % (now, rel))
                if data is None or sm.sha256_bytes(data) != files[rel]:
                    stop(step, "%s in HEAD does not have the digest the marker records" % rel)
                expected[rel] = data

        step = "step 3, checking the files"
        temps = []
        for rel in paths:
            try:
                data = _plain_bytes(root, rel)
            except (ValueError, OSError) as exc:
                stop(step, str(exc))
            # Only files the marker records as published are ever removed:
            # a merely planned path may hold the user's own copy.
            if rel in published and data is not None and data != expected[rel]:
                stop(step, "%s changed since the restore published it" % rel)
            # Only a temporary file named for this restore's nonce, and
            # holding part of what it meant to write, is ever removed.
            temp_rel = publish_temp(Path(rel), nonce).as_posix()
            try:
                partial = _plain_bytes(root, temp_rel)
            except (ValueError, OSError) as exc:
                stop(step, str(exc))
            if partial is not None:
                if not expected[rel].startswith(partial):
                    stop(step, "%s does not hold part of what the restore wrote" % temp_rel)
                temps.append(temp_rel)

        # The file being published when the restore stopped is the
        # restore's only if it is the very file restore wrote: the identity
        # recorded from its temporary file, which a rename or link keeps.
        # Content alone never counts. With no identity recorded, only the
        # temporary file (above) is removed, never the destination.
        moved = []
        if publishing is not None:
            rel = publishing["path"]
            try:
                data = _plain_bytes(root, rel)
                identity = file_identity(root / rel) if data is not None else None
            except (ValueError, OSError) as exc:
                stop(step, str(exc))
            if (data is not None and data == expected[rel] and identity is not None
                    and identity == {"dev": publishing["dev"], "ino": publishing["ino"]}):
                moved.append(rel)
        ours = sorted(set(published) | set(moved))

        require_person(confirm_as_person, "recover",
                       "Recovering an unfinished restore in %s" % root,
                       detail="Removes these files the restore wrote, and returns HEAD to %s:\n%s"
                       % (head, "\n".join("    " + rel for rel in ours + temps)))

        step = "step 4, moving HEAD back"
        try:
            _checkpoint("recover-reset")
            if now != head and sm._git(root, "update-ref", "-m", "tendmem restore-recover", "HEAD", head,
                                       now, check=False).returncode != 0:
                stop(step, "git could not move HEAD")
        except OSError as exc:
            stop(step, exc.strerror or str(exc))

        step = "step 5, removing the restored files"
        failed, left_staged = [], []
        try:
            _checkpoint("recover-remove")
            # Unstage a path only while the index holds the restore's own
            # blob for it; any other staged content is the user's.
            for rel in ours:
                listed = sm._git(root, "ls-files", "-s", "--", rel, check=False)
                if listed.returncode != 0:
                    stop(step, "git could not read the index")
                if not listed.stdout.strip():
                    continue
                blob = listed.stdout.split()[1]
                data = _git_bytes(root, "cat-file", "blob", blob)
                if data is None or sm.sha256_bytes(data) != files[rel]:
                    left_staged.append(rel)
                    continue
                if sm._git(root, "reset", "-q", "--", rel, check=False).returncode != 0:
                    stop(step, "git could not unstage %s (is the index locked?)" % rel)
            for rel in temps + ours:
                try:
                    os.remove(root / rel)
                except FileNotFoundError:
                    pass
                except OSError:
                    failed.append(rel)
        except OSError as exc:
            stop(step, exc.strerror or str(exc))
        if failed:
            stop(step, "could not remove %s" % ", ".join(failed))

        step = "step 6, moving the restore epoch"
        try:
            _checkpoint("recover-epoch")
            bump_epoch(root)
        except OSError as exc:
            stop(step, exc.strerror or str(exc))

        step = "step 7, removing the marker"
        try:
            _checkpoint("recover-marker")
            os.remove(marker)
        except OSError as exc:
            stop(step, exc.strerror or str(exc))

        # Step 8, best effort: the store is recovered whatever happens here.
        try:
            _checkpoint("recover-staging")
            if _plain_dir(git_dir / staging):
                _rmtree(git_dir / staging)
        except OSError:
            pass
    return RecoverResult(removed=ours + temps, left_staged=left_staged)
