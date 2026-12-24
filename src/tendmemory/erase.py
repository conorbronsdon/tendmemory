"""`tendmem erase` (docs/MODULES.md section 7, DESIGN section 6 and store
test 6).

Erase is tier 3: a person, one record at a time, typed confirmation. For the
named sensitive record and every descendant through derived_from it deletes
the sidecar entry, destroys the record's key, and rewrites the stub in
history/ with `status: erased` and an `erasure` block. It then removes what
names the erased records from proposals, rejections, inbox drafts, read
receipts and derived data, writes an erase receipt with a residue list, and
commits. There is no history rewrite: nothing that was ever committed held
the text, and the only digest on the stub was keyed with the key that is now
gone.

`--block-recapture` (off by default, decision 41) writes a second digest of
the claim under a store-wide key so capture can refuse the same text again.
The cost is on the receipt: whoever holds that key can confirm a guess.
"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from . import sidecar
from .recordfile import RecordFileError, read_text, render_record_file, replace_file, split_record_file
from .schema import record_errors
from .textsafe import line

RESIDUE = (
    "backups, sync folders or other copies that hold this machine's keyring or key directory as it "
    "was before this erase, together with a copy of .sidecar/",
    "session transcripts and model provider logs that held the text",
    "content already loaded into a running agent session",
    "exports made with sensitive text (this version has no --with-sensitive export)",
    "the source documents the record was captured from",
    "old blocks of the deleted key and entry files on disk: an overwrite before deletion does not "
    "reach copies a journaling or copy-on-write file system or an SSD keeps",
)
RECAPTURE_COST = ("--block-recapture wrote a digest of the claim under a store-wide key so capture "
                  "can refuse the same text. Whoever holds that store key can confirm a guess of a "
                  "short claim, such as a phone number.")
ERASED = "[erased]"
# Keys whose short name values stay on an entry that names an erased record:
# ids, actions, kinds, times and counters. Every other value is replaced.
SAFE_KEYS = frozenset({"id", "item", "run", "target", "targets", "action", "kind", "status", "at",
                       "seq", "review_seq", "by", "outcome", "downgraded_from", "record", "records",
                       "parent", "parents", "successor", "superseded_by", "schema_version"})
SAFE_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/#-]{0,79}$")
PLAIN_DIGEST = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")


class EraseRefused(Exception):
    pass


@dataclass
class EraseResult:
    id: str
    cascade: list
    receipt: Path
    residue: list
    purged: list = field(default_factory=list)
    block_recapture: bool = False
    # Per record: destroyed (the key was found here, destroyed, and checked),
    # unverified (--key-unverified: its entry was here, no key was found),
    # not_present_here (neither entry nor key on this machine).
    key_status: dict = field(default_factory=dict)
    # True when the record was already erased in git and this run only
    # removed this machine's copy of its entry and key (no commit).
    local_cleanup: bool = False
    # Other things the person should know, such as receipts skipped as malformed.
    notes: list = field(default_factory=list)

    @property
    def verified(self) -> bool:
        return bool(self.key_status) and all(v == "destroyed" for v in self.key_status.values())

    @property
    def warnings(self) -> list:
        return key_warnings(self.key_status) + list(self.notes)


def _skipped_note(skipped: int) -> list:
    if not skipped:
        return []
    return ["%d receipt%s of kind erase at HEAD %s malformed (an id or cascade that is not text) and %s "
            "skipped" % (skipped, "" if skipped == 1 else "s", "is" if skipped == 1 else "are",
                         "was" if skipped == 1 else "were")]


def key_warnings(key_status: dict) -> list:
    out = []
    unverified = sorted(t for t, v in key_status.items() if v == "unverified")
    absent = sorted(t for t, v in key_status.items() if v == "not_present_here")
    if unverified:
        out.append("no key of %s was found on this machine (--key-unverified), so none was removed here: "
                   "any other copy of its entry together with its key stays readable" % ", ".join(unverified))
    if absent:
        out.append("neither the entry nor the key of %s is on this machine, so this erase reached no key: "
                   "every other clone or backup that holds the sidecar must run erase there too"
                   % ", ".join(absent))
    return out


NO_HISTORY_REWRITE = ("Nothing committed ever held the text, and the stub's digest was keyed with the "
                      "record's own key.")


_PURGE_DIRS = ("proposals", "inbox", ".local", ".local/reads", ".derived", ".derived/queue")


def _purge_paths(root: Path) -> list:
    """Every path purge_references may rewrite or remove, and the
    directories it walks."""
    out = [root / d for d in _PURGE_DIRS] + [root / "rejections.jsonl"]
    if (root / "proposals").is_dir() and not sidecar._is_link(root / "proposals"):
        out += sorted((root / "proposals").rglob("*.json"))
    out += sorted((root / "inbox").glob("*.json"))
    out += sorted((root / ".local" / "reads").glob("*.jsonl"))
    return out + derived_paths(root)


def derived_paths(root: Path) -> list:
    """Every path purge_derived may rewrite or remove."""
    derived = root / ".derived"
    out = [derived, derived / "queue", derived / "checks.json"] + sorted((derived / "queue").glob("*.json"))
    return out + [derived / n for n in ("INDEX.md", "index", "reports")]


def guard_destruction(store, keys, targets, stubs, records=None, receipt=None) -> None:
    """The one destructive-path check of an erase (sidecar.guard_paths),
    over every target at once: each record's entry and locator, its key
    file in every key directory and, for an erase that commits (records
    given), the record files it moves and every place it purges."""
    paths = []
    for tid in targets:
        paths += [sidecar.locator_path(store.root, tid), sidecar.entry_path(store.root, tid)]
        keys.guard(_key_id(stubs[tid], tid))
        if records is not None:
            paths += [records[tid][1], store.root / "history" / (tid + ".md")]
    if records is not None:
        paths += [store.root / "receipts"] + _purge_paths(store.root)
    if receipt is not None:
        paths.append(receipt)
        if os.path.lexists(receipt):
            raise sidecar.SidecarError("%s already exists, and the erase receipt is written there; "
                                       "nothing was removed" % receipt)
    sidecar.guard_paths(store.root, paths)


def _guarded(store, path):
    """path, once the destructive-path guard has passed it."""
    sidecar.guard_paths(store.root, [path])
    return path


def _plain_input(store, path):
    """Never open a link, a file under a link, or a special file for cleanup."""
    from .store import StoreError

    if not store._is_plain_file(path):
        raise StoreError("cannot read %s through a link or as a non-regular file"
                         % line(path.relative_to(store.root).as_posix()))
    return path


def _key_id(stub, tid):
    block = stub.get("sidecar") if isinstance(stub.get("sidecar"), dict) else {}
    return block.get("key_id") or sidecar.record_key_id(tid)


def _check_keys(store, keys, targets, stubs, key_unverified):
    """{id: key found here} for each target, or a refusal. A locator's key
    store must be reachable. An entry here whose key is found nowhere
    reachable needs --key-unverified, with or without a locator. Every store
    must answer: a failing keyring stops the erase with the text intact."""
    from .store import StoreError

    key_here = {}
    # Nothing is overwritten or removed through a link (checked for every
    # target before any material is touched).
    guard_destruction(store, keys, targets, stubs)
    for tid in targets:
        where = sidecar.read_locator(store.root, tid)
        if where is not None and keys.find(where) is None:
            raise StoreError(
                "the key of %s was made in the %s recorded at its capture, which is not reachable with "
                "the current TENDMEM_KEYS and TENDMEM_KEY_DIR; nothing was removed. Restore that "
                "setting and run erase again" % (tid, sidecar.KIND_NAMES[where["kind"]]))
        key_here[tid] = keys.get(_key_id(stubs[tid], tid), strict=True) is not None
        if not key_here[tid] and sidecar.entry_path(store.root, tid).exists() and not key_unverified:
            raise StoreError(
                "%s has its encrypted entry here, and its key is in none of the places checked: %s. "
                "Nothing was removed. Point TENDMEM_KEYS or TENDMEM_KEY_DIR at the key and run erase "
                "again, or pass --key-unverified to go on without it; any other copy of the entry "
                "together with the key then stays readable" % (tid, keys.describe()))
    return key_here


def _remove_local(store, keys, tid, stub):
    """Delete the entry and locator and destroy the key here; return
    (entry deleted, key outcome)."""
    from .store import StoreError

    kid = _key_id(stub, tid)
    entry_here = sidecar.entry_path(store.root, tid).exists()
    entry_gone = sidecar.delete_entry(store.root, tid)
    key_gone = keys.destroy(kid)
    if sidecar.entry_path(store.root, tid).exists() or keys.get(kid, strict=True) is not None:
        raise StoreError("the entry or key of %s is still present; nothing was committed" % tid)
    outcome = "destroyed" if key_gone else "unverified" if entry_here else "not_present_here"
    return entry_gone, outcome


def _local_material(store, keys, tid, stub) -> bool:
    return (sidecar.entry_path(store.root, tid).exists() or sidecar.locator_path(store.root, tid).exists()
            or keys.get(_key_id(stub, tid), strict=True) is not None)


MODE = "100644"  # every file erase writes is a regular, non-executable file


def _blob_of(store, data: bytes) -> str:
    """The git blob id of exactly these bytes (no line-ending changes)."""
    from .store import _blob_id

    return _blob_id(data, _git_bytes(store, "rev-parse", "HEAD").decode("ascii").strip())


def _git_bytes(store, *args, stdin=None) -> bytes:
    """Raw stdout of a git command in the store (blob bytes, -z listings)."""
    import subprocess

    from .store import StoreError, _store_git_args, git_env
    from .storelock import child_kwargs

    env = git_env()
    proc = subprocess.run(["git", "-C", str(store.root), *_store_git_args(store.root), *args],
                          cwd=str(store.root), capture_output=True, env=env, input=stdin,
                          **child_kwargs())
    if proc.returncode != 0:
        raise StoreError("git %s failed" % args[0])
    return proc.stdout


def _tree_entries(store, head, *paths) -> dict:
    """{exact path: (mode, type, oid)} at head for these pathspecs, read with
    -z so a path is compared byte for byte, case included."""
    out = {}
    for item in _git_bytes(store, "ls-tree", "-r", "-z", head, "--", *paths).split(b"\0"):
        if not item:
            continue
        meta, _, path = item.partition(b"\t")
        mode, kind, oid = meta.decode("ascii").split()
        out[path.decode("utf-8", "surrogateescape")] = (mode, kind, oid)
    return out


def _index_entries(store, *paths) -> dict:
    """{exact path: (mode, oid, stage)} in the index for these pathspecs."""
    out = {}
    for item in _git_bytes(store, "ls-files", "-s", "-z", "--", *paths).split(b"\0"):
        if not item:
            continue
        meta, _, path = item.partition(b"\t")
        mode, oid, stage = meta.decode("ascii").split()
        out[path.decode("utf-8", "surrogateescape")] = (mode, oid, stage)
    return out


def _erase_receipts_at(store, head) -> tuple:
    """(ids an erase receipt at head names, as its id or in its cascade;
    count of receipts skipped as malformed). Receipts are known by their
    parsed kind, never by file name."""
    from .store import parse_receipt

    named, skipped = set(), 0
    for rel, (mode, kind, oid) in sorted(_tree_entries(store, head, "receipts").items()):
        # A link (mode 120000) is a blob too, but not a receipt.
        if kind != "blob" or mode not in ("100644", "100755") or not rel.endswith(".json"):
            continue
        # Not JSON, or nested too deep to parse: not a receipt of any kind.
        payload = parse_receipt(_git_bytes(store, "cat-file", "blob", oid))
        if not isinstance(payload, dict) or payload.get("kind") != "erase":
            continue
        rid, cascade = payload.get("id"), payload.get("cascade") or []
        if not isinstance(rid, str) or not isinstance(cascade, list) or \
                not all(isinstance(c, str) for c in cascade):
            skipped += 1
            continue
        named.add(rid)
        named.update(cascade)
    return named, skipped


def _exact_file(store, path: Path) -> bool:
    """Is this a regular file reached without links, with exactly this case?"""
    if not store._is_plain_file(path):
        return False
    try:
        return path.name in os.listdir(path.parent)
    except OSError:
        return False


def _any_case(path: Path) -> bool:
    """A file or directory at path under any letter case."""
    try:
        return any(n.lower() == path.name.lower() for n in os.listdir(path.parent))
    except OSError:
        return False


def _committed_erasure(store, targets, head) -> int:
    """Refuse a local cleanup unless the commit head itself records each
    target as erased. Reads git objects, not `git status`, which hides
    assume-unchanged and skip-worktree paths and ignored files:

    - the tree at head has history/<id>.md, exact case, as a regular blob
      whose stub says erased, and no records/ or review/ file for the id;
    - the index holds that same blob at stage 0, and nothing for the id
      in records/ or review/;
    - the working tree file has exactly that name, is a regular file (not a
      link) and its bytes are that blob; no records/ or review/ file for the
      id exists under any letter case;
    - an erase receipt at head, known by its parsed kind, names the id.

    Returns how many malformed erase receipts at head were skipped."""
    from .store import RECORD_DIRS, StoreError

    named, skipped = _erase_receipts_at(store, head)
    for tid in targets:
        rel = "history/%s.md" % tid
        others = ["%s/%s.md" % (d, tid) for d in RECORD_DIRS if d != "history"]
        at_head = _tree_entries(store, head, rel, *others)
        entry = at_head.get(rel)
        committed = None
        if entry is not None and entry[1] == "blob" and entry[0] in ("100644", "100755"):
            data = _git_bytes(store, "cat-file", "blob", entry[2])
            try:
                committed, _ = split_record_file(data.decode("utf-8"))
            except (UnicodeDecodeError, RecordFileError):
                committed = None
        if not isinstance(committed, dict) or committed.get("status") != "erased" or \
                any(o in at_head for o in others):
            raise StoreError("%s is erased only in the working tree: HEAD does not hold its erased stub. "
                             "Nothing was removed" % tid)
        index = _index_entries(store, rel, *others)
        if index.get(rel) != (entry[0], entry[2], "0") or len(index) != 1:
            raise StoreError("the index holds another version of %s than HEAD does; nothing was removed"
                             % tid)
        path = store.root / "history" / (tid + ".md")
        if not _exact_file(store, path) or _blob_of(store, path.read_bytes()) != entry[2]:
            raise StoreError("the erased stub of %s differs from HEAD in the working tree; nothing was "
                             "removed" % tid)
        for o in others:
            if _any_case(store.root / o):
                raise StoreError("%s is in the working tree although HEAD records %s as erased; nothing "
                                 "was removed" % (o, tid))
        if tid not in named:
            raise StoreError("HEAD holds no erase receipt for %s, so its erased stub was not written by an "
                             "erase; nothing was removed" % tid)
    return skipped


def _local_cleanup(store, rid, records, keys, confirm_as_person, key_unverified) -> EraseResult:
    """The record is already erased in git (another clone erased it and this
    one pulled the tombstone), but this machine still holds its entry or key.
    Remove them here. Git already has the erased stub and its receipt, so
    this writes no commit and no receipt; the result says it was a local
    cleanup. HEAD is pinned before the checks, and everything is checked
    again after the person answers, right before anything is removed."""
    from .person import require_person
    from .store import StoreError, _git

    head = _git(store.root, "rev-parse", "--verify", "HEAD^{commit}").stdout.strip()
    targets = [t for t in [rid] + descendants(records, rid)
               if records[t][2].get("status") == "erased" and _local_material(store, keys, t, records[t][2])]
    skipped = _committed_erasure(store, targets, head)
    _check_keys(store, keys, targets, {t: records[t][2] for t in targets}, key_unverified)
    require_person(confirm_as_person, rid, "Removing this machine's copy of erased %s" % rid,
                   "%s is already erased in git. This removes the encrypted entry and key this machine "
                   "still holds for: %s. No commit is written." % (rid, ", ".join(targets)),
                   consequence="removes text that cannot be recovered")
    if _git(store.root, "rev-parse", "--verify", "HEAD^{commit}").stdout.strip() != head:
        raise StoreError("HEAD moved while the person was asked; nothing was removed. Run erase again")
    _committed_erasure(store, targets, head)
    _check_keys(store, keys, targets, {t: records[t][2] for t in targets}, key_unverified)
    status = {}
    for tid in targets:
        _, status[tid] = _remove_local(store, keys, tid, records[tid][2])
    return EraseResult(rid, targets[1:], None, list(RESIDUE), [], False, status, True,
                       _skipped_note(skipped))


# ------------------------------------------------------------- the records


def _all_records(store) -> dict:
    """id -> (directory, path, record) for every parseable record file."""
    out = {}
    for d, p in store.iter_record_files():
        try:
            record, _ = split_record_file(store._read_record_text(p))
        except (OSError, UnicodeDecodeError, RecordFileError):
            continue
        if isinstance(record, dict) and record.get("id") == p.stem:
            out[p.stem] = (d, p, record)
    return out


def descendants(records: dict, rid: str) -> list:
    """Every record that derives from rid, directly or through others, in
    the order a breadth-first walk meets them."""
    children = {}
    for cid, (_, _, record) in records.items():
        parents = record.get("derived_from")
        for pid in parents if isinstance(parents, list) else []:
            if isinstance(pid, str):
                children.setdefault(pid, []).append(cid)
    out, queue, seen = [], [rid], {rid}
    while queue:
        for cid in sorted(children.get(queue.pop(0), [])):
            if cid not in seen:
                seen.add(cid)
                out.append(cid)
                queue.append(cid)
    return out


def store_key_id(store) -> str:
    """The store-wide recapture key's id: tied to the store's first commit,
    which no erase changes and no scrub rewrites (init commits no record)."""
    from .store import StoreError, _git

    roots = sorted(_git(store.root, "rev-list", "--max-parents=0", "HEAD").stdout.split())
    if not roots:
        raise StoreError("the store has no commits")
    return "store-recapture-" + roots[0][:20]


# ------------------------------------------------------------------- erase


def erase(store, rid: str, confirm_as_person: bool, block_recapture: bool = False,
          key_unverified: bool = False) -> EraseResult:
    from .store import StoreError

    try:
        return _erase(store, rid, confirm_as_person, block_recapture, key_unverified)
    except sidecar.SidecarError as exc:
        raise StoreError("erase stopped: %s" % exc) from None


def _pending_receipt(store, rid: str):
    """The uncommitted receipt of an erase of rid whose commit failed, or
    None. Only an untracked receipt of kind erase for this id counts."""
    from .store import _git

    out = _git(store.root, "ls-files", "--others", "--exclude-standard", "--", "receipts").stdout
    # A commit can fail after `git add`: then the receipt is staged, not untracked.
    out += "\n" + _git(store.root, "diff", "--cached", "--name-only", "--diff-filter=A", "--",
                       "receipts").stdout
    for rel in sorted({line for line in out.splitlines() if line.strip()}):
        path = store.root / rel
        payload = store._read_receipt(path)
        if isinstance(payload, dict) and payload.get("kind") == "erase" and payload.get("id") == rid:
            return path, payload
    return None


def _pending_problem(store, rid: str, receipt, payload):
    """Why the working tree does not match an uncommitted erase receipt, or
    None. The receipt is a regular file (not a link); each stub it lists is
    history/<id>.md for the id or its cascade, a regular file with exactly
    the digest the receipt recorded and status erased; each purged path is
    one erase owns, at the digest the receipt recorded or absent where it
    recorded absence. Returns (problem or None, what the commit must stage:
    {path: (mode, blob id) or None})."""
    from .store import erase_owned, sha256_bytes, valid_id

    expect = {}
    if not _exact_file(store, receipt):
        return "the receipt is not a regular file", None
    expect[receipt] = (MODE, _blob_of(store, receipt.read_bytes()))
    cascade = payload.get("cascade") or []
    if not isinstance(cascade, list) or not all(isinstance(c, str) and valid_id(c) for c in cascade):
        return "its cascade is not a list of record ids", None
    targets = [rid] + cascade
    files = payload.get("files")
    if not isinstance(files, dict) or set(files) != {"history/%s.md" % t for t in targets}:
        return "it does not list exactly the erased stubs", None
    for rel, digest in files.items():
        path = store.root / rel
        data = path.read_bytes() if _exact_file(store, path) else None
        if data is None or sha256_bytes(data) != digest:
            return "%s is not the file it recorded" % rel, None
        try:
            stub, _ = split_record_file(data.decode("utf-8"))
        except (UnicodeDecodeError, RecordFileError):
            return "%s cannot be read" % rel, None
        if not isinstance(stub, dict) or stub.get("status") != "erased":
            return "%s is not an erased stub" % rel, None
        expect[path] = (MODE, _blob_of(store, data))
    purged = payload.get("purged") or []
    if not isinstance(purged, list) or not all(isinstance(x, str) and erase_owned(x) for x in purged):
        return "it lists a purged path erase does not own", None
    digests = payload.get("purged_sha256")
    if not isinstance(digests, dict) or set(digests) != set(purged):
        return "it does not record a digest or absence for each purged path", None
    for rel in purged:
        path, digest = store.root / rel, digests[rel]
        if digest is None:
            if os.path.lexists(path):
                return "%s was removed by the erase and is back" % rel, None
            expect[path] = None
            continue
        data = path.read_bytes() if _exact_file(store, path) else None
        if data is None or sha256_bytes(data) != digest:
            return "%s is not the file it recorded" % rel, None
        expect[path] = (MODE, _blob_of(store, data))
    for tid in targets:
        for d in ("records", "review"):
            moved = "%s/%s.md" % (d, tid)
            if _tree_entries(store, "HEAD", moved).get(moved):
                if os.path.lexists(store.root / moved):
                    return "%s was moved by the erase and is back" % moved, None
                expect[store.root / moved] = None
    return None, expect


def _finish(store, rid: str, receipt, payload, confirm_as_person: bool) -> EraseResult:
    """Commit an erase whose text and keys are gone but whose commit failed:
    exactly the files its receipt names, the records it moved to history/,
    and the receipt. Nothing is destroyed or rewritten again. The working
    tree must match the receipt, and a person confirms, before and after."""
    from .person import require_person
    from .store import StoreError, _git

    problem, expect = _pending_problem(store, rid, receipt, payload)
    if problem is None:
        require_person(confirm_as_person, rid, "Finishing the erase of %s" % rid,
                       "An erase of %s removed its text and keys, and its commit failed. This commits the "
                       "erased stubs and the receipt %s." % (rid, receipt.name),
                       consequence="commits an erase")
        problem, expect = _pending_problem(store, rid, receipt, payload)
    if problem is not None:
        raise StoreError("the working tree does not match its erase receipt %s (%s); nothing was "
                         "committed" % (receipt.name, problem))
    targets = [rid] + list(payload.get("cascade") or [])
    paths = list(expect)
    # Unstage what a failed attempt staged, so the commit below sees the same
    # state whether that attempt failed before or after `git add`.
    _git(store.root, "reset", "-q", "--", *[p.relative_to(store.root).as_posix() for p in paths])
    store._commit(paths, "tendmem erase: %s\n\nrecords: %d\nreceipt: %s\nfinished after a failed commit"
                  % (rid, len(targets), receipt.name), expect=expect)
    status = {t: (d.get("key") if isinstance(d, dict) else None)
              for t, d in (payload.get("sidecar") or {}).items()}
    return EraseResult(rid, targets[1:], receipt, list(payload.get("residue") or RESIDUE),
                       sorted(payload.get("purged") or []), bool(payload.get("block_recapture")), status)


def _erase(store, rid: str, confirm_as_person: bool, block_recapture: bool,
           key_unverified: bool = False) -> EraseResult:
    from .person import require_person
    from .store import StoreError, _ts, sha256_bytes, unsafe_id, valid_id

    if not valid_id(rid) or unsafe_id(rid):
        raise StoreError("not a usable record id")
    with store._lock(finishes="erase"):
        store._require_receipted_config()
        records = _all_records(store)
        if rid not in records:
            raise StoreError("no record %s" % rid)
        _, _, record = records[rid]
        if not record.get("sensitive"):
            raise StoreError("%s is not sensitive. Erase applies to sensitive records only; retract "
                             "it, or use break-glass `tendmem scrub` if its text must leave git" % rid)
        if record.get("status") == "erased":
            pending = _pending_receipt(store, rid)
            if pending is not None:
                return _finish(store, rid, *pending, confirm_as_person)
            keys = sidecar.key_store(store.root, everywhere=True)
            if _local_material(store, keys, rid, record) or any(
                    records[c][2].get("status") == "erased" and _local_material(store, keys, c, records[c][2])
                    for c in descendants(records, rid)):
                return _local_cleanup(store, rid, records, keys, confirm_as_person, key_unverified)
            raise StoreError("%s is already erased" % rid)
        cascade = descendants(records, rid)
        plain = [c for c in cascade if not records[c][2].get("sensitive")]
        if plain:
            raise StoreError(
                "%s derives from %s and is not sensitive, so it may hold derived text in git that erase "
                "cannot reach. Nothing was erased. Scrub it with `tendmem scrub %s`, then erase %s"
                % (", ".join(plain), rid, " ".join(plain), rid))
        targets = [rid] + [c for c in cascade if records[c][2].get("status") != "erased"]
        keys = sidecar.key_store(store.root, everywhere=True)
        # Each key is destroyed where capture made it (_check_keys).
        key_here = _check_keys(store, keys, targets, {t: records[t][2] for t in targets}, key_unverified)
        recapture = {}
        if block_recapture:
            for tid in targets:
                entry, why = sidecar.open_entry(store.root, records[tid][2], keys)
                if entry is None:
                    raise StoreError("--block-recapture needs the text of %s to digest it, and %s"
                                     % (tid, why))
                recapture[tid] = entry["claim"]
        principal = str(store.config.get("principal") or "owner")
        detail = [
            "Erase %s%s." % (rid, " and the records derived from it: %s" % ", ".join(targets[1:])
                             if len(targets) > 1 else ""),
            "This deletes each sidecar entry and destroys each key found on this machine. It cannot be "
            "undone.",
            "The stubs stay in history/ with status erased, by %s." % principal,
            "Not reached by this erase:",
        ] + ["  - " + r for r in RESIDUE]
        if block_recapture:
            detail.append("Cost: " + RECAPTURE_COST)
        absent = [t for t in targets if not key_here[t]]
        if absent:
            detail.append("No key for %s is on this machine, so this erase will remove no key for it."
                          % ", ".join(absent))
        _refuse_dirty_inputs(store, targets)
        _refuse_unreadable_inputs(store, targets)
        destination = store._receipt_destination("erase")
        guard_destruction(store, keys, targets, {t: records[t][2] for t in targets}, records, destination[1])
        require_person(confirm_as_person, rid, "Erasing %s" % rid, "\n".join(detail),
                       consequence="destroys text that cannot be recovered")
        _refuse_dirty_inputs(store, targets)
        _refuse_unreadable_inputs(store, targets)
        guard_destruction(store, keys, targets, {t: records[t][2] for t in targets}, records, destination[1])
        recapture_digests = {}
        if recapture:
            store_key = keys.get_or_create(store_key_id(store))
            recapture_digests = {tid: sidecar.keyed_digest(store_key, claim)
                                 for tid, claim in recapture.items()}
        # Destroy first. A failure after this point leaves stubs whose text is
        # already gone; running erase again finishes the job.
        outcomes = {}
        for tid in targets:
            entry_gone, outcome = _remove_local(store, keys, tid, records[tid][2])
            outcomes[tid] = {"entry_deleted": entry_gone, "key": outcome}
        at = _ts(store.clock())
        written, removed, stub_bytes = [], [], {}
        for tid in targets:
            d, path, stub = records[tid]
            new = copy.deepcopy(stub)
            new["status"] = "erased"
            new.pop("sidecar", None)
            new["erasure"] = {"at": at, "by": principal}
            if tid in recapture_digests:
                new["erasure"]["recapture_digest"] = recapture_digests[tid]
            errors = record_errors(new, "minimal", authority=False)
            if errors:
                raise StoreError("the erased stub of %s fails the core schema at %s; its text and key are "
                                 "gone, and nothing was committed" % (tid, sorted({e.split(":")[0] for e in errors})))
            target = store.root / "history" / (tid + ".md")
            data = render_record_file(new, "").encode("utf-8")
            replace_file(_guarded(store, target), data)
            written.append(target)
            stub_bytes[target] = data
            if path != target:
                os.remove(_guarded(store, path))
                removed.append(path)
        purged = purge_references(store, set(targets))
        # The bytes this erase wrote, or the absence it made, for every path it
        # commits: recorded on the receipt and bound to the commit (expect).
        purged_bytes = {p: (_plain_input(store, p).read_bytes() if os.path.lexists(p) else None)
                        for p in purged["tracked"]}
        payload = {
            "kind": "erase", "id": rid, "cascade": targets[1:], "by": principal,
            "block_recapture": bool(block_recapture), "sidecar": outcomes,
            "files": {p.relative_to(store.root).as_posix(): sha256_bytes(stub_bytes[p]) for p in written},
            "purged": sorted(p.relative_to(store.root).as_posix() for p in purged["tracked"]),
            "purged_sha256": {p.relative_to(store.root).as_posix(): (None if b is None else sha256_bytes(b))
                              for p, b in purged_bytes.items()},
            "residue": list(RESIDUE),
            "key_warnings": key_warnings({t: d["key"] for t, d in outcomes.items()}),
            "no_history_rewrite": NO_HISTORY_REWRITE,
        }
        if block_recapture:
            payload["recapture_cost"] = RECAPTURE_COST
        receipt = store._write_receipt(payload, destination)
        expect = {p: (MODE, _blob_of(store, b)) for p, b in stub_bytes.items()}
        expect.update({p: None for p in removed})
        expect.update({p: (None if b is None else (MODE, _blob_of(store, b))) for p, b in purged_bytes.items()})
        expect[receipt] = (MODE, _blob_of(store, _plain_input(store, receipt).read_bytes()))
        paths = written + removed + purged["tracked"] + [receipt]
        message = "tendmem erase: %s\n\nrecords: %d\nreceipt: %s" % (rid, len(targets), receipt.name)
        try:
            store._commit(paths, message, expect=expect)
        except StoreError as exc:
            raise StoreError("the local entries of %s are removed, with each key as the receipt says, but "
                             "the commit failed (%s); run "
                             "`tendmem erase %s` again to finish" % (", ".join(targets), exc, rid)) from None
        return EraseResult(rid, targets[1:], receipt, list(RESIDUE),
                           sorted(p.relative_to(store.root).as_posix() for p in purged["tracked"]),
                           bool(block_recapture), {t: d["key"] for t, d in outcomes.items()})


# -------------------------------------------------- recapture after an erase


def recaptured(store, claim: str):
    """(erased id or None, warning or None): whether an erase that opted in
    to blocking recapture covers this claim."""
    digests = []
    for _, p in store.iter_record_files(("history",)):
        try:
            record, _ = split_record_file(store._read_record_text(p))
        except (OSError, UnicodeDecodeError, RecordFileError):
            continue
        erasure = record.get("erasure") if isinstance(record, dict) else None
        if isinstance(erasure, dict) and isinstance(erasure.get("recapture_digest"), str):
            digests.append((record.get("id"), erasure["recapture_digest"]))
    if not digests:
        return None, None
    try:
        key = sidecar.key_store(store.root).get(store_key_id(store))
    except Exception:  # noqa: BLE001 - no key store or no commit: cannot compare
        key = None
    if key is None:
        return None, ("an erase blocked recapture, but the store key is not on this machine, so this "
                      "capture could not be compared with the erased text")
    mine = sidecar.keyed_digest(key, claim)
    for rid, digest in digests:
        if digest == mine:
            return rid, None
    return None, None


# ---------------------------------------------- what else names the record


def _names(value: str, ids) -> bool:
    for rid in ids:
        if re.search(r"(?<![a-z0-9-])%s(?![a-z0-9-])" % re.escape(rid), value):
            return True
    return False


def refers(obj, ids, deep: bool = False) -> bool:
    if isinstance(obj, str):
        return _names(obj, ids)
    if isinstance(obj, list):
        return any(refers(v, ids, deep) if (deep or isinstance(v, str)) else False for v in obj)
    if isinstance(obj, dict):
        for v in obj.values():
            if isinstance(v, str) and _names(v, ids):
                return True
            if isinstance(v, list) and any(isinstance(x, str) and _names(x, ids) for x in v):
                return True
            if deep and isinstance(v, (dict, list)) and refers(v, ids, True):
                return True
    return False


def _safe(key, value) -> bool:
    return (key in SAFE_KEYS and isinstance(value, str) and bool(SAFE_VALUE.match(value))
            and not PLAIN_DIGEST.match(value))


def _strip(obj, key=None):
    """Everything under an object that names an erased record: ids, actions,
    kinds, times and numbers stay; every other value is replaced."""
    if isinstance(obj, dict):
        return {k: _strip(v, k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_strip(v, key) for v in obj]
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    return obj if _safe(key, obj) else ERASED


def clean(obj, ids):
    """obj with every object that names an erased record stripped."""
    if isinstance(obj, dict):
        if refers(obj, ids):
            return _strip(obj)
        return {k: clean(v, ids) for k, v in obj.items()}
    if isinstance(obj, list):
        return [clean(v, ids) for v in obj]
    return obj


def _rewrite_json(store, path: Path, ids, write: bool) -> bool:
    try:
        data = json.loads(read_text(path))
    except (OSError, ValueError):
        return False
    new = clean(data, ids)
    if new == data:
        return False
    out = (json.dumps(new, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    if write:
        replace_file(_guarded(store, path), out)
    return True


def _rewrite_jsonl(store, path: Path, ids, write: bool) -> bool:
    try:
        lines = read_text(path).splitlines()
    except OSError:
        return False
    out, changed = [], False
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            if _names(line, ids):
                changed = True  # unparseable and names the record: dropped
                continue
            out.append(line)
            continue
        new = clean(entry, ids)
        changed = changed or new != entry
        out.append(json.dumps(new, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                   if new != entry else line)
    if changed and write:
        replace_file(_guarded(store, path), ("".join(x + "\n" for x in out)).encode("utf-8"))
    return changed


def _tracked_inputs(store) -> set:
    """The erase-owned paths git tracks (in the index)."""
    return set(_index_entries(store, "proposals", "rejections.jsonl", "inbox"))


def _input_candidates(store, ids) -> list:
    """Erase-owned files in the working tree whose text names an id."""
    root = store.root
    found = [p for p in sorted((root / "proposals").rglob("*.json")) if p.is_file()]
    found += [root / "rejections.jsonl"] if (root / "rejections.jsonl").is_file() else []
    found += [p for p in sorted((root / "inbox").glob("*.json")) if p.is_file()]
    out = []
    for p in found:
        try:
            text = read_text(_plain_input(store, p))
        except (OSError, UnicodeDecodeError):
            text = ""
        if _names(text, ids):
            out.append(p)
    return out


# JSON nested deeper than the parser or the cleaning walk can follow.
# Only a relative, single-line filename is added, never any file content.
NESTED = ("a file erase must clean (under proposals/, inbox/, .local/reads/ or .derived/, or "
          "rejections.jsonl) holds JSON nested too deeply to read; nothing was erased. Remove or fix "
          "that file, then run erase again")


def _clean_input(store, path, ids, write, clean_file):
    """Catch both parser and traversal overflows at their file boundary."""
    from .store import StoreError

    if not os.path.lexists(path):
        return False
    _plain_input(store, path)
    try:
        return clean_file(store, path, ids, write)
    except RecursionError:
        name = line(path.relative_to(store.root).as_posix())
        # Only the dry run precedes destruction. Do not claim that nothing
        # changed if the file was swapped after the last check.
        if write:
            raise StoreError("could not finish cleaning %s. JSON is nested too deeply to read" % name) from None
        raise StoreError("%s. Affected file %s" % (NESTED, name)) from None


def _refuse_unreadable_inputs(store, ids) -> None:
    """Run the cleaning erase does after destroying the keys, writing
    nothing, so a file it cannot parse or walk stops the erase before
    anything is destroyed. Only a RecursionError stops it; a file that is
    not JSON at all is skipped here as it is in the cleaning."""
    from .store import StoreError

    try:
        purge_references(store, set(ids), write=False)
    except RecursionError:
        raise StoreError(NESTED) from None


def _refuse_dirty_inputs(store, ids) -> None:
    from .store import StoreError

    dirty = dirty_inputs(store, set(ids))
    if dirty:
        raise StoreError("%s name an erased record and have uncommitted changes; erase commits the files "
                         "it cleans whole, so commit or discard those changes first. Nothing was erased"
                         % ", ".join(map(line, dirty)))


def dirty_inputs(store, ids) -> list:
    """Tracked erase-owned files that name an id and whose working-tree
    bytes or index entry differ from HEAD. Erase commits the files it
    cleans whole, so an edit in one would ride along in the erase commit.
    Bytes are compared raw, with no line-ending normalization."""
    head = _tree_entries(store, "HEAD", "proposals", "rejections.jsonl", "inbox")
    index = _index_entries(store, "proposals", "rejections.jsonl", "inbox")
    out = []
    for p in _input_candidates(store, ids):
        rel = p.relative_to(store.root).as_posix()
        if rel not in index and rel not in head:
            continue  # untracked: cleaned here, never committed
        at_head, staged = head.get(rel), index.get(rel)
        if (at_head is None or staged is None or staged[:2] != (at_head[0], at_head[2]) or staged[2] != "0"
                or not _exact_file(store, p) or _blob_of(store, p.read_bytes()) != at_head[2]):
            out.append(rel)
    return out


def _remove_draft(store, path, ids, write):
    text = read_text(path)
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    matched = refers(data, ids, deep=True) if data is not None else _names(text, ids)
    if matched and write:
        os.remove(_guarded(store, path))
    return matched


def purge_references(store, ids, write: bool = True) -> dict:
    """Clean every place outside the sidecar that can name the erased
    records. Returns {"tracked": [paths changed or removed in git],
    "local": [untracked paths changed]}. A file git does not track is
    cleaned in place and left out of the erase commit.

    proposals/**.json, rejections.jsonl and .local/reads/*.jsonl: an object
    that names an erased id keeps its ids, actions, kinds and times, and
    every other value (a plain digest, a quote, a reason) becomes "[erased]".
    inbox/*.json: a draft that names an erased id anywhere is removed; it
    derives from a record that no longer has text. .derived/: the erased
    ids' check results and queue entries are dropped, and the hot set and
    index files are deleted so they are rebuilt from eligible records.
    With write False everything is read and cleaned in memory and nothing
    is changed: erase's preflight (_refuse_unreadable_inputs)."""
    root = store.root
    tracked, local = [], []
    in_git = _tracked_inputs(store)

    def note(path):
        (tracked if path.relative_to(root).as_posix() in in_git else local).append(path)

    for path in sorted((root / "proposals").rglob("*.json")):
        if _clean_input(store, path, ids, write, _rewrite_json):
            note(path)
    rej = root / "rejections.jsonl"
    if _clean_input(store, rej, ids, write, _rewrite_jsonl):
        note(rej)
    for path in sorted((root / "inbox").glob("*.json")):
        if _clean_input(store, path, ids, write, _remove_draft):
            note(path)
    for path in sorted((root / ".local" / "reads").glob("*.jsonl")) if (root / ".local" / "reads").is_dir() else []:
        if _clean_input(store, path, ids, write, _rewrite_jsonl):
            local.append(path)
    local += purge_derived(store, ids, write)
    return {"tracked": tracked, "local": local}


def _clean_checks(store, path, ids, write):
    try:
        data = json.loads(read_text(path))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    holder = data["records"] if isinstance(data.get("records"), dict) else data
    gone = [k for k in list(holder) if k in ids]
    for k in gone:
        del holder[k]
    if gone:
        out = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")
        if write:
            replace_file(_guarded(store, path), out)
    return bool(gone)


def purge_derived(store, ids, write: bool = True) -> list:
    """Drop the ids' check results and queue entries from .derived/, and
    delete the hot set and index files so they are rebuilt from eligible
    records. Returns the paths changed."""
    local = []
    derived = store.root / ".derived"
    for path in [derived / "checks.json"] + sorted((derived / "queue").glob("*.json")):
        if _clean_input(store, path, ids, write, _clean_checks):
            local.append(path)
    for name in ("INDEX.md", "index", "reports"):
        target = derived / name
        if not write:
            continue
        if target.is_dir():
            shutil.rmtree(_guarded(store, target), ignore_errors=True)
            local.append(target)
        elif target.is_file():
            os.remove(_guarded(store, target))
            local.append(target)
    return local
