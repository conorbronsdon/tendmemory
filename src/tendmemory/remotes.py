"""`remotes.jsonl`: the remotes tendmem has seen in this store's git config,
append-only (DESIGN section 6, break-glass).

Each line is one event, `added` or `removed`, with the remote's name, its
URL with any user name, password, query or fragment taken out, the time,
and how it was seen (`tendmem remote`, `doctor`, or `scrub`). The ledger is
committed, so a scrub receipt can name remotes that were removed before it.
Lines are only ever appended.

It is not every place the store was pushed. It reads one `url` per remote,
when one of those commands runs. It does not record push URLs, files in
.git/remotes or .git/branches, a push straight to a URL, or a remote that
came and went in between.
"""
from __future__ import annotations

import json
import os
import re

from .credentials import find_credentials
from .recordfile import read_text

LEDGER = "remotes.jsonl"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Recorded for any name that is not a plain one. Not a digest: the ledger is
# committed, and a digest would let a reader test guesses at a password.
HIDDEN = "(name not shown)"
# Up to the last "@" before the path: a password may itself contain "@".
_USERINFO = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*://)[^/?#]*@")


def sanitize_url(url: str) -> str:
    """The URL as the ledger records it: no userinfo, query or fragment on a
    URL with a scheme, and a digest in place of anything credential-shaped."""
    import hashlib

    text = str(url).strip()
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", text):
        text = _USERINFO.sub(r"\1", text)
        text = re.split(r"[?#]", text, maxsplit=1)[0]
    if find_credentials(text) or any(ord(c) < 32 for c in text):
        return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    return text


def sanitize_name(name: str) -> str:
    """The name as the ledger records it. `tendmem remote add` takes only
    plain names, but one set by hand in git's config can be a URL with a
    password in it, so any name it would refuse is recorded as HIDDEN. Two
    of those can share a URL too, so the ledger counts them."""
    return name if NAME_RE.fullmatch(name) and not find_credentials(name) else HIDDEN


def configured(store) -> list:
    """(sanitized name, sanitized url) for each remote in git's config that
    has a `url`; the last one, when it has several. Two hidden names with one
    URL are two equal pairs."""
    return sorted((sanitize_name(name), sanitize_url(url)) for name, url in _urls(store).items())


def _urls(store) -> dict:
    """{name: its last `url`}, unsanitized, for each remote that has one."""
    from .store import StoreError, _git

    # -z: a name may hold a space, so only the newline ends the key.
    listed = _output(_git, store, (0, 1), "config", "-z", "--get-regexp", r"^remote\..*\.url$")  # 1: no remote
    if listed is None:  # never read as "none"
        raise StoreError("git cannot read the store's remotes, so the ledger was not compared")
    out = {}
    for entry in listed.split("\0"):
        key, _, url = entry.partition("\n")
        if key.startswith("remote.") and key.endswith(".url"):
            out[key[len("remote."):-len(".url")]] = url
    return out


def _output(git, store, good, *args):
    """What git printed, or None when it failed or it is not UTF-8 (which
    raises on some systems and leaves no output on Windows)."""
    try:
        proc = git(store.root, *args, check=False)
    except UnicodeDecodeError:
        return None
    return proc.stdout if proc.returncode in good else None


def events(store) -> list:
    try:
        text = read_text(store.root / LEDGER)
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("event") in ("added", "removed") \
                and isinstance(entry.get("name"), str) and isinstance(entry.get("url"), str):
            # An earlier version recorded every name as given, unsafe or not.
            out.append(dict(entry, name=sanitize_name(entry["name"])))
    return out


def ledger_state(store, pending=()) -> list:
    """One entry per remote in the ledger: name, url, added_at,
    removed_at (None while it is configured), in the order first seen.
    pending adds events not yet written, so a caller can show the state
    before it decides to append them."""
    out = []
    for e in events(store) + list(pending):
        open_ = [x for x in out if x["name"] == e["name"] and x["url"] == e["url"] and x["removed_at"] is None]
        if e["event"] == "added" and (not open_ or e["name"] == HIDDEN):
            out.append({"name": e["name"], "url": e["url"], "added_at": e.get("at"), "removed_at": None})
        elif e["event"] == "removed" and open_:
            open_[-1]["removed_at"] = e.get("at")
    return out


def differences(store, via: str) -> list:
    """The events that would bring the ledger in line with git's remotes."""
    from .store import _ts

    at = _ts(store.clock())
    now = configured(store)
    state = ledger_state(store)
    out = []
    for entry in state:
        if entry["removed_at"] is not None:
            continue
        if (entry["name"], entry["url"]) in now:
            now.remove((entry["name"], entry["url"]))  # one for one
        else:
            out.append({"event": "removed", "name": entry["name"], "url": entry["url"], "at": at, "via": via})
    for name, url in now:
        out.append({"event": "added", "name": name, "url": url, "at": at, "via": via})
    return out


def append(store, new) -> bool:
    if not new:
        return False
    from .sidecar import SidecarError, guard_paths
    from .store import StoreError

    path = store.root / LEDGER
    try:
        guard_paths(store.root, [path])
    except SidecarError as exc:
        raise StoreError(str(exc)) from None
    try:
        cut = path.read_bytes()[-1:] not in (b"", b"\n")
    except FileNotFoundError:
        cut = False
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        if cut:  # an earlier write stopped partway: never add to its line
            fh.write("\n")
        for e in new:
            fh.write(json.dumps(e, sort_keys=True, separators=(",", ":")) + "\n")
    return True


def sync(store, via: str) -> list:
    """Append what git's remotes add to the ledger; the caller holds the lock
    and commits remotes.jsonl."""
    new = differences(store, via)
    append(store, new)
    return new


def _commit_ledger(store, message: str, expect=None) -> None:
    path = store.root / LEDGER
    store._commit([path], message, expect=None if expect is None else {path: expect})


def _as_stored(store, data: bytes) -> set:
    """What Git may hold for a ledger of these bytes, as (mode, blob id):
    them exactly, or with CRLF stored as LF. Anything else, such as a clean
    filter that drops an event, is another ledger."""
    from .store import _blob_id, _git

    head = _git(store.root, "rev-parse", "HEAD").stdout.strip()
    return {(mode, _blob_id(blob, head)) for mode in ("100644", "100755")
            for blob in (data, data.replace(b"\r\n", b"\n"))}


def _committed(store):
    """The ledger's (mode, blob id) in HEAD, or None."""
    from .store import _git

    found = _git(store.root, "ls-tree", "HEAD", "--", LEDGER).stdout.split()
    return (found[0], found[2]) if found else None


def add(store, name: str, url: str) -> None:
    from .store import StoreError, _git

    if not NAME_RE.match(name or ""):
        raise StoreError("a remote name is letters, digits, dot, dash and underscore")
    if find_credentials(name):
        raise StoreError("the remote name looks like a credential, and the name is committed to the store. "
                         "Use a plain name. Nothing was added.")
    if find_credentials(url) or _USERINFO.match(str(url)):
        raise StoreError("the URL carries a user name or credential, which git would keep in the store's "
                         "config; use a credential helper instead. Nothing was added.")
    with store._lock():
        store._require_receipted_config()
        configured(store)  # refuses before git adds one it could not record
        _git(store.root, "remote", "add", "--", name, url)
        sync(store, "tendmem")
        _commit_ledger(store, "tendmem remote: add %s" % name)


def remove(store, name: str) -> str:
    """Remove it, and return what the ledger says about it. One that never
    had a `url` is not in the ledger."""
    from .store import StoreError, _git

    # Any name git holds can be removed, not only one `add` would take.
    if not name:
        raise StoreError("not a remote name")
    with store._lock():
        store._require_receipted_config()
        # Refuses, with nothing changed, when git's config cannot be read. None
        # is then a remote with no `url`, never one that could not be read.
        url = _urls(store).get(name)
        # git's error repeats the name, and the commit message keeps it.
        safe = sanitize_name(name)
        if name not in (_output(_git, store, (0,), "remote") or "").split("\n"):
            raise StoreError("git has no remote named %s" % safe if safe == name else "git has no such remote")
        # Committed before git forgets the remote, and only about this one:
        # what the ledger lacks about others is doctor's to record.
        _record(store, safe, url)
        if _git(store.root, "remote", "remove", "--", name, check=False).returncode:
            _record(store, safe)  # still configured, so say so again
            raise StoreError("git could not remove the remote %s" % safe)
        if safe == HIDDEN and url is None:  # an entry under that name can be another remote's
            return "it had no fetch URL, so remotes.jsonl may not hold it"
        if url is None and not any(e["name"] == safe for e in ledger_state(store)):
            return "it had no fetch URL, so remotes.jsonl does not hold it"
        return "remotes.jsonl keeps it as a former remote"


def _record(store, name: str, removing: str | None = None) -> None:
    """Commit what the ledger lacks about one remote (its recorded name),
    then that its URL `removing` is removed. An empty URL is one git holds;
    None is no URL. Returns only once HEAD holds the ledger as it is on
    disk, events an interrupted run left there included. On any failure the
    file and its index entry are put back."""
    from .store import StoreError, _git, _ts

    path = store.root / LEDGER
    if _committed(store) and not path.exists():
        raise StoreError("remotes.jsonl is missing. `git checkout HEAD -- remotes.jsonl` in the store brings it "
                         "back. The remote is still in git")
    new = [e for e in differences(store, "tendmem") if e["name"] == name]
    if removing is not None:
        new.append({"event": "removed", "name": name, "url": sanitize_url(removing),
                    "at": _ts(store.clock()), "via": "tendmem"})
    before = path.stat().st_size if path.exists() else None
    staged = _git(store.root, "ls-files", "-s", "--", LEDGER).stdout.split()
    if len(staged) > 4:
        raise StoreError("remotes.jsonl has an unresolved merge. The remote is still in git")
    try:
        append(store, new)
        if not path.exists():
            return  # nothing to record, now or before
        data = path.read_bytes()  # read before the check below, so the commit is bound to what it checks
        if new and events(store)[-len(new):] != new:
            raise StoreError("remotes.jsonl does not read back with this change")
        wanted = _as_stored(store, data)
        if _committed(store) not in wanted:
            _commit_ledger(store, "tendmem remote: %s %s" % ("record" if removing is None else "remove", name), wanted)
            if _committed(store) not in wanted:  # `git commit` reads the file again
                raise StoreError("the committed remotes.jsonl does not hold this change")
    except BaseException as exc:
        _put_back(store, before, staged)
        if isinstance(exc, StoreError):
            raise StoreError("The remote is still in git, because its ledger entry could not be committed: %s"
                             % exc) from None
        raise


def _put_back(store, size, staged) -> None:
    """Undo an append: the ledger's size (None: no file) and its index entry
    (`ls-files -s` fields). Not when HEAD already holds the ledger."""
    import contextlib

    from .store import StoreError, _git

    path = store.root / LEDGER
    with contextlib.suppress(OSError, StoreError):
        if path.exists() and _committed(store) in _as_stored(store, path.read_bytes()):
            return
    with contextlib.suppress(OSError):
        if size is None:
            path.unlink(missing_ok=True)
        elif path.stat().st_size > size:
            os.truncate(path, size)
    # A new entry, even when the blob is the same: Git can have kept the longer
    # file's size, and would call this one changed by its size alone.
    with contextlib.suppress(OSError, StoreError):
        _git(store.root, "update-index", "--force-remove", "--", LEDGER, check=False)
        if staged:
            _git(store.root, "update-index", "--add", "--cacheinfo", "%s,%s,%s" % (staged[0], staged[1], LEDGER),
                 check=False)


def private_problem(store) -> str | None:
    """A warning when a `private` store has a remote that `git remote`
    lists, or None. The scope says no remote (DESIGN section 8), but plain
    git can push any repository, so the kernel can only report one. A list
    git cannot give is reported too, never read as no remotes."""
    from .store import _git

    # With no .git, git would answer for a repository above the store.
    if store.config["scope"]["level"] != "private" or not os.path.lexists(store.root / ".git"):
        return None
    listed = _output(_git, store, (0,), "remote")
    if listed is None:
        return "this store's scope is private, but git cannot list its remotes, so none can be ruled out"
    # One name a line: git refuses a line break in a name, but splitlines()
    # also breaks at U+2028.
    found = {n for n in listed.split("\n") if n}
    if not found:
        return None
    # A name set by hand can hold a URL or a credential, so only a plain
    # name is shown.
    names = sorted(n for n in found if sanitize_name(n) == n)
    if len(names) < len(found):
        names.append("a name not shown here")
    return ("this store's scope is private, but it has a git remote (%s). A git push sends every record and "
            "its history there, and tendmem cannot stop one. `git remote` lists it and `git remote remove NAME` "
            "removes it. Keep it only if you alone can read it" % ", ".join(names))


def doctor(store, report) -> None:
    """Report a remote on a private store, then compare the ledger with
    git's remotes and add what it lacks (DESIGN section 6). When the store
    cannot be written now, report instead."""
    from .store import StoreError

    problem = private_problem(store)
    if problem:
        report.warnings.append(problem)
    try:
        pending = differences(store, "doctor")
    except StoreError as exc:
        report.warnings.append("remotes ledger: %s" % exc)
        return
    if not pending:
        return
    if store.config_warning:
        report.warnings.append("remotes.jsonl lacks %d remote changes git shows; writes are refused "
                               "until the configuration is accepted" % len(pending))
        return
    try:
        with store._lock():
            new = sync(store, "doctor")
            if new:
                _commit_ledger(store, "tendmem remote: ledger")
    except StoreError as exc:
        report.warnings.append("remotes.jsonl lacks %d remote changes git shows (%s)" % (len(pending), exc))
        return
    for e in new:
        report.info.append("remotes.jsonl: recorded %s %s" % (e["event"], e["name"]))
