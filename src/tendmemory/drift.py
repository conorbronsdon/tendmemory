"""The `context-drift` integration (docs/MODULES.md section 18).

context-drift is a separate, deterministic checker for the files agents
read (`ssot_check.py`, manifest `.ssot.yaml`). This module uses what it has
today, and never writes to its manifest or to `sources.yaml`:

- Source declarations (`candidates`): each fact's `canonical` (a file and a
  one-group regex, or a JSON key path) has the shape of a source with a
  selector, so it is offered as a `sources.yaml` entry under the subject
  prefix `ssot/<fact name>`. The entries are printed for a person to add;
  the registry is approved by digest, so appending to it would only
  unapprove it, and adding an entry is tier 2 (`registry approve`, then a
  person's `config confirm`). A canonical the kernel cannot read the same
  way is reported, not offered: a key path ending in `#` (a length), a
  pattern outside the kernel's regex subset or without exactly one group, a
  canonical in another repository, a file that is not a local locator, or a
  pattern that does not match exactly once in the file now.
- Change events (`events`): the checker's `check --json` report is read as
  untrusted input. A fact whose canonical moved (its pattern no longer
  matches) or that drifted marks every active record with a source in the
  canonical's file (and, for drift, in a drifted copy's file). The marks go
  to `.derived/queue/context-drift.json`, beside the source-changed queue
  the next curator pass starts from. No record changes.
- Budgets (`budget`): runs the checker's `budget --json` over the source
  root and reports the instruction files past a runtime's load limit.
- Lint: `tendmem lint` with the module on runs the checker's `check --json`
  over the source root and prints its findings beside the store's own.

The checker is run as an argument list, with no shell, from a path given
with `--checker` or `TENDMEM_CONTEXT_DRIFT`. Not finding it is reported,
never an error in the store.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import selectors
from .reader import is_local_ref
from .recordfile import read_text

CHECKER_ENV = "TENDMEM_CONTEXT_DRIFT"
SUBJECT_PREFIX = "ssot/"
QUEUE = Path(".derived") / "queue" / "context-drift.json"
MARKING = ("canonical_moved", "drifted")
MAX_REPORT = 8 * 1024 * 1024
_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


class DriftError(Exception):
    pass


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")


def json_path(dotted) -> str | None:
    """A context-drift key path (`stats.platforms.0.views`) as a kernel
    json_path (`$.stats.platforms[0].views`), or None when it has no single
    value (a final `#` reads a length) or a key the kernel's paths cannot
    name."""
    if not isinstance(dotted, str) or not dotted:
        return None
    out = "$"
    for part in dotted.split("."):
        if part.isdigit():
            out += "[%d]" % int(part)
        elif _KEY.match(part):
            out += "." + part
        elif part and part != "#" and '"' not in part and "\\" not in part:
            out += '["%s"]' % part
        else:
            return None
    return out


@dataclass
class Candidates:
    entries: list = field(default_factory=list)   # sources.yaml entries
    skipped: list = field(default_factory=list)   # [{"fact", "reason"}]

    def yaml(self) -> str:
        if not self.entries:
            return ""
        return yaml.safe_dump(self.entries, sort_keys=False, allow_unicode=True, width=1000)


def load_manifest(path) -> dict:
    try:
        data = yaml.safe_load(read_text(Path(path)))
    except (OSError, UnicodeDecodeError) as exc:
        raise DriftError("the manifest cannot be read (%s)" % type(exc).__name__) from None
    except yaml.YAMLError:
        raise DriftError("the manifest is not valid YAML") from None
    if not isinstance(data, dict) or not isinstance(data.get("facts"), list):
        raise DriftError("the manifest has no list of facts")
    return data


def candidates(manifest: dict, root) -> Candidates:
    """sources.yaml entries for each canonical the kernel can read the same
    way, read against the source root `root`."""
    from .reader import SourceRoot

    src = SourceRoot(root)
    out = Candidates()
    for fact in manifest.get("facts") or []:
        name = fact.get("name") if isinstance(fact, dict) else None
        canon = fact.get("canonical") if isinstance(fact, dict) else None
        if not isinstance(name, str) or not _slug(name) or not isinstance(canon, dict):
            out.skipped.append({"fact": str(name), "reason": "no name or canonical"})
            continue
        ref = canon.get("file")
        if canon.get("repo"):
            out.skipped.append({"fact": name, "reason": "the canonical is in another repository"})
            continue
        if not is_local_ref(ref):
            out.skipped.append({"fact": name, "reason": "the canonical file is not a local locator"})
            continue
        if "json" in canon:
            path = json_path(canon.get("json"))
            if path is None:
                out.skipped.append({"fact": name, "reason": "the key path names no single value"})
                continue
            select = {"kind": "json_path", "path": path}
        elif isinstance(canon.get("pattern"), str):
            select = {"kind": "regex", "pattern": canon["pattern"]}
        else:
            out.skipped.append({"fact": name, "reason": "the canonical has no pattern or key path"})
            continue
        problem = selectors.validate(select)
        if problem:
            out.skipped.append({"fact": name, "reason": "the kernel cannot run it: %s" % problem})
            continue
        read = src.read(ref)
        if not read.ok:
            out.skipped.append({"fact": name, "reason": "the file cannot be read: %s" % read.reason})
            continue
        selection = selectors.select(read.text, select, ref)
        if not selection.ok:
            out.skipped.append({"fact": name, "reason": "it does not match exactly once now: %s" % selection.reason})
            continue
        out.entries.append({"subject_prefix": SUBJECT_PREFIX + _slug(name), "ref": ref, "select": select,
                            "structured": []})
    return out


# ------------------------------------------------------------ the report


def read_report(path) -> dict:
    """A `check --json` report, checked for shape. It is untrusted input:
    only fact names, statuses and file paths are used, and only paths that
    are local locators."""
    p = Path(path)
    try:
        if p.stat().st_size > MAX_REPORT:
            raise DriftError("the report is too large")
        data = json.loads(p.read_bytes().decode("utf-8"))
    except OSError as exc:
        raise DriftError("the report cannot be read (%s)" % type(exc).__name__) from None
    except (UnicodeDecodeError, ValueError):
        raise DriftError("the report is not JSON") from None
    return parse_report(data)


def parse_report(data) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("facts"), list):
        raise DriftError("the report has no list of facts")
    return data


@dataclass
class Events:
    marked: dict = field(default_factory=dict)   # record id -> [{"fact", "status", "file"}]
    facts: list = field(default_factory=list)    # [{"fact", "status"}] that mark records

    @property
    def exit_code(self) -> int:
        return 1 if self.marked else 0


def _local_file(value) -> bool:
    return isinstance(value, str) and is_local_ref(value)


def _files(fact: dict) -> list:
    """The local files a fact names, every value type-checked: the report
    is untrusted input, and anything malformed names no file."""
    status = fact.get("status")
    files = []
    canon = fact.get("canonical") if isinstance(fact.get("canonical"), dict) else {}
    if _local_file(canon.get("file")):
        files.append(canon["file"])
    copies = fact.get("copies")
    if status == "drifted" and isinstance(copies, list):
        for c in copies:
            # cross_repo is false or absent; 0, null or any other value is
            # not the boolean and names no file.
            if isinstance(c, dict) and c.get("status") == "drifted" and c.get("cross_repo", False) is False \
                    and _local_file(c.get("file")):
                files.append(c["file"])
    return files


def events(store, report: dict, at: str) -> Events:
    """Mark the active records that cite a moved or drifted canonical."""
    from .checking import active_records

    out = Events()
    by_file = {}
    facts = report.get("facts") if isinstance(report.get("facts"), list) else []
    for fact in facts:
        if not isinstance(fact, dict) or not isinstance(fact.get("status"), str) \
                or fact.get("status") not in MARKING or not isinstance(fact.get("name"), str):
            continue
        out.facts.append({"fact": fact["name"], "status": fact["status"]})
        for f in _files(fact):
            by_file.setdefault(f, []).append((fact["name"], fact["status"]))
    for rid, record in active_records(store):
        for s in record.get("sources") or []:
            ref = s.get("ref") if isinstance(s, dict) else None
            if not isinstance(ref, str):
                continue
            for name, status in by_file.get(ref, []):
                mark = {"fact": name, "status": status, "file": ref}
                if mark not in out.marked.setdefault(rid, []):
                    out.marked[rid].append(mark)
    _queue(store.root, out.marked, at)
    return out


QUEUE_OUTSIDE = "the drift queue's directory resolves outside the store"


def _queue(store_root, marked: dict, at: str) -> None:
    path = Path(store_root) / QUEUE
    # A directory link committed in the store would carry the write (and
    # mkdir) outside it: the queue's directory must resolve inside the store.
    root = Path(store_root).resolve()
    if not path.parent.resolve().is_relative_to(root):
        raise DriftError(QUEUE_OUTSIDE)
    try:
        current = json.loads(read_text(path))
        if not isinstance(current, dict):
            current = {}
    except (OSError, ValueError):
        current = {}
    for rid, marks in marked.items():
        current[rid] = {"at": at, "marks": marks}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # A fresh temporary file, never a fixed name: a link planted at a
        # fixed name would be followed to whatever it points at.
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline=chr(10)) as fh:
                fh.write(json.dumps(current, indent=2, sort_keys=True) + chr(10))
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        pass   # derived data, like the source-changed queue


# --------------------------------------------------------- the checker


def find_checker(given=None) -> str | None:
    path = given or os.environ.get(CHECKER_ENV)
    if path and Path(path).is_file():
        return str(Path(path).resolve())
    return None


_CHECKER_ENV = {"PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "LANG"}


def checker_env() -> dict:
    """The environment the checker runs with: only the named variables it
    needs to start and find files (paths, home, temp, locale), so nothing
    else this process holds (a token, a database URL) reaches it. It reads
    files; it needs no credential."""
    return {k: v for k, v in os.environ.items() if k.upper() in _CHECKER_ENV or k.upper().startswith("LC_")}


def run_checker(checker: str, args: list, timeout: int = 120) -> tuple:
    """(exit code, parsed JSON or None, problem or None). Argument list, no
    shell, no credentials in its environment, standard error discarded;
    the output is untrusted."""
    try:
        proc = subprocess.Popen([sys.executable, checker, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=checker_env())
    except OSError as exc:
        return 2, None, "the checker did not run (%s)" % type(exc).__name__
    # At most MAX_REPORT bytes are read, the same cap as a report file.
    fired = threading.Event()

    def _kill():
        fired.set()
        proc.kill()

    timer = threading.Timer(timeout, _kill)
    timer.daemon = True
    timer.start()
    try:
        out = proc.stdout.read(MAX_REPORT + 1)
        if len(out) > MAX_REPORT:
            proc.kill()
            proc.wait()
            return 2, None, "the checker's output is too large"
        code = proc.wait()
    finally:
        timer.cancel()
        proc.stdout.close()
    if fired.is_set():
        return 2, None, "the checker did not run (TimeoutExpired)"
    try:
        data = json.loads(out.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return code, None, "the checker did not print JSON (exit %d)" % code
    if not isinstance(data, dict):
        return code, None, "the checker's JSON is not an object"
    return code, data, None


def budget_lines(data: dict) -> list:
    rows = data.get("budgets") if isinstance(data.get("budgets"), list) else []
    out = []
    for r in rows:
        if isinstance(r, dict) and r.get("status") in ("over", "warn", "unreadable"):
            out.append("%s: %s (%s)" % (r.get("status"), r.get("file"), r.get("budget")))
    return out


def check_lines(data: dict) -> list:
    out = []
    for fact in data.get("facts") if isinstance(data.get("facts"), list) else []:
        if isinstance(fact, dict) and fact.get("status") not in (None, "in_sync"):
            out.append("%s: %s" % (fact.get("name"), fact.get("status")))
    out += budget_lines(data)
    return out
