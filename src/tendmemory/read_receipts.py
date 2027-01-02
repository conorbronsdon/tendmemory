"""Local, untracked session history (MODULES section 17).

The history answers which sessions were served a record, and what each one
saved after that. It confers no authority. A receipt is optional: a missing
identity, a private session or an unavailable local log must never turn a
read or a save into a failure.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat

from . import session
from .credentials import find_credentials
from .recordfile import _write_fd
from .store import StoreError, _git, unsafe_id, valid_id


def _usable(sid):
    return session.valid_session_id(sid) and not unsafe_id(sid) and not find_credentials(sid)


def _directory(store):
    return store.root / ".local" / "reads"


def _local_only(store, path):
    # check-ignore excludes tracked files by default. Require a positive
    # result so a checkout without the ignore rule gets no session logs.
    # check-ignore rejects git's literal mode. The path has a fixed
    # prefix and only the validated session id varies (no glob syntax).
    return _git(store.root, "check-ignore", "-q", "--", path.relative_to(store.root).as_posix(),
                check=False, extra_env={"GIT_LITERAL_PATHSPECS": "0"}).returncode == 0


def _append(store, path, data):
    for directory in (path.parent.parent, path.parent):
        directory.mkdir(mode=0o700, exist_ok=True)
        if store._crosses_a_link(directory / "file"):
            return
    if not _local_only(store, path):
        return
    if os.path.lexists(path) and not store._is_plain_file(path):
        return
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            # One append per load, including when several shells share a session.
            _write_fd(fd, data)
    finally:
        os.close(fd)


def record_load(store, served, *, session_id=None):
    """Append (record id, rendered memory or None) pairs after a successful
    load. None means sensitive: never hash the frame, even transiently."""
    if not store.config["modules"].get("read-receipts"):
        return
    sid = session.identity()[1] if session_id is None else session_id
    if not _usable(sid) or session.capture_off_reason(store, ("session", sid)):
        return
    try:
        rows = []
        for rid, text in served:
            row = {"id": rid}
            if text is not None:
                row["digest"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
            rows.append(json.dumps(row, separators=(",", ":")) + "\n")
        if rows:
            _append(store, _directory(store) / (sid + ".jsonl"), "".join(rows).encode("ascii"))
    except (OSError, StoreError, ValueError):
        pass  # Optional local history. Do not print a path or session id.


def record_save(store, rid):
    """Append the id of a memory this session just saved, as a record or an
    inbox draft. Its place among the loads is the only order kept: no time,
    and no content, so a sensitive id needs no separate rule."""
    if not store.logs_saves or not store.config["modules"].get("read-receipts"):
        return
    sid = session.identity()[1]
    if not _usable(sid):
        return
    try:
        row = json.dumps({"id": rid, "saved": True}, separators=(",", ":")) + "\n"
        _append(store, _directory(store) / (sid + ".jsonl"), row.encode("ascii"))
    except (OSError, StoreError, ValueError):
        pass  # The memory is already committed. Never report that as a failure.


def rows(path, *, limit=None):
    """One validated load per complete line, None for a damaged row."""
    for row in _events(path, limit=limit):
        if row is None or "saved" not in row:
            yield row


def _events(path, *, limit=None):
    """Loads and saves in the order this session made them."""
    with path.open("rb") as stream:
        # A complete receipt is under 256 bytes. Bound memory even for
        # a damaged file, skipping all of a long or interrupted row.
        partial = False
        # The cost report snapshots a per-file byte limit. Appends from
        # another session must not extend that scan.
        while limit is None or limit > 0:
            line = stream.readline(256 if limit is None else min(256, limit))
            if not line:
                break
            if limit is not None:
                limit -= len(line)
            skip = partial
            partial = not line.endswith(b"\n")
            if skip or partial:
                if not skip:
                    yield None
                continue
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            if not isinstance(row, dict) or not valid_id(row.get("id")):
                yield None
            elif set(row) == {"id"} or (set(row) == {"id", "saved"} and row["saved"] is True):
                yield row
            elif (set(row) == {"id", "digest"} and isinstance(row["digest"], str)
                  and re.fullmatch("[0-9a-f]{64}", row["digest"])):
                yield row
            else:
                yield None


def local_logs(store):
    """Only ignored untracked session files. Never follow links or junctions."""
    if not store.config["modules"].get("read-receipts"):
        return
    directory = _directory(store)
    if store._crosses_a_link(directory / "file"):
        return
    files = _git(store.root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard",
                 "--", ".local/reads").stdout.split("\0")
    for name in files:
        path = store.root / name
        if path.parent != directory or path.suffix != ".jsonl":
            continue
        try:
            if _usable(path.stem) and store._is_plain_file(path) and path.stat().st_nlink == 1:
                yield path
        except OSError:
            continue


def sessions_for(store, rid):
    """Local history only. An edited receipt is no proof of a read."""
    sessions = []
    try:
        for path in local_logs(store):
            try:
                if any(row and row["id"] == rid for row in rows(path)):
                    sessions.append(path.stem)
            except (OSError, ValueError):
                continue
    except (OSError, StoreError, ValueError):
        return []
    return sorted(sessions)


def saved_after(store, rid):
    """{record id: sessions that saved it after they loaded or saved `rid`}.
    Order within one file is the order of the calls. It cannot show that the
    later memory used the earlier one."""
    found = {}
    try:
        for path in local_logs(store):
            try:
                seen = False
                for row in _events(path):
                    if row and row["id"] == rid:
                        seen = True
                    elif row and seen and "saved" in row:
                        found.setdefault(row["id"], set()).add(path.stem)
            except (OSError, ValueError):
                continue
    except (OSError, StoreError, ValueError):
        return {}
    return {other: sorted(found[other]) for other in sorted(found)}
