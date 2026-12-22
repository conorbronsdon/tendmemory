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
import re

from .credentials import find_credentials
from .recordfile import read_text

LEDGER = "remotes.jsonl"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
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


def configured(store) -> dict:
    """{name: sanitized url} for the remotes the store's git config names."""
    from .store import _git

    out = {}
    proc = _git(store.root, "config", "--get-regexp", r"^remote\..*\.url$", check=False)
    for line in proc.stdout.splitlines():
        key, _, url = line.partition(" ")
        if key.startswith("remote.") and key.endswith(".url"):
            out[key[len("remote."):-len(".url")]] = sanitize_url(url)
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
            out.append(entry)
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
        if name not in _git(store.root, "remote").stdout.split("\n"):
            raise StoreError("git has no remote named %s" % name)
        # Committed before git forgets the remote, and only about this one:
        # what the ledger lacks about others is doctor's to record.
        url = _git(store.root, "config", "--get", "remote.%s.url" % name, check=False)
        _record(store, name, url.stdout if url.returncode == 0 else None)
        try:
            _git(store.root, "remote", "remove", name)
        except StoreError:
            _record(store, name)  # still configured, so say so again
            raise


def _record(store, name: str, removing: str | None = None) -> None:
    """Commit what the ledger lacks about one remote, then that its URL
    `removing` is removed. An empty URL is one git holds; None is no URL."""
    from .store import StoreError, _ts

    new = [e for e in differences(store, "tendmem") if e["name"] == name]
    if removing is not None:
        new.append({"event": "removed", "name": name, "url": sanitize_url(removing),
                    "at": _ts(store.clock()), "via": "tendmem"})
    if append(store, new):
        if events(store)[-len(new):] != new:
            raise StoreError("remotes.jsonl does not read back with this change; the remote is still in git")
        _commit_ledger(store, "tendmem remote: %s %s" % ("record" if removing is None else "remove", name))


def doctor(store, report) -> None:
    """Compare the ledger with git's remotes and add what it lacks (DESIGN
    section 6). When the store cannot be written now, report instead."""
    from .store import StoreError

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
