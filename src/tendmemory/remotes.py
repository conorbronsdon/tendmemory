"""`remotes.jsonl`: every remote this store has had, append-only (DESIGN
section 6, break-glass).

Each line is one event, `added` or `removed`, with the remote's name, its
URL with any user name, password, query or fragment taken out, the time,
and how it was seen (`tendmem remote`, `doctor`, or `scrub`). The ledger is
committed, so a scrub receipt can name remotes that were removed before it.
Lines are only ever appended.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .credentials import find_credentials
from .recordfile import read_text

LEDGER = "remotes.jsonl"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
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
    password in it: a digest stands in for any name it would refuse."""
    import hashlib

    if NAME_RE.fullmatch(name) and not find_credentials(name):
        return name
    return "sha256:" + hashlib.sha256(name.encode("utf-8", "surrogateescape")).hexdigest()


def configured(store) -> dict:
    """{sanitized name: sanitized url} for the remotes the store's git config names."""
    from .store import StoreError, _git

    out = {}
    # -z: a name may hold a space, so only the newline ends the key.
    proc = _git(store.root, "config", "-z", "--get-regexp", r"^remote\..*\.url$", check=False)
    if proc.returncode not in (0, 1):  # 1: no remote. Else unknown, never "none"
        raise StoreError("git cannot read the store's remotes, so the ledger was not compared")
    for entry in proc.stdout.split("\0"):
        key, _, url = entry.partition("\n")
        if key.startswith("remote.") and key.endswith(".url"):
            out[sanitize_name(key[len("remote."):-len(".url")])] = sanitize_url(url)
    return out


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
            # An earlier version may have recorded an unsafe name as given.
            name = entry["name"]
            out.append(entry if _DIGEST.fullmatch(name) else dict(entry, name=sanitize_name(name)))
    return out


def ledger_state(store, pending=()) -> list:
    """One entry per remote the store has had: name, url, added_at,
    removed_at (None while it is configured), in the order first seen.
    pending adds events not yet written, so a caller can show the state
    before it decides to append them."""
    out = []
    for e in events(store) + list(pending):
        open_ = [x for x in out if x["name"] == e["name"] and x["url"] == e["url"] and x["removed_at"] is None]
        if e["event"] == "added" and not open_:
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
        if entry["removed_at"] is None and now.get(entry["name"]) != entry["url"]:
            out.append({"event": "removed", "name": entry["name"], "url": entry["url"], "at": at, "via": via})
    for name, url in sorted(now.items()):
        if not any(e["name"] == name and e["url"] == url and e["removed_at"] is None for e in state):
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
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        for e in new:
            fh.write(json.dumps(e, sort_keys=True, separators=(",", ":")) + "\n")
    return True


def sync(store, via: str) -> list:
    """Append what git's remotes add to the ledger; the caller holds the lock
    and commits remotes.jsonl."""
    new = differences(store, via)
    append(store, new)
    return new


def _commit_ledger(store, message: str) -> None:
    store._commit([store.root / LEDGER], message)


def add(store, name: str, url: str) -> None:
    from .store import StoreError, _git

    if not NAME_RE.match(name or ""):
        raise StoreError("a remote name is letters, digits, dot, dash and underscore")
    if find_credentials(url) or _USERINFO.match(str(url)):
        raise StoreError("the URL carries a user name or credential, which git would keep in the store's "
                         "config; use a credential helper instead. Nothing was added.")
    with store._lock():
        store._require_receipted_config()
        _git(store.root, "remote", "add", "--", name, url)
        sync(store, "tendmem")
        _commit_ledger(store, "tendmem remote: add %s" % name)


def remove(store, name: str) -> None:
    from .store import StoreError, _git

    if not NAME_RE.match(name or ""):
        raise StoreError("not a remote name")
    with store._lock():
        store._require_receipted_config()
        _git(store.root, "remote", "remove", name)
        sync(store, "tendmem")
        _commit_ledger(store, "tendmem remote: remove %s" % name)


def _legacy_names(store):
    """Remotes defined by files in .git/remotes and .git/branches, which
    `git push NAME` still uses and `git remote` does not list. None when
    they cannot be read."""
    from .store import _git

    proc = _git(store.root, "rev-parse", "--git-common-dir", check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None

    def fail(exc):
        raise exc

    names = []
    try:
        for kind in ("remotes", "branches"):
            top = store.root / proc.stdout.strip() / kind
            if not os.path.lexists(top):
                continue
            if top.is_symlink():
                return None
            # A linked folder is reported by name, never followed.
            for here, folders, files in os.walk(top, onerror=fail):
                files += [f for f in folders if (Path(here) / f).is_symlink()]
                names += [(Path(here) / f).relative_to(top).as_posix() for f in files]
    except OSError:
        return None
    return names


def private_problem(store) -> str | None:
    """Why a `private` store may not stay on this machine, or None. The
    scope says no remote (DESIGN section 8), but plain git can push any
    repository, so the kernel can only report one. A list git cannot give
    is reported too, never read as no remotes."""
    from .store import _git

    if store.config["scope"]["level"] != "private":
        return None
    # Not configured(): this also lists a remote with only a push URL. One
    # name a line: git refuses a line break in a remote's name.
    proc = _git(store.root, "remote", check=False)
    legacy = _legacy_names(store)
    if proc.returncode != 0 or legacy is None:
        return "this store's scope is private, but git cannot list its remotes, so none can be ruled out"
    found = [n for n in proc.stdout.split("\n") if n] + legacy  # splitlines() also breaks at U+2028
    if not found:
        return None
    # A name set by hand can hold a URL or a credential, so only a plain
    # name is shown.
    names = sorted({n for n in found if sanitize_name(n) == n})
    if len(names) < len(set(found)):
        names.append("a name not shown here")
    return ("this store's scope is private, but it has a git remote (%s). A git push sends every record and "
            "its history there, and tendmem cannot stop one. Remove it with `tendmem remote remove NAME`, or "
            "delete its file in .git/remotes or .git/branches if git does not list it. You can "
            "keep it only if you alone can read it" % ", ".join(names))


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
