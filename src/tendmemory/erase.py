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
    # Per record: verified (the key was found here and destroyed),
    # unverified (--key-unverified: no key found here while its entry was),
    # not_present_here (neither entry nor key on this machine).
    key_status: dict = field(default_factory=dict)

    @property
    def verified(self) -> bool:
        return bool(self.key_status) and all(v == "verified" for v in self.key_status.values())

    @property
    def warnings(self) -> list:
        return key_warnings(self.key_status)


def key_warnings(key_status: dict) -> list:
    out = []
    unverified = sorted(t for t, v in key_status.items() if v == "unverified")
    absent = sorted(t for t, v in key_status.items() if v == "not_present_here")
    if unverified:
        out.append("the key of %s was not verified destroyed (--key-unverified): any other copy of its "
                   "entry together with its key stays readable" % ", ".join(unverified))
    if absent:
        out.append("neither the entry nor the key of %s is on this machine, so no key was destroyed "
                   "here: every other clone or backup that holds the sidecar must run erase there too"
                   % ", ".join(absent))
    return out


# ------------------------------------------------------------- the records


def _all_records(store) -> dict:
    """id -> (directory, path, record) for every parseable record file."""
    out = {}
    for d, p in store.iter_record_files():
        try:
            record, _ = split_record_file(read_text(p))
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
        try:
            payload = json.loads(read_text(path))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if isinstance(payload, dict) and payload.get("kind") == "erase" and payload.get("id") == rid:
            return path, payload
    return None


def _finish(store, rid: str, receipt, payload) -> EraseResult:
    """Commit an erase whose text and keys are gone but whose commit failed:
    exactly the files its receipt names, the records it moved to history/,
    and the receipt. Nothing is destroyed or rewritten again."""
    from .store import _git

    targets = [rid] + [t for t in payload.get("cascade") or [] if isinstance(t, str)]
    paths = [store.root / rel for rel in list(payload.get("files") or {}) + list(payload.get("purged") or [])]
    for tid in targets:
        moved = "records/%s.md" % tid
        if not (store.root / moved).exists() and \
                _git(store.root, "ls-tree", "--name-only", "HEAD", "--", moved).stdout.strip():
            paths.append(store.root / moved)
    paths.append(receipt)
    # Unstage what a failed attempt staged, so the commit below sees the same
    # state whether that attempt failed before or after `git add`.
    _git(store.root, "reset", "-q", "--", *[p.relative_to(store.root).as_posix() for p in paths])
    store._commit(paths, "tendmem erase: %s\n\nrecords: %d\nreceipt: %s\nfinished after a failed commit"
                  % (rid, len(targets), receipt.name))
    status = {t: (d.get("key_destroyed") if isinstance(d, dict) else None)
              for t, d in (payload.get("destroyed") or {}).items()}
    return EraseResult(rid, targets[1:], receipt, list(payload.get("residue") or RESIDUE),
                       sorted(payload.get("purged") or []), bool(payload.get("block_recapture")), status)


def _erase(store, rid: str, confirm_as_person: bool, block_recapture: bool,
           key_unverified: bool = False) -> EraseResult:
    from .person import require_person
    from .store import StoreError, _ts, sha256_bytes, unsafe_id, valid_id

    if not valid_id(rid) or unsafe_id(rid):
        raise StoreError("not a usable record id")
    with store._lock():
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
            if pending is None:
                raise StoreError("%s is already erased" % rid)
            return _finish(store, rid, *pending)
        cascade = descendants(records, rid)
        plain = [c for c in cascade if not records[c][2].get("sensitive")]
        if plain:
            raise StoreError(
                "%s derives from %s and is not sensitive, so it may hold derived text in git that erase "
                "cannot reach. Nothing was erased. Scrub it with `tendmem scrub %s`, then erase %s"
                % (", ".join(plain), rid, " ".join(plain), rid))
        targets = [rid] + [c for c in cascade if records[c][2].get("status") != "erased"]
        keys = sidecar.key_store(store.root, everywhere=True)
        # Each key is destroyed where capture made it. With a locator, that key
        # store must be reachable now. Without one (lost, or a clone that never
        # had it), every reachable key store is searched. Every store must
        # answer before anything is destroyed: a locked or failing keyring
        # stops the erase here, with the text intact.
        key_here, unverified = {}, []
        for tid in targets:
            block = records[tid][2].get("sidecar")
            block = block if isinstance(block, dict) else {}
            kid = block.get("key_id") or sidecar.record_key_id(tid)
            where = sidecar.read_locator(store.root, tid)
            if where is not None and keys.find(where) is None:
                raise StoreError(
                    "the key of %s was made in the %s recorded at its capture, which is not reachable with "
                    "the current TENDMEM_KEYS and TENDMEM_KEY_DIR; nothing was destroyed. Restore that "
                    "setting and run erase again" % (tid, sidecar.KIND_NAMES[where["kind"]]))
            key_here[tid] = keys.get(kid, strict=True) is not None
            if not key_here[tid] and where is None and sidecar.entry_path(store.root, tid).exists():
                if not key_unverified:
                    raise StoreError(
                        "%s has its encrypted entry here, no record of which key store made its key, and "
                        "its key is in none of the places checked: %s. Nothing was destroyed. Point "
                        "TENDMEM_KEYS or TENDMEM_KEY_DIR at the key and run erase again, or pass "
                        "--key-unverified to erase without destroying the key; any other copy of the "
                        "entry together with the key then stays readable" % (tid, keys.describe()))
                unverified.append(tid)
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
            "This deletes each sidecar entry and destroys each key on this machine. It cannot be undone.",
            "The stubs stay in history/ with status erased, by %s." % principal,
            "Not reached by this erase:",
        ] + ["  - " + r for r in RESIDUE]
        if block_recapture:
            detail.append("Cost: " + RECAPTURE_COST)
        absent = [t for t in targets if not key_here[t]]
        if absent:
            detail.append("No key for %s is on this machine, so this erase cannot verify that a key was "
                          "destroyed." % ", ".join(absent))
        require_person(confirm_as_person, rid, "Erasing %s" % rid, "\n".join(detail),
                       consequence="destroys text that cannot be recovered")
        recapture_digests = {}
        if recapture:
            store_key = keys.get_or_create(store_key_id(store))
            recapture_digests = {tid: sidecar.keyed_digest(store_key, claim)
                                 for tid, claim in recapture.items()}
        # Destroy first. A failure after this point leaves stubs whose text is
        # already gone; running erase again finishes the job.
        destroyed = {}
        for tid in targets:
            stub = records[tid][2]
            block = stub.get("sidecar") if isinstance(stub.get("sidecar"), dict) else {}
            kid = block.get("key_id") or sidecar.record_key_id(tid)
            entry_gone = sidecar.delete_entry(store.root, tid)
            key_gone = keys.destroy(kid)
            if sidecar.entry_path(store.root, tid).exists() or keys.get(kid, strict=True) is not None:
                raise StoreError("the entry or key of %s is still present; nothing was committed" % tid)
            status = ("verified" if key_gone else "unverified" if tid in unverified else "not_present_here")
            destroyed[tid] = {"entry_deleted": entry_gone, "key_destroyed": status}
        at = _ts(store.clock())
        written, removed = [], []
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
            replace_file(target, render_record_file(new, "").encode("utf-8"))
            written.append(target)
            if path != target:
                os.remove(path)
                removed.append(path)
        purged = purge_references(store, set(targets))
        payload = {
            "kind": "erase", "id": rid, "cascade": targets[1:], "by": principal,
            "block_recapture": bool(block_recapture), "destroyed": destroyed,
            "files": {p.relative_to(store.root).as_posix(): sha256_bytes(p.read_bytes()) for p in written},
            "purged": sorted(p.relative_to(store.root).as_posix() for p in purged["tracked"]),
            "residue": list(RESIDUE),
            "key_warnings": key_warnings({t: d["key_destroyed"] for t, d in destroyed.items()}),
            "no_history_rewrite": "Nothing committed ever held the text; the stub's digest was keyed "
                                  "with the destroyed key.",
        }
        if block_recapture:
            payload["recapture_cost"] = RECAPTURE_COST
        receipt = store._write_receipt(payload)
        paths = written + removed + purged["tracked"] + [receipt]
        message = "tendmem erase: %s\n\nrecords: %d\nreceipt: %s" % (rid, len(targets), receipt.name)
        try:
            store._commit(paths, message)
        except StoreError as exc:
            raise StoreError("the text and keys of %s are destroyed, but the commit failed (%s); run "
                             "`tendmem erase %s` again to finish" % (", ".join(targets), exc, rid)) from None
        return EraseResult(rid, targets[1:], receipt, list(RESIDUE),
                           sorted(p.relative_to(store.root).as_posix() for p in purged["tracked"]),
                           bool(block_recapture), {t: d["key_destroyed"] for t, d in destroyed.items()})


# -------------------------------------------------- recapture after an erase


def recaptured(store, claim: str):
    """(erased id or None, warning or None): whether an erase that opted in
    to blocking recapture covers this claim."""
    digests = []
    for _, p in store.iter_record_files(("history",)):
        try:
            record, _ = split_record_file(read_text(p))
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


def _rewrite_json(path: Path, ids) -> bool:
    try:
        data = json.loads(read_text(path))
    except (OSError, ValueError):
        return False
    new = clean(data, ids)
    if new == data:
        return False
    replace_file(path, (json.dumps(new, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8"))
    return True


def _rewrite_jsonl(path: Path, ids) -> bool:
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
    if changed:
        replace_file(path, ("".join(x + "\n" for x in out)).encode("utf-8"))
    return changed


def purge_references(store, ids) -> dict:
    """Clean every place outside the sidecar that can name the erased
    records. Returns {"tracked": [paths changed or removed in git],
    "local": [untracked paths changed]}.

    proposals/**.json, rejections.jsonl and .local/reads/*.jsonl: an object
    that names an erased id keeps its ids, actions, kinds and times, and
    every other value (a plain digest, a quote, a reason) becomes "[erased]".
    inbox/*.json: a draft that names an erased id anywhere is removed; it
    derives from a record that no longer has text. .derived/: the erased
    ids' check results and queue entries are dropped, and the hot set and
    index files are deleted so they are rebuilt from eligible records."""
    root = store.root
    tracked, local = [], []
    for path in sorted((root / "proposals").rglob("*.json")):
        if path.is_file() and _rewrite_json(path, ids):
            tracked.append(path)
    rej = root / "rejections.jsonl"
    if rej.is_file() and _rewrite_jsonl(rej, ids):
        tracked.append(rej)
    for path in sorted((root / "inbox").glob("*.json")):
        try:
            data = json.loads(read_text(path))
        except (OSError, ValueError):
            data = None
        if (data is not None and refers(data, ids, deep=True)) or (data is None and _names(read_text(path), ids)):
            os.remove(path)
            tracked.append(path)
    for path in sorted((root / ".local" / "reads").glob("*.jsonl")) if (root / ".local" / "reads").is_dir() else []:
        if _rewrite_jsonl(path, ids):
            local.append(path)
    local += purge_derived(store, ids)
    return {"tracked": tracked, "local": local}


def purge_derived(store, ids) -> list:
    """Drop the ids' check results and queue entries from .derived/, and
    delete the hot set and index files so they are rebuilt from eligible
    records. Returns the paths changed."""
    local = []
    derived = store.root / ".derived"
    for path in [derived / "checks.json"] + sorted((derived / "queue").glob("*.json")):
        try:
            data = json.loads(read_text(path))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        holder = data["records"] if isinstance(data.get("records"), dict) else data
        gone = [k for k in list(holder) if k in ids]
        for k in gone:
            del holder[k]
        if gone:
            replace_file(path, (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8"))
            local.append(path)
    for name in ("INDEX.md", "index", "reports"):
        target = derived / name
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
            local.append(target)
        elif target.is_file():
            os.remove(target)
            local.append(target)
    return local
