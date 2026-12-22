"""`tendmem scrub`: break-glass history rewrite (DESIGN section 6, store
test 21). For sensitive content that reached git because it was not flagged
sensitive at capture.

1. A person names record ids.
2. The kernel lists every path they occupied at any commit, found by id and
   file history: records/, history/ and review/ files, inbox drafts that
   name the id, and each proposals/<run>/ directory that names it. It also
   lists records in the current tree that link to a target, share its
   subject or mention its id, for the person to read. It does not add them.
3. The person passes --rewrite-history and types the confirmation.
4. The kernel rewrites every commit so those paths exist in none, deletes
   remote-tracking refs (they describe remotes that still hold the old
   history), expires reflogs, prunes unreachable objects and cleans the
   derived data.
5. It does not push, anywhere. Pushing a rewritten history is the user's
   act. The receipt lists the remotes in remotes.jsonl, current or former,
   with what each still holds and what it needs. That ledger is not every
   place the store was pushed (see remotes.py), and the receipt says so.
6. It writes a scrub receipt and commits it with the ledger.

Commits are rewritten one for one, with their messages, authors and dates
kept; a commit left empty stays, so receipts keep the commits that added
them. Signatures on rewritten commits and tags are dropped: they signed the
old content.
"""
from __future__ import annotations

import hashlib
import os
import re
import shlex
import subprocess
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from . import remotes, sidecar
from .recordfile import RecordFileError, split_record_file

RESIDUE = (
    "other clones of this store, and every copy made from them",
    "every remote in remotes.jsonl, until everything on it that holds the old history is replaced or "
    "deleted, and the host's backups",
    "any other place this store was pushed. remotes.jsonl holds one `url` per remote, from git's config at "
    "the times tendmem read it. It does not record push URLs, so only a remote still in git's config has "
    "its push addresses listed here. It does not cover files in .git/remotes or .git/branches, or a "
    "push straight to a URL",
    "backups and sync copies of this store made before the scrub",
    "session transcripts and model provider logs that held the text",
    "exports made before the scrub",
    "the source documents themselves",
    "paraphrases or copies of the text in other records, and in older versions of other records, "
    "which scrub does not search",
)
NO_PUSH = ("scrub never pushes or force-pushes. It rewrote this repository only. Pushing the rewritten "
           "history to a remote is the user's act, and until it happens the remote holds every scrubbed "
           "path; fetching from it brings them back.")
# On every remote's advice. The listed URL can be a public upstream that the
# store was never pushed to, so it is never given as a place to push.
_BEFORE_PUSH = ("Push only to an address that already held this store. The URL on this receipt is one `url` from "
                "git's config: git may fetch from another and push to others. Check every address first with "
                "`git ls-remote`, and do not push to one that lists nothing or refs that are not this store's. ")
# It lists no cases: a push never shows what it left.
_AFTER_PUSH = ("Anything else there keeps the old history until it is replaced or deleted: other branches and "
               "tags, any other ref, and the host's forks, pull requests and caches. Run `git ls-remote` again "
               "to see the refs still there. Change any password or key that leaked, whatever you push.")
REMOVED_NEEDS = ("removed before this scrub and not updated: any copy of this store there still holds the "
                 "scrubbed paths. Ask its host to delete it, or replace its history yourself. "
                 + _BEFORE_PUSH + _AFTER_PUSH)


def push_needs(addresses) -> str:
    """The advice for a remote still in git's config, address by address: a
    remote's name pushes to all of its addresses at once, checked or not."""
    text = "not updated: any copy of this store there still holds the scrubbed paths. " + _BEFORE_PUSH
    text += "A push to this remote's name goes to %d address%s at once, so push by address, never by name. " % (
        len(addresses), "" if len(addresses) == 1 else "es")
    for address, usable in addresses:
        if usable:
            word = shlex.quote(address)
            text += ("For %s: check with `git ls-remote %s`. If it held this store, replace its branches and tags "
                     "with `git push --force --all %s` and `git push --force --tags %s`. " % (
                         address, word, word, word))
        else:
            text += ("%s: no command is given, because it holds a user name or credential, is also a remote's name, "
                     "or cannot be copied safely. Find it with `git remote -v` in the store, then check it and push "
                     "to it by address in the same way. " % ("One address is not shown" if address is None else
                                            "One address is shown here only as %s" % (address or "an empty address")))
    return text + _AFTER_PUSH


_SPECIAL_HEADS = ("ORIG_HEAD", "FETCH_HEAD", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "AUTO_MERGE",
                  "BISECT_HEAD")
_DROP_HEADERS = (b"gpgsig", b"gpgsig-sha256", b"mergetag")


@dataclass
class ScrubPlan:
    ids: list
    paths: list
    related: list


@dataclass
class ScrubResult:
    ids: list
    paths: list
    related: list
    rewritten: int
    old_head: str
    new_head: str
    receipt: Path
    remotes: list
    residue: list
    refs_deleted: list = field(default_factory=list)
    kept_elsewhere: list = field(default_factory=list)


def _id_pattern(rid: str) -> str:
    return "(^|[^a-z0-9-])%s([^a-z0-9-]|$)" % rid


def _names(text: str, rid: str) -> bool:
    return re.search(_id_pattern(rid), text) is not None


# ------------------------------------------------------------------- plan


def plan(store, ids) -> ScrubPlan:
    """Every path the named records occupied at any commit, and the records
    in the current tree a person should read before confirming."""
    from .store import RECORD_DIRS, StoreError, _git, unsafe_id, valid_id

    ids = list(dict.fromkeys(ids))
    if not ids:
        raise StoreError("name at least one record id")
    for rid in ids:
        if not valid_id(rid) or unsafe_id(rid):
            raise StoreError("not a usable record id")
    commits = _git(store.root, "rev-list", "--all").stdout.split()
    paths = set()
    for rid in ids:
        for d in RECORD_DIRS:
            path = "%s/%s.md" % (d, rid)
            if _git(store.root, "log", "--all", "--format=%H", "-1", "--", path).stdout.strip():
                paths.add(path)
    for i in range(0, len(commits), 200):
        chunk = commits[i:i + 200]
        for rid in ids:
            proc = _git(store.root, "grep", "-l", "-E", "-e", _id_pattern(rid), *chunk, "--",
                        "inbox", "proposals", check=False)
            if proc.returncode not in (0, 1):
                raise StoreError("git grep failed: %s" % proc.stderr.strip())
            for line in proc.stdout.splitlines():
                _, _, path = line.partition(":")
                parts = path.split("/")
                if parts[0] == "inbox" and len(parts) == 2:
                    paths.add(path)
                elif parts[0] == "proposals" and len(parts) >= 3:
                    paths.add("proposals/" + parts[1])
            paths |= _record_receipts(store, chunk, rid)
    if not paths:
        raise StoreError("none of %s occupies a path in any commit; nothing to scrub" % ", ".join(ids))
    _refuse_stranded_confirmations(store, ids, paths)
    return ScrubPlan(ids, sorted(paths), _related(store, ids, paths))


def _refuse_stranded_confirmations(store, ids, paths) -> None:
    """Scrub removes a restore receipt whole. When that receipt holds a
    confirmation still waiting for a person on a record not being
    scrubbed, removing it would lose that confirmation: refuse, and name
    the records to confirm (or scrub) first. Receipts are never rewritten."""
    from .store import StoreError

    pending = store.pending_restore_confirmations()
    others = set()
    for rel in paths:
        if not (rel.startswith("receipts/") and rel.endswith("-restore.json")):
            continue
        data = store._read_receipt(store.root / rel)
        held = data.get("inert_confirmations") if isinstance(data, dict) else None
        if isinstance(held, dict):
            others |= {k for k in held if isinstance(k, str) and k in pending and k not in ids}
    if others:
        raise StoreError("scrubbing removes the restore receipt that holds the pending confirmation of %s; "
                         "confirm them (tendmem restore-confirm ID --confirm-as-person) or scrub them too, "
                         "then run scrub again. Nothing was scrubbed" % ", ".join(sorted(others)))


def _record_receipts(store, commits, rid) -> set:
    """receipts/ paths that, at any of these commits, hold a receipt that
    carries rid's claim digest, file digests, locators or selectors, by the
    one index of such receipts (store.receipt_record_ids)."""
    from .erase import _tree_entries
    from .store import (UNPARSED, StoreError, _REGULAR_MODES, _git, _store_git_args, git_env,
                        parse_receipt, receipt_record_ids)

    proc = _git(store.root, "grep", "-l", "-F", "-e", rid, *commits, "--", "receipts", check=False)
    if proc.returncode not in (0, 1):
        raise StoreError("git grep failed: %s" % proc.stderr.strip())
    found = set()
    for line in proc.stdout.splitlines():
        commit, _, path = line.partition(":")
        if path in found or not path.startswith("receipts/"):
            continue
        entry = _tree_entries(store, commit, path).get(path)
        if not entry or entry[0] not in _REGULAR_MODES:
            continue
        # The blob's raw bytes: parse_receipt decodes them, so bytes that
        # are not UTF-8 count as "does not parse" instead of failing here.
        shown = subprocess.run(["git", "-C", str(store.root), *_store_git_args(store.root), "cat-file", "blob",
                                entry[2]], cwd=str(store.root), capture_output=True,
                               env=git_env())
        if shown.returncode != 0:
            continue
        data = parse_receipt(shown.stdout)
        if data is UNPARSED:
            continue
        if rid in receipt_record_ids(data):
            found.add(path)
    return found


def _guard(store, the_plan, tracked, receipt) -> None:
    """The destructive-path guard (sidecar.guard_paths) over every path
    scrub removes from the working tree and the special heads it deletes."""
    from .store import StoreError

    from .erase import derived_paths

    paths = [store.root / rel for rel in list(the_plan.paths) + list(tracked)]
    paths += [store.root / ".git" / name for name in _SPECIAL_HEADS]
    # The derived files scrub cleans after the rewrite, and the ledger it
    # appends to, are found and checked here, before anything is rewritten.
    paths += derived_paths(store.root) + [store.root / remotes.LEDGER, receipt]
    if os.path.lexists(receipt):
        raise StoreError("scrub stopped: %s already exists, and the scrub receipt is written there; "
                         "nothing was scrubbed" % receipt)
    try:
        sidecar.guard_paths(store.root, paths)
    except sidecar.SidecarError as exc:
        raise StoreError("scrub stopped: %s" % exc) from None


def _snapshot(store, the_plan) -> tuple:
    """What a scrub rests on: every ref and HEAD, and for each planned path
    the index entries, the working-tree bytes (read directly, so
    assume-unchanged and skip-worktree hide nothing) and untracked files."""
    from .store import _git, sha256_bytes

    refs = _git(store.root, "for-each-ref", "--format=%(refname) %(objectname)").stdout
    head = _git(store.root, "rev-parse", "HEAD").stdout.strip()
    symbolic = _git(store.root, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
    index = _git(store.root, "ls-files", "-s", "--", *the_plan.paths).stdout
    others = _git(store.root, "ls-files", "--others", "--", *the_plan.paths).stdout
    files = []
    for rel in the_plan.paths:
        base = store.root / rel
        if base.is_file():
            found = [base]
        elif base.is_dir():
            found = sorted(q for q in base.rglob("*") if q.is_file())
        else:
            found = []
        files += [(q.relative_to(store.root).as_posix(), sha256_bytes(q.read_bytes())) for q in found]
    return refs, head, symbolic, index, others, tuple(files)


def _related(store, ids, paths) -> list:
    """Records in the current tree that link to a target, share its subject
    or mention its id (DESIGN section 6, step 2). Listed, never added."""
    from .store import RECORD_DIRS

    subjects = set()
    current = {}
    for d, p in store.iter_record_files(RECORD_DIRS):
        try:
            text = store._read_record_text(p)
            record, _ = split_record_file(text)
        except (OSError, UnicodeDecodeError, RecordFileError):
            continue
        current[p] = (text, record)
        if p.stem in ids and isinstance(record, dict) and isinstance(record.get("subject"), str):
            subjects.add(record["subject"])
    out = []
    for p, (text, record) in current.items():
        rel = p.relative_to(store.root).as_posix()
        if rel in paths or p.stem in ids:
            continue
        if any(_names(text, rid) for rid in ids) or (isinstance(record, dict) and record.get("subject") in subjects):
            out.append(p.stem)
    return sorted(set(out))


# -------------------------------------------------------------- git objects


class _Objects:
    """Reads objects through one `git cat-file --batch` process and writes
    loose objects directly, in the repository's own object format."""

    def __init__(self, store):
        from .store import _git, _store_git_args, git_env

        self.root = store.root
        self.git_dir = store.root / ".git"
        fmt = _git(store.root, "rev-parse", "--show-object-format", check=False).stdout.strip() or "sha1"
        if fmt not in ("sha1", "sha256"):
            raise ValueError("unknown object format %s" % fmt)
        self.algo = fmt
        self.raw_len = 20 if fmt == "sha1" else 32
        self.proc = subprocess.Popen(
            ["git", "-C", str(store.root), *_store_git_args(store.root), "cat-file", "--batch"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=git_env(),
            cwd=str(store.root))

    def read(self, sha: str):
        self.proc.stdin.write(sha.encode("ascii") + b"\n")
        self.proc.stdin.flush()
        header = self.proc.stdout.readline().split()
        if len(header) != 3:
            raise ValueError("object %s is missing" % sha)
        size = int(header[2])
        data = self.proc.stdout.read(size)
        self.proc.stdout.read(1)
        return header[1].decode("ascii"), data

    def write(self, kind: str, data: bytes) -> str:
        full = b"%s %d\0" % (kind.encode("ascii"), len(data)) + data
        sha = hashlib.new(self.algo, full).hexdigest()
        path = self.git_dir / "objects" / sha[:2] / sha[2:]
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            with open(tmp, "wb") as fh:
                fh.write(zlib.compress(full))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        return sha

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        self.proc.wait()

    def tree_entries(self, sha: str) -> list:
        kind, data = self.read(sha)
        if kind != "tree":
            raise ValueError("%s is not a tree" % sha)
        out, i = [], 0
        while i < len(data):
            space = data.index(b" ", i)
            nul = data.index(b"\0", space)
            raw = data[nul + 1:nul + 1 + self.raw_len]
            out.append((data[i:space], data[space + 1:nul], raw.hex()))
            i = nul + 1 + self.raw_len
        return out

    def write_tree(self, entries) -> str:
        return self.write("tree", b"".join(m + b" " + n + b"\0" + bytes.fromhex(s) for m, n, s in entries))


class _Rewriter:
    def __init__(self, objects: _Objects, paths):
        self.o = objects
        self.paths = set(paths)
        self.trees = {}
        self.commits = {}
        self.removed = set()

    def _under(self, prefix: str) -> bool:
        return any(p.startswith(prefix + "/") for p in self.paths)

    def _collect(self, mode: bytes, sha: str) -> None:
        self.removed.add(sha)
        if mode == b"40000":
            for m, _, s in self.o.tree_entries(sha):
                self._collect(m, s)

    def tree(self, sha: str, prefix: str = "") -> str:
        key = (sha, prefix)
        if key in self.trees:
            return self.trees[key]
        entries, changed = [], False
        for mode, name, sub in self.o.tree_entries(sha):
            path = prefix + name.decode("utf-8", "surrogateescape")
            if path in self.paths:
                self._collect(mode, sub)
                changed = True
                continue
            if mode == b"40000" and self._under(path):
                new = self.tree(sub, path + "/")
                if new != sub:
                    changed = True
                    if not self.o.tree_entries(new):
                        continue  # an emptied directory is dropped, as git would
                    sub = new
            entries.append((mode, name, sub))
        new = self.o.write_tree(entries) if changed else sha
        self.trees[key] = new
        return new

    def commit(self, sha: str) -> str:
        if sha in self.commits:
            return self.commits[sha]
        kind, data = self.o.read(sha)
        head, sep, message = data.partition(b"\n\n")
        lines = head.split(b"\n")
        out, changed, skipping = [], False, False
        for line in lines:
            if skipping and line.startswith(b" "):
                continue
            skipping = False
            word = line.split(b" ", 1)[0]
            if word == b"tree":
                old = line.split(b" ", 1)[1].decode("ascii")
                new = self.tree(old)
                changed = changed or new != old
                out.append(b"tree " + new.encode("ascii"))
            elif word == b"parent":
                old = line.split(b" ", 1)[1].decode("ascii")
                new = self.commits.get(old, old)
                changed = changed or new != old
                out.append(b"parent " + new.encode("ascii"))
            elif word in _DROP_HEADERS:
                skipping = True
                out.append(line)  # dropped below only if the commit changes
            else:
                out.append(line)
        if not changed:
            self.commits[sha] = sha
            return sha
        kept, skipping = [], False
        for line in out:
            if skipping and line.startswith(b" "):
                continue
            skipping = False
            if line.split(b" ", 1)[0] in _DROP_HEADERS:
                skipping = True
                continue
            kept.append(line)
        new = self.o.write("commit", b"\n".join(kept) + sep + message)
        self.commits[sha] = new
        return new

    def tag(self, sha: str):
        """A rewritten annotated tag object, or None if it is unchanged."""
        kind, data = self.o.read(sha)
        m = re.match(rb"object ([0-9a-f]+)\ntype (\w+)\n", data)
        if not m or m.group(2) != b"commit":
            return None
        old = m.group(1).decode("ascii")
        new = self.commits.get(old, old)
        if new == old:
            return None
        body = data.replace(b"object " + m.group(1), b"object " + new.encode("ascii"), 1)
        for marker in (b"-----BEGIN PGP SIGNATURE-----", b"-----BEGIN SSH SIGNATURE-----"):
            if marker in body:
                body = body[:body.index(marker)]
        return self.o.write("tag", body)


# ------------------------------------------------------------------- scrub


def scrub(store, ids, confirm_as_person: bool, rewrite_history: bool) -> ScrubResult:
    from .erase import purge_derived
    from .person import require_person
    from .store import StoreError, _git, sha256_bytes

    if not rewrite_history:
        raise StoreError("scrub rewrites this store's git history: every commit from the first one that "
                         "touched the named paths gets a new id. Pass --rewrite-history to say so. It "
                         "never pushes; remotes keep the old history until you force-push.")
    with store._lock():
        store._require_receipted_config()
        if _git(store.root, "status", "--porcelain", "--untracked-files=no").stdout.strip():
            raise StoreError("the store has uncommitted changes; commit or discard them first")
        worktrees = store.root / ".git" / "worktrees"
        if worktrees.is_dir() and any(worktrees.iterdir()):
            raise StoreError("the store has linked worktrees, whose HEADs would keep the old history")
        the_plan = plan(store, ids)
        # Scrub removes only what it matched. An untracked file inside a path
        # it would remove (an unsaved draft in a proposals run, say) stops it.
        untracked = sorted(set(_git(store.root, "ls-files", "--others", "--", *the_plan.paths).stdout.splitlines()))
        if untracked:
            raise StoreError("these untracked files sit inside paths scrub would remove, and scrub removes "
                             "only what it matched: %s. Move or delete them, then run scrub again"
                             % ", ".join(untracked))
        tracked = sorted(set(_git(store.root, "ls-files", "--", *the_plan.paths).stdout.splitlines()))
        # The ledger is appended only after the person confirms: a declined
        # scrub leaves the store as it was.
        pending = remotes.differences(store, "scrub")
        ledger = remotes.ledger_state(store, pending)
        addresses = remotes.push_addresses(store)
        outcomes = [dict(e, outcome="removed_before_scrub", needs=REMOVED_NEEDS) if e["removed_at"]
                    else dict(e, outcome="not_updated", needs=push_needs(
                        # None when git's config changed since `differences` read it.
                        (addresses.get((e["name"], e["url"])) or [[(None, False)]]).pop(0)))
                    for e in ledger]
        detail = ["Scrub %s." % ", ".join(the_plan.ids),
                  "These paths will exist in no commit:"] + ["  " + p for p in the_plan.paths]
        if the_plan.related:
            detail += ["Read these records before you confirm; they link to a target, share its subject "
                       "or mention its id, and are NOT scrubbed unless you name them:",
                       "  " + ", ".join(the_plan.related)]
        detail += ["This rewrites the history of this store's git repository. Every commit from the first "
                   "one that touched these paths gets a new id. Remote-tracking refs are deleted.",
                   NO_PUSH, "Remotes:"]
        detail += ["  %s (%s): %s" % (e["name"], e["outcome"], e["needs"]) for e in outcomes] or ["  none"]
        detail += ["Not reached:"] + ["  - " + r for r in RESIDUE]
        destination = store._receipt_destination("scrub")
        _guard(store, the_plan, tracked, destination[1])
        snapshot = _snapshot(store, the_plan)
        require_person(confirm_as_person, "rewrite-history", "Scrubbing %d paths" % len(the_plan.paths),
                       "\n".join(detail), consequence="rewrites this store's git history")
        # Everything the plan rests on is read again after the person answers.
        if plan(store, ids) != the_plan or _snapshot(store, the_plan) != snapshot:
            raise StoreError("the store changed while the person was asked (refs, the plan, or a planned "
                             "path in the working tree); nothing was scrubbed. Run scrub again")
        _guard(store, the_plan, tracked, destination[1])
        remotes.append(store, pending)
        old_head = _git(store.root, "rev-parse", "HEAD").stdout.strip()
        result = _rewrite(store, the_plan.paths)
        try:
            for rel in tracked:
                target = store.root / rel
                if target.is_file() or target.is_symlink():
                    sidecar.guard_paths(store.root, [target])
                    os.remove(target)
                # Empty directories go only when they are, or sit inside, a matched path.
                parent = target.parent
                while parent.is_dir() and not any(parent.iterdir()) and any(
                        parent == store.root / m or (store.root / m) in parent.parents for m in the_plan.paths):
                    sidecar.guard_paths(store.root, [parent])
                    parent.rmdir()
                    parent = parent.parent
            _git(store.root, "reset", "-q")
            for name in _SPECIAL_HEADS:
                special = store.root / ".git" / name
                if special.is_file():
                    sidecar.guard_paths(store.root, [special])
                    os.remove(special)
            _git(store.root, "reflog", "expire", "--expire=now", "--expire-unreachable=now", "--all")
            _git(store.root, "gc", "--prune=now", "--quiet")
            problems, kept = _verify(store, the_plan.paths, result["removed"])
            if problems:
                raise StoreError("the rewrite left scrubbed content reachable: %s" % "; ".join(problems))
        except (StoreError, OSError) as exc:
            raise StoreError("history is already rewritten (the old HEAD was %s), but the cleanup after it "
                             "failed and no receipt was written: %s. Nothing was pushed. Check the store "
                             "with `git count-objects -v` and `tendmem doctor` before you push anything"
                             % (old_head, exc)) from None
        purge_derived(store, set(the_plan.ids))
        new_head = _git(store.root, "rev-parse", "HEAD").stdout.strip()
        payload = {
            "kind": "scrub", "ids": the_plan.ids, "paths": the_plan.paths, "related_listed": the_plan.related,
            "by": str(store.config.get("principal") or "owner"),
            "commits_rewritten": result["rewritten"], "old_head": old_head, "new_head": new_head,
            "refs_rewritten": result["refs_rewritten"], "refs_deleted": result["refs_deleted"],
            "remotes": [{k: e[k] for k in ("name", "url", "added_at", "removed_at", "outcome", "needs")}
                        for e in outcomes],
            "pushed": False, "push_note": NO_PUSH,
            "kept_at_other_paths": kept, "residue": list(RESIDUE),
        }
        receipt = store._write_receipt(payload, destination)
        paths = [receipt]
        if (store.root / remotes.LEDGER).is_file():
            paths.append(store.root / remotes.LEDGER)
        store._commit(paths, "tendmem scrub: %d paths\n\nids: %s\nreceipt: %s\nreceipt-sha256: %s" % (
            len(the_plan.paths), " ".join(the_plan.ids), receipt.name, sha256_bytes(receipt.read_bytes())))
        return ScrubResult(the_plan.ids, the_plan.paths, the_plan.related, result["rewritten"], old_head,
                           new_head, receipt, payload["remotes"], list(RESIDUE), result["refs_deleted"], kept)


def _rewrite(store, paths) -> dict:
    from .store import _git

    objects = _Objects(store)
    try:
        rw = _Rewriter(objects, paths)
        for sha in _git(store.root, "rev-list", "--topo-order", "--reverse", "--all").stdout.split():
            rw.commit(sha)
        refs = []
        for line in _git(store.root, "for-each-ref", "--format=%(objectname) %(objecttype) %(refname)").stdout.splitlines():
            sha, kind, ref = line.split(" ", 2)
            refs.append((sha, kind, ref))
        rewritten, deleted = [], []
        for sha, kind, ref in refs:
            if kind == "commit":
                new = rw.commits.get(sha, sha)
            elif kind == "tag":
                new = rw.tag(sha) or sha
            else:
                new = sha
            if new == sha:
                continue
            if ref.startswith("refs/remotes/"):
                # It says what a remote holds, and the remote still holds the
                # old history: keeping it would keep the old objects too.
                # --no-deref: deleting a symbolic ref such as
                # refs/remotes/origin/HEAD must not delete its target too,
                # or the target's own pass fails partway through the rewrite.
                _git(store.root, "update-ref", "--no-deref", "-d", ref, sha)
                deleted.append(ref)
            else:
                _git(store.root, "update-ref", "-m", "tendmem scrub", ref, new, sha)
                rewritten.append(ref)
        if _git(store.root, "symbolic-ref", "-q", "HEAD", check=False).returncode != 0:
            head = _git(store.root, "rev-parse", "HEAD").stdout.strip()
            if rw.commits.get(head, head) != head:
                _git(store.root, "update-ref", "--no-deref", "HEAD", rw.commits[head], head)
        changed = sum(1 for k, v in rw.commits.items() if k != v)
        return {"rewritten": changed, "refs_rewritten": sorted(rewritten), "refs_deleted": sorted(deleted),
                "removed": sorted(rw.removed)}
    finally:
        objects.close()


def _verify(store, paths, removed) -> tuple:
    """(problems, ids kept because a path not scrubbed holds the same content)."""
    from .store import _git

    problems = []
    for path in paths:
        if _git(store.root, "log", "--all", "--format=%H", "-1", "--", path).stdout.strip():
            problems.append("%s is still in a commit" % path)
    reachable = set(_git(store.root, "rev-list", "--all", "--objects").stdout.split())
    kept = []
    for sha in removed:
        present = _git(store.root, "cat-file", "-e", sha, check=False).returncode == 0
        if not present:
            continue
        if sha in reachable:
            kept.append(sha)  # identical content at a path that was not named
        else:
            problems.append("object %s is still in the object store" % sha[:12])
    return problems, sorted(kept)
