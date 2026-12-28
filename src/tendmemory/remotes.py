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


def _read(store) -> str | None:
    """The ledger's text as it is on disk, or None when there is no file. One
    that cannot be read is never taken for an empty one."""
    from .store import StoreError

    try:
        return read_text(store.root / LEDGER)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise StoreError("remotes.jsonl cannot be read (%s)" % type(exc).__name__) from None


def _event(row: str) -> dict | None:
    """The event on one line of the ledger, or None when it holds none."""
    try:
        entry = json.loads(row)
    except ValueError:
        return None
    if isinstance(entry, dict) and entry.get("event") in ("added", "removed") \
            and isinstance(entry.get("name"), str) and isinstance(entry.get("url"), str):
        # An earlier version recorded every name as given, unsafe or not.
        return dict(entry, name=sanitize_name(entry["name"]))
    return None


def events(store, text=None) -> list:
    """The events in the ledger, or in text when the caller has read it."""
    text = _read(store) if text is None else text
    return [e for e in map(_event, (text or "").split("\n")) if e]


def ledger_state(store, pending=(), text=None) -> list:
    """One entry per remote in the ledger: name, url, added_at,
    removed_at (None while it is configured), in the order first seen.
    pending adds events not yet written, so a caller can show the state
    before it decides to append them."""
    out = []
    for e in events(store, text) + list(pending):
        open_ = [x for x in out if x["name"] == e["name"] and x["url"] == e["url"] and x["removed_at"] is None]
        if e["event"] == "added" and (not open_ or e["name"] == HIDDEN):
            out.append({"name": e["name"], "url": e["url"], "added_at": e.get("at"), "removed_at": None})
        elif e["event"] == "removed" and open_:
            open_[-1]["removed_at"] = e.get("at")
    return out


def differences(store, via: str, text=None) -> list:
    """The events that would bring the ledger in line with git's remotes."""
    from .store import _ts

    at = _ts(store.clock())
    now = configured(store)
    state = ledger_state(store, text=text)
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


def _line(event: dict) -> str:
    return json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n"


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
            fh.write(_line(e))
    return True


def _commit_staged(store, base: str, message: str, wanted) -> None:
    """Commit the ledger alone, on top of base. `git commit -- PATH` reads the
    file through its filter a second time, so what it commits can differ from
    what was checked. Here the file is staged once, that entry is checked, and
    the commit is base's tree with only that entry changed. HEAD moves only if
    it is still at base. Other staged files stay staged."""
    from .erase import _git_bytes
    from .store import StoreError, _git, _refuse_config_hooks, commit_identity

    root, path = store.root, LEDGER.encode("ascii")
    _refuse_config_hooks(root)
    identity = commit_identity(root)
    signing = _git(root, "config", "--type=bool", "--get", "commit.gpgsign", check=False)
    if signing.returncode not in (0, 1):
        raise StoreError("could not read commit.gpgsign: %s" % signing.stderr.strip())
    for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD"):  # git refuses a commit of one path here too
        if (root / ".git" / name).exists():
            raise StoreError("a merge or cherry-pick is in progress in the store. Finish or abort it first")
    _git(root, "add", "-A", "--", LEDGER)
    staged = _staged(store)
    if len(staged) != 1 or staged[0] not in wanted:
        raise StoreError("what Git staged for remotes.jsonl is not what this command recorded (a Git filter, an "
                         "attribute or a changed file mode can do that); nothing was committed")
    rows = [row for row in _git_bytes(store, "ls-tree", "-z", base).split(b"\0")
            if row and row.partition(b"\t")[2] != path]
    rows.append(b"%s blob %s\t%s" % (staged[0][0].encode(), staged[0][1].encode(), path))
    tree = _git_bytes(store, "mktree", "-z", stdin=b"\0".join(rows) + b"\0").decode("ascii").strip()
    sign = ["-S"] if signing.stdout.strip() == "true" else []
    made = _git(root, "commit-tree", *sign, "-p", base, "-m", message, tree, identity=identity,
                extra_env=store._commit_dates()).stdout.strip()
    if _git(root, "update-ref", "-m", "commit: " + message, "HEAD", made, base, check=False).returncode:
        raise StoreError("git could not move HEAD to the new commit. Another commit may have been made at the same "
                         "time, or HEAD is locked; nothing was committed")


def _lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def _as_stored(store, text: str) -> set:
    """What Git may hold for a ledger with this text, as (mode, blob id): its
    bytes exactly, or with CRLF stored as LF. Anything else, such as a clean
    filter that drops an event, is another ledger."""
    from .store import _blob_id, _git

    data, head = text.encode("utf-8"), _git(store.root, "rev-parse", "HEAD").stdout.strip()
    return {(mode, _blob_id(blob, head)) for mode in ("100644", "100755") for blob in (data, _lf(data))}


def _committed(store, commit="HEAD"):
    """The ledger's (mode, blob id) in a commit, or None."""
    from .store import _git

    found = _git(store.root, "ls-tree", commit, "--", LEDGER).stdout.split()
    return (found[0], found[2]) if found else None


def _staged(store) -> list:
    """The ledger's (mode, blob id) for each entry in the index: one, or none,
    or several in an unresolved merge."""
    from .store import _git

    rows = _git(store.root, "ls-files", "-s", "--", LEDGER).stdout.splitlines()
    return [tuple(row.split()[:2]) for row in rows]


def _lost_history(store, commit: str, old: bytes) -> bool:
    """Whether an earlier commit held a ledger that the committed one, old,
    does not start with. Restoring from that commit would then lose events."""
    from .erase import _git_bytes

    log = _git_bytes(store, "log", "--format=", "--raw", "--no-abbrev", "--no-renames", "--full-history", "-m",
                     commit, "--", LEDGER).decode("utf-8", "replace")
    blobs = {row.split()[3] for row in log.splitlines() if row.startswith(":")}
    return any(not old.startswith(_lf(_git_bytes(store, "cat-file", "blob", blob)))
               for blob in blobs if blob.strip("0"))


def _baseline(store, kept="Nothing was changed, and the remote is still in git") -> tuple:
    """(the commit HEAD names, the ledger's text or None, its entry in that
    commit, its entries in the index), read once, before a caller writes
    anything. The rule: the file is HEAD's ledger, with nothing after it but
    whole events, and the index holds one of those two, with HEAD's mode. Then
    committing the file with more events at its end loses nothing that was
    committed, staged or written. A refusal ends with `kept`, which says what
    the caller left alone."""
    from .erase import _git_bytes
    from .sidecar import SidecarError, guard_paths
    from .store import StoreError, _git

    def refuse(why, advice=""):
        if advice and head and _lost_history(store, base, old):
            advice = (". The committed ledger lacks events that an earlier commit holds, so do not restore the file "
                      "or the index from HEAD. `git log -p -- remotes.jsonl` shows every version")
        raise StoreError("%s%s. %s" % (why, advice, kept))

    head, old = None, b""
    try:
        guard_paths(store.root, [store.root / LEDGER])
        text = _read(store)
    except (SidecarError, StoreError) as exc:
        refuse(exc)
    base = _git(store.root, "rev-parse", "HEAD").stdout.strip()
    head, staged = _committed(store, base), _staged(store)
    if head:
        old = _lf(_git_bytes(store, "cat-file", "blob", head[1]))
    if text is None:
        if head or staged:
            source = "" if staged and staged != [head] else "HEAD "
            refuse("remotes.jsonl is missing", ". `git checkout %s-- remotes.jsonl` in the store brings the %s one "
                   "back" % (source, "committed" if source else "staged"))
        return base, None, None, []
    data = _lf(text.encode("utf-8"))
    added = data[len(old):]
    if not data.startswith(old) or (added and old and not old.endswith(b"\n") and not added.startswith(b"\n")):
        refuse("remotes.jsonl does not start with the ledger that is committed, so committing it would lose "
               "history. A Git filter on it can cause this too. Compare them with `git diff HEAD -- remotes.jsonl`",
               ". `git checkout HEAD -- remotes.jsonl` in the store replaces the file with the committed one"
               if staged == [head] else ". Another version is staged, and restoring the committed one would lose it. "
               "`git show :remotes.jsonl` in the store shows it")
    if any(row.strip() and not _event(row) for row in added.decode("utf-8").split("\n")):
        refuse("remotes.jsonl has an uncommitted line that is not a whole event, as an interrupted write leaves. "
               "Complete that line or delete it")
    if len(staged) > 1 or (staged[0] if staged else None) not in _as_stored(store, text) | {head}:
        refuse("the staged remotes.jsonl is neither the committed one nor the file, and would be lost",
               ". Commit it, or unstage it with `git reset -- remotes.jsonl`")
    if head and staged[0][0] != head[0]:
        refuse("a change to the mode of remotes.jsonl is staged",
               ". Commit it, or unstage it with `git reset -- remotes.jsonl`")
    return base, text, head, staged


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
        # Both refuse before git adds a remote the ledger could not record.
        baseline = _baseline(store, "Nothing was added")
        differences(store, "tendmem", baseline[1] or "")
        _git(store.root, "remote", "add", "--", name, url)
        failed = "Git has the remote, but its ledger entry could not be committed, so `tendmem doctor` will try again"
        try:
            new = differences(store, "tendmem", baseline[1] or "")
        except StoreError as exc:
            raise StoreError("%s: %s" % (failed, exc)) from None
        _commit_events(store, baseline, new, "tendmem remote: add %s" % name, failed)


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
        listed = _output(_git, store, (0,), "remote")
        if listed is None:
            raise StoreError("git cannot list the store's remotes, so nothing was removed")
        if name not in listed.split("\n"):
            raise StoreError("git has no remote named %s" % safe if safe == name else "git has no such remote")
        # Committed before git forgets the remote, and only about this one:
        # what the ledger lacks about others is doctor's to record.
        held = _record(store, safe, url)
        if _git(store.root, "remote", "remove", "--", name, check=False).returncode:
            _record(store, safe)  # still configured, so say so again
            raise StoreError("git could not remove the remote %s" % safe)
        if safe == HIDDEN and url is None:  # an entry under that name can be another remote's
            return "it had no fetch URL, so remotes.jsonl may not hold it"
        if url is None and not any(e["name"] == safe for e in held):
            return "it had no fetch URL, so remotes.jsonl does not hold it"
        return "remotes.jsonl keeps it as a former remote"


def _record(store, name: str, removing: str | None = None) -> list:
    """Commit what the ledger lacks about one remote (its recorded name),
    then that its URL `removing` is removed, and return the ledger's events.
    An empty URL is one git holds; None is no URL. Returns only once HEAD
    holds them all, those an interrupted run left in the file included. On
    any failure the file and its index entry are put back."""
    from .store import StoreError, _ts

    base, text, head, staged = _baseline(store)
    new = [e for e in differences(store, "tendmem", text or "") if e["name"] == name]
    if removing is not None:
        new.append({"event": "removed", "name": name, "url": sanitize_url(removing),
                    "at": _ts(store.clock()), "via": "tendmem"})
    if text is None and not new:
        return []
    return _commit_events(store, (base, text, head, staged), new,
                          "tendmem remote: %s %s" % ("record" if removing is None else "remove", name),
                          "The remote is still in git, because its ledger entry could not be committed")


def _commit_events(store, baseline, new, message: str, failed: str) -> list:
    """Add these events to the ledger `_baseline` read, commit it, and return
    all its events. Returns only once HEAD holds them. On any failure the file
    and its index entry are put back, and the error starts with `failed`."""
    from .store import StoreError

    base, text, head, staged = baseline
    whole = text or ""
    if new:  # as `append` writes it
        whole += ("\n" if whole and not whole.endswith("\n") else "") + "".join(map(_line, new))
    # A change to the file's mode is not this command's to commit.
    wanted = {entry for entry in _as_stored(store, whole) if not head or entry[0] == head[0]}
    if head not in wanted:
        try:
            append(store, new)
            if _read(store) != whole:
                raise StoreError("remotes.jsonl does not read back with this change")
            _commit_staged(store, base, message, wanted)
        except BaseException as exc:
            left = _put_back(store, text, whole, staged, wanted)
            if not isinstance(exc, Exception):
                raise
            raise StoreError("%s: %s%s" % (failed, exc, left)) from None
    return events(store, whole)


def _put_back(store, text, whole, staged, wanted) -> str:
    """Undo a failed `_record`, and return what could not be undone, as a
    sentence for the person, or "". Not when HEAD already holds the ledger."""
    from .store import StoreError, _git

    path, left = store.root / LEDGER, []
    try:
        if _committed(store) in wanted:
            return ""
        # One command, so no failure can drop the entry. It is written even
        # when the blob is the same: Git can have kept the longer file's
        # size, and would call this one changed by its size alone.
        entry = ["--add", "--cacheinfo", "%s,%s,%s" % (*staged[0], LEDGER)] if staged \
            else ["--force-remove", "--", LEDGER]
        _git(store.root, "update-index", *entry, check=False)
        if _staged(store) != staged:
            left.append("its entry in the index")
    except (OSError, StoreError):
        left.append("its entry in the index")
    try:
        if text is None:
            if whole.startswith(_read(store) or ""):
                path.unlink(missing_ok=True)
        elif whole.startswith(now := _read(store) or "") and now.startswith(text):  # only what this run wrote
            os.truncate(path, len(text.encode("utf-8")))
        if _read(store) != text:
            left.append("the file")
    except (OSError, StoreError):
        left.append("the file")
    if not left:
        return ""
    return (". remotes.jsonl could not be put back as it was (%s). Before you try again, check it with `git status` "
            "and `git diff HEAD -- remotes.jsonl`" % " and ".join(left))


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
        # Also when nothing is pending: a former remote can be what was lost.
        _baseline(store, "Nothing was recorded")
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
            baseline = _baseline(store, "Nothing was recorded")
            new = differences(store, "doctor", baseline[1] or "")
            if new:
                _commit_events(store, baseline, new, "tendmem remote: ledger", "The ledger could not be committed")
    except StoreError as exc:
        report.warnings.append("remotes.jsonl lacks %d remote changes git shows (%s)" % (len(pending), exc))
        return
    for e in new:
        report.info.append("remotes.jsonl: recorded %s %s" % (e["event"], e["name"]))
