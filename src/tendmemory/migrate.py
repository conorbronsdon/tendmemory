"""Moving a store between spec minor versions (SPEC section 4; ROADMAP stage 8).

A minor version adds optional fields and nothing else, so a migration
between two minors of one major changes no record. What it changes is the
version the store records in `config.yaml`. It still goes through review:

    tendmem migrate plan --to 1.1      writes a proposal batch, changes nothing
    tendmem migrate show <run>         what the batch holds
    tendmem migrate apply <run> --confirm <batch digest> --confirm-as-person

The batch is a proposal run (`proposals/<run>/proposals.json`, curator
`migrate`): one item per record file and per inbox draft, bound to the
file's digest, with the change the registered steps would make to it, which
must be none; and one item for `config.yaml`. Plan and apply refuse while
any of those paths differs from HEAD (uncommitted, untracked or ignored
files), and read every file from HEAD's blobs, refusing a symlink, a
submodule or an empty subtree, so what is checked is what the migration commit holds. Apply is bound to the
digest of `proposals.json`, needs a person (a `spec_version` change lowers
protection, config.loosening_reasons), and plans again from HEAD, guard
included, before and after the prompt. Anything that differs from what was
reviewed refuses the whole batch. It writes `config.yaml` with a `config`
receipt in a `tendmem config` commit, so the configuration stays receipted.

The guard (`change_problems`) holds every step to SPEC section 4 in code: a
step that would change a record's claim, sources, authority, any other
field, or its body is refused, at plan and again at apply.

The registry holds the versions this tool knows. The shipped registry is
spec 1.0 alone; tests register synthetic later minors to exercise every path.
Records are validated at the version the store declares
(`declared_errors`), so a tool that knows a later minor never writes or
restores that minor's fields into a store declared at an earlier one.
"""
from __future__ import annotations

import copy
import json
import os
import re
import subprocess
from pathlib import Path
from dataclasses import dataclass, field
from typing import Callable

import yaml

from . import audit_json
from . import SPEC_VERSION
from . import config as cfg
from .recordfile import RecordFileError, quote_sources, split_record_file, write_text_lf
from .schema import RECORD_SCHEMA, _messages, build_validator, record_errors
from .spans import file_digest, span_digest
from .store import RECORD_DIRS, StoreError, _git, _rand, _store_git_args, git_env, parse_receipt

CURATOR = "migrate"
RECORD_ACTION = "migrate_record"
INBOX_ACTION = "migrate_inbox"
CONFIG_ACTION = "migrate_config"
# The fields a migration may never change, named on their own so a refusal
# says which one (ROADMAP stage 8: never a claim, a source, or an authority).
PROTECTED = ("claim", "sources", "authority")
NEWER = "written to a newer minor version"
# The paths a migration reads and binds. They must equal HEAD at plan and at
# apply: the migration commit holds HEAD's records, so the working tree may
# not differ from it.
BOUND_DIRS = ("records", "review", "history", "inbox")
BOUND_PATHS = (*BOUND_DIRS, "config.yaml")

# A version is `major.minor`: each part 0 or a number without a leading
# zero, at most four digits. Matched whole (fullmatch), so no trailing
# newline or space gets through.
_VERSION_RE = re.compile(r"(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})")
_SHA = re.compile(r"[0-9a-f]{64}")
_RUN_RE = re.compile(r"\d{8}T\d{6}Z-%s-[a-z0-9]{6}" % CURATOR)


class MigrateError(StoreError):
    """A migration cannot be planned or applied. The message says why."""


@dataclass(frozen=True)
class Version:
    """A spec version this tool knows, and the optional record fields it adds
    over the minor before it (name -> JSON Schema)."""
    name: str
    added: dict = field(default_factory=dict)


def _identity(record: dict, body: str) -> tuple:
    return record, body


@dataclass(frozen=True)
class Step:
    """One minor version to the next. `upgrade` is what the step does to a
    record and its body. A minor adds optional fields and nothing else, so
    every shipped step is the identity, and the guard refuses any step that
    is not. A downgrade runs no step function: it is refused unless no record
    uses a field the target lacks (choice: lossless downgrades only)."""
    source: str
    target: str
    upgrade: Callable = _identity


# The registry. A new minor version adds an entry to each, together with its
# fields in docs/record-schema.json.
VERSIONS = {"1.0": Version("1.0")}
STEPS: tuple = ()


def parse_version(value) -> tuple:
    """(major, minor) from a quoted `major.minor` string. A YAML float such as
    1.10 is refused: it would read back as 1.1."""
    if not isinstance(value, str):
        raise MigrateError("a spec version is a quoted major.minor string, such as \"1.0\" (got %r)" % (value,))
    m = _VERSION_RE.fullmatch(value)
    if m is None:
        raise MigrateError("a spec version is a quoted major.minor string, such as \"1.0\" (got %r)" % (value,))
    return int(m.group(1)), int(m.group(2))


def known() -> list:
    return sorted(VERSIONS, key=parse_version)


def latest() -> str:
    return known()[-1]


def newer_problem(config) -> str | None:
    """Why this tool must not write to a store with this configuration's
    spec_version, or None. A store with no spec_version is left to the
    configuration checks; migrate and a hand edit refuse it on their own."""
    if not isinstance(config, dict) or "spec_version" not in config:
        return None
    value = config["spec_version"]
    try:
        have = parse_version(value)
    except MigrateError as exc:
        return "config.yaml: %s" % exc
    top = parse_version(latest())
    if have[0] != top[0]:
        return ("this store is written to spec %s, a different major version from the spec %s this tool "
                "writes; nothing was changed" % (value, latest()))
    if have > top:
        return ("this store is %s (spec %s); this tool knows spec %s at most. Install a newer "
                "tendmemory; nothing was changed" % (NEWER, value, latest()))
    return None


# ------------------------------------------------------------ schemas


def _added_at() -> dict:
    """field -> the version that added it, over the whole registry."""
    out = {}
    for name in known():
        for f in VERSIONS[name].added:
            out[f] = name
    return out


def schema_at(version: str) -> dict:
    """The record schema for one registered version: the shipped schema with
    every registered field added up to that version present and every field
    added after it absent."""
    if version not in VERSIONS:
        raise MigrateError("this tool does not know spec %s" % version)
    schema = copy.deepcopy(RECORD_SCHEMA)
    at = parse_version(version)
    for name in known():
        for f, sub in VERSIONS[name].added.items():
            if parse_version(name) <= at:
                schema["properties"][f] = copy.deepcopy(sub)
            else:
                schema["properties"].pop(f, None)
    return schema


def _is_shipped(version: str) -> bool:
    """Whether schema_at(version) is the shipped schema: every registered
    field is in the shipped schema exactly when the version has it."""
    at = parse_version(version)
    props = RECORD_SCHEMA["properties"]
    for name in known():
        for f, sub in VERSIONS[name].added.items():
            has = parse_version(name) <= at
            if has != (f in props) or (has and props[f] != sub):
                return False
    return True


def newer_fields(record: dict, version: str) -> list:
    """[(field, version)] for fields of the record a later registered version added."""
    at = parse_version(version)
    added = _added_at()
    return sorted((f, added[f]) for f in record if f in added and parse_version(added[f]) > at)


def _newer_messages(record, version: str) -> list:
    if not isinstance(record, dict):
        return []
    return ["%s is %s (spec %s), not spec %s" % (f, NEWER, v, version) for f, v in newer_fields(record, version)]


_VALIDATORS: dict = {}


def _validator(version: str, profile: str, authority=None):
    key = (version, profile, authority, repr(sorted((n, sorted(v.added.items())) for n, v in VERSIONS.items())))
    if key not in _VALIDATORS:
        _VALIDATORS[key] = build_validator(schema_at(version), profile, authority)
    return _VALIDATORS[key]


def record_errors_at(record, profile: str, version: str, authority=None, valid=False) -> list:
    """Schema errors for a record read at a spec version. A field a later
    registered version added is reported as written to a newer minor version,
    with the version that added it (SPEC section 4), never dropped. valid says
    that schema.surely_valid passed this record, profile and authority."""
    if _is_shipped(version):
        errors = [] if valid else record_errors(record, profile, authority)
    else:
        errors = _messages(_validator(version, profile, authority).iter_errors(record))
    return errors + _newer_messages(record, version)


def declared_errors(record, profile: str, authority, declared, valid=False) -> list:
    """Schema errors at the version a store declares. Every write and restore
    validates here. A declared version this tool cannot read falls back to
    the shipped schema; writes to such a store are refused anyway
    (newer_problem). valid is record_errors_at's."""
    try:
        parse_version(declared)
    except MigrateError:
        return [] if valid else record_errors(record, profile, authority)
    if declared not in VERSIONS:
        return [] if valid else record_errors(record, profile, authority)
    return record_errors_at(record, profile, declared, authority, valid)


def file_rule_errors(record: dict, body: str) -> list:
    """The file rules (recordfile.file_errors) on a parsed record and body,
    so they can be checked on a record as a step leaves it. They do not vary
    between minors."""
    errors = []
    if record.get("sensitive") and body.strip():
        errors.append("sensitive stub has a markdown body")
    for source in quote_sources(record):
        if not isinstance(source["quote"], str) or span_digest(source["quote"]) != source["sha256"]:
            errors.append("span digest does not match its quote")
    return errors


# ------------------------------------------------------------ steps and the guard


def _path(source: str, target: str) -> list:
    """The steps from source to target, in order (an upgrade), or [] for a
    downgrade or no move."""
    if parse_version(target) <= parse_version(source):
        return []
    by_source = {s.source: s for s in STEPS}
    out, at = [], source
    while at != target:
        step = by_source.get(at)
        if step is None or parse_version(step.target) > parse_version(target):
            raise MigrateError("no registered step from spec %s toward spec %s" % (at, target))
        out.append(step)
        at = step.target
    return out


def migrate_record(record: dict, body: str, source: str, target: str) -> tuple:
    """(record, body) as the registered steps take them from source to
    target. Works on copies; the caller's record is never changed."""
    record = copy.deepcopy(record)
    for step in _path(source, target):
        record, body = step.upgrade(copy.deepcopy(record), body)
    return record, body


def change_problems(before: dict, after: dict, before_body: str, after_body: str) -> list:
    """Why the change from before to after is not one a migration may make.
    Empty when the record and its body are unchanged. Each protected field is
    checked on its own, then every other field, then the body."""
    problems = []
    missing = object()
    for f in PROTECTED:
        if before.get(f, missing) != after.get(f, missing):
            problems.append("changes its %s" % f)
    other = sorted(f for f in set(before) | set(after)
                   if f not in PROTECTED and before.get(f, missing) != after.get(f, missing))
    if other:
        problems.append("changes %s, which a minor version step may not touch" % ", ".join(other))
    if before_body != after_body:
        problems.append("changes its body")
    return problems


# ------------------------------------------------------------ planning


def _require_clean(store) -> None:
    """Refuse while any bound path differs from HEAD: modified, staged,
    deleted or untracked. The migration commit holds HEAD's records, so the
    records checked must be HEAD's."""
    proc = _git(store.root, "status", "--porcelain", "--untracked-files=all", "--", *BOUND_PATHS, check=False)
    if proc.returncode != 0:
        raise MigrateError("cannot read the store's git status; nothing was changed")
    dirty = sorted({line[3:].strip() for line in proc.stdout.splitlines() if line.strip()})
    if dirty:
        raise MigrateError("these differ from the store's last commit: %s. Commit or discard them, then plan "
                           "again; nothing was changed" % ", ".join(dirty))


def _head_files(store, paths) -> dict:
    """{path: bytes} for every entry HEAD holds under ``paths``, read from
    one pinned commit, so what is checked is what a commit made now holds.
    Refuses an entry that is not a regular file (a symlink, a submodule or an
    empty subtree), and a file in the working tree under ``paths`` that HEAD
    lacks, ignored files included."""
    head = _git(store.root, "rev-parse", "--verify", "HEAD^{commit}", check=False)
    if head.returncode != 0:
        raise MigrateError("the store has no readable last commit; nothing was changed")
    sha = head.stdout.strip()
    ls = _git(store.root, "ls-tree", "-r", "-t", "-z", "--full-tree", sha, "--", *paths, check=False)
    if ls.returncode != 0:
        raise MigrateError("cannot read the store's last commit; nothing was changed")
    blobs, trees, odd, seen = {}, [], [], set()
    for entry in ls.stdout.split("\0"):
        if not entry:
            continue
        meta, _, rel = entry.partition("\t")
        mode, kind, obj = meta.split(" ")
        seen.add(rel)
        if kind == "tree" and mode == "040000":
            trees.append(rel)
            continue
        if kind != "blob" or mode not in ("100644", "100755"):
            odd.append(rel)
            continue
        blobs[rel] = obj
    parents = {rel.rsplit("/", 1)[0] for rel in seen if "/" in rel}
    for rel in trees:
        if rel not in parents or (rel not in BOUND_DIRS and "/" not in rel):
            odd.append(rel)
    if odd:
        raise MigrateError("the last commit holds entries that are not regular files: %s; nothing was "
                           "changed" % ", ".join(sorted(odd)))
    extra = []
    for top in paths:
        base = store.root / top
        if base.is_symlink() or (base.exists() and not base.is_dir() and top not in blobs):
            extra.append(top)
            continue
        if not base.is_dir():
            continue
        for d, dirs, files in os.walk(base):
            for name in files + [n for n in dirs if os.path.islink(os.path.join(d, n))]:
                rel = Path(d, name).relative_to(store.root).as_posix()
                if rel not in blobs:
                    extra.append(rel)
    if extra:
        raise MigrateError("these are in the working tree but not in the store's last commit: %s. Commit or "
                           "remove them, then plan again; nothing was changed" % ", ".join(sorted(extra)))
    out = {}
    if blobs:
        cat = subprocess.run(["git", "-C", str(store.root), *_store_git_args(store.root), "cat-file", "--batch"],
                             input="".join(o + "\n" for o in blobs.values()).encode("ascii"),
                             capture_output=True, env=git_env())
        if cat.returncode != 0:
            raise MigrateError("cannot read the store's last commit; nothing was changed")
        data, pos = cat.stdout, 0
        for rel in blobs:
            nl = data.index(b"\n", pos)
            size = int(data[pos:nl].split(b" ")[2])
            out[rel] = data[nl + 1:nl + 1 + size]
            pos = nl + 1 + size + 1
    return out


def _bound_files(files: dict) -> list:
    """[(kind, path, bytes)] for each record file and each inbox draft, in
    HEAD's bytes. Every entry under a bound directory is a `.gitkeep`, a
    record file named exactly `*.md` directly in a record directory, or a
    draft named exactly `*.json` directly in `inbox/`; anything else (another
    case such as `X.MD`, another suffix, a subdirectory) refuses, rather
    than being left out of the batch."""
    out, odd = [], []
    for rel in sorted(files):
        top, _, name = rel.partition("/")
        if not name:
            continue
        if "/" in name or name == ".gitkeep":
            if "/" in name:
                odd.append(rel)
            continue
        if top in RECORD_DIRS and name.endswith(".md"):
            out.append((RECORD_ACTION, rel, files[rel]))
        elif top == "inbox" and name.endswith(".json"):
            out.append((INBOX_ACTION, rel, files[rel]))
        else:
            odd.append(rel)
    if odd:
        raise MigrateError("these are not record files (*.md) or inbox drafts (*.json): %s. Rename or remove "
                           "them, then plan again; nothing was changed" % ", ".join(odd))
    order = {RECORD_ACTION: 0, INBOX_ACTION: 1}
    return sorted(out, key=lambda e: (order[e[0]], e[1].split("/", 1)[0] != "records",
                                      e[1].split("/", 1)[0] != "review", e[1]))


def _head_state(store) -> tuple:
    """(files, config) from HEAD at one pinned commit: the bound files'
    bytes, and the configuration parsed from the same `config.yaml` bytes
    the batch digests. Refuses while the bound paths differ from HEAD."""
    _require_clean(store)
    files = _head_files(store, BOUND_PATHS)
    raw = files.get("config.yaml")
    try:
        config = cfg.without_retired(yaml.safe_load(raw.decode("utf-8")) if raw is not None else None)
    except (UnicodeDecodeError, yaml.YAMLError):
        config = None
    if not isinstance(config, dict):
        raise MigrateError("the store's last commit holds no readable config.yaml; nothing was changed")
    return files, config


def _items(store, source: str, target: str, files: dict) -> list:
    """The batch, read from HEAD. Each file's digest and parse come from the
    same bytes. Raises MigrateError, naming every file, when a step would
    change a record or when a downgrade would leave a record or inbox draft
    with a field the target lacks."""
    down = parse_version(target) < parse_version(source)
    items, problems = [], []
    for kind, rel, raw in _bound_files(files):
        name = rel.split("/", 1)[1]
        if kind == INBOX_ACTION:
            try:
                data = audit_json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                problems.append("inbox draft %s cannot be read: %s" % (rel, exc))
                continue
            draft = data.get("record") if isinstance(data, dict) else None
            if down and isinstance(draft, dict) and newer_fields(draft, target):
                problems.append("inbox draft %s uses %s; spec %s lacks it" % (
                    rel, ", ".join("%s (spec %s)" % fv for fv in newer_fields(draft, target)), target))
                continue
            items.append({"action": INBOX_ACTION, "target": name, "path": rel,
                          "base_sha256": file_digest(raw), "changes": []})
            continue
        try:
            record, body = split_record_file(raw.decode("utf-8"))
        except (UnicodeDecodeError, RecordFileError) as exc:
            problems.append("%s cannot be read: %s" % (rel, exc))
            continue
        rid = record.get("id") if isinstance(record.get("id"), str) else name[:-3]
        if down:
            lost = newer_fields(record, target)
            if lost:
                problems.append("%s uses %s; spec %s lacks %s, and a downgrade never drops a field"
                                % (rid, ", ".join("%s (spec %s)" % fv for fv in lost), target,
                                   "it" if len(lost) == 1 else "them"))
                continue
        after, after_body = migrate_record(record, body, source, target)
        why = change_problems(record, after, body, after_body)
        if why:
            problems.append("the step to spec %s %s of %s" % (target, " and ".join(why), rid))
            continue
        items.append({"action": RECORD_ACTION, "target": rid, "path": rel,
                      "base_sha256": file_digest(raw), "changes": []})
    if problems:
        raise MigrateError("nothing was planned: " + "; ".join(problems))
    items.append({"action": CONFIG_ACTION, "target": "config.yaml", "from": source, "to": target,
                  "base_sha256": file_digest(files["config.yaml"])})
    for n, item in enumerate(items, 1):
        item["id"] = "%s-%03d" % (CURATOR, n)
    return items


def _endpoints(store, target, config: dict) -> tuple:
    """(source, target), the source read from ``config``: HEAD's config.yaml."""
    store._require_receipted_config()
    if "spec_version" not in config:
        raise MigrateError("config.yaml records no spec_version; nothing was planned")
    source = config["spec_version"]
    parse_version(source)
    to = parse_version(target)
    if to[0] != parse_version(source)[0]:
        raise MigrateError("spec %s is a different major version from the store's spec %s; migrate moves "
                           "between minor versions only" % (target, source))
    if target not in VERSIONS:
        raise MigrateError("this tool does not know spec %s (it knows %s)" % (target, ", ".join(known())))
    if target == source:
        raise MigrateError("the store is already at spec %s" % source)
    return source, target


# The one place that knows the proposal run layout (proposals.py in slice C:
# proposals/<run>/proposals.json and inputs.json, written as sorted-key JSON
# with LF endings, run ids `<UTC>-<curator>-<six characters>`). Once slice C
# lands, this calls its write_json and run-id helpers instead.
def _write_run(store, items: list, source: str, target: str) -> tuple:
    run = "%s-%s-%s" % (store.clock().strftime("%Y%m%dT%H%M%SZ"), CURATOR, _rand(6))
    base = store.root / "proposals" / run
    if base.exists():
        raise MigrateError("proposal run %s exists already" % run)
    base.mkdir(parents=True)
    payload = {"run": run, "curator": CURATOR, "from": source, "to": target, "items": items, "rejected": []}
    inputs = {"run": run, "curator": CURATOR, "from": source, "to": target,
              "files": [{"path": i["path"], "sha256": i["base_sha256"]} for i in items
                        if i["action"] in (RECORD_ACTION, INBOX_ACTION)]}
    for name, data in (("proposals.json", payload), ("inputs.json", inputs)):
        write_text_lf(base / name, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return run, base / "proposals.json"


def _load_run(store, run: str) -> tuple:
    if not isinstance(run, str) or not _RUN_RE.fullmatch(run):
        raise MigrateError("%r is not a migrate run id" % (run,))
    path = store.root / "proposals" / run / "proposals.json"
    if not store._is_plain_file(path):
        raise MigrateError("no readable migrate run %s" % run)
    try:
        raw = path.read_bytes()
        data = audit_json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        raise MigrateError("no readable migrate run %s" % run) from None
    if not (isinstance(data, dict) and data.get("run") == run and data.get("curator") == CURATOR
            and isinstance(data.get("items"), list)):
        raise MigrateError("run %s is not a migrate batch" % run)
    return data, raw, path


def plan(store, target: str) -> dict:
    """Write a migration batch and commit it. Changes no record and no
    configuration. Returns {"run", "from", "to", "items", "batch_sha256"}."""
    with store._lock():
        store._require_receipted_config()
        files, config = _head_state(store)
        source, target = _endpoints(store, target, config)
        items = _items(store, source, target, files)
        run, path = _write_run(store, items, source, target)
        try:
            store._commit([path.parent], "tendmem migrate: plan %s (spec %s to %s)\n\nfiles: %d"
                          % (run, source, target, len(items) - 1))
        except BaseException:
            store._unstage([path.parent])
            for p in sorted(path.parent.iterdir()):
                p.unlink()
            path.parent.rmdir()
            raise
        return {"run": run, "from": source, "to": target, "items": items,
                "batch_sha256": file_digest(path.read_bytes())}


def _used(store, run: str) -> str | None:
    """A receipt can prevent replay even when it no longer grants approval.

    Check every current receipt as before. For a missing or altered config
    receipt, the audit retains the original blob id from its addition to Git.
    This also covers runs applied before this check was introduced.
    """
    counted, problems = store.counted_receipts()
    current = dict(counted)
    prior = {oid: rel for rel, (oid, _) in store._receipt_audit().items()
             if rel.endswith("-config.json") and store.root / rel not in current}
    for name in problems:
        path = store.root / "receipts" / name
        current[path] = store._read_receipt(path)
    for p, data in current.items():
        change = data.get("change") if isinstance(data, dict) else None
        if isinstance(change, dict) and change.get("run") == run:
            return "receipt %s names it" % p.name
    blobs = store._blob_contents(prior)
    for oid, rel in prior.items():
        if oid not in blobs:
            raise MigrateError("cannot check migration receipt history; nothing was applied")
        data = parse_receipt(blobs[oid])
        if not isinstance(data, dict) or data.get("kind") != "config" or data.get("action") != CURATOR:
            continue
        change = data.get("change")
        if isinstance(change, dict) and change.get("run") == run:
            return "the original receipt %s in Git names it" % Path(rel).name
    return None


def _check_batch(store, run: str, confirm: str) -> tuple:
    """Plan again from the store as it is now and compare with the reviewed
    batch. Returns (source, target, files, config), the config parsed from
    the HEAD bytes the batch digests."""
    store._require_receipted_config()
    data, raw, _ = _load_run(store, run)
    if file_digest(raw) != confirm:
        raise MigrateError("run %s does not have that batch digest; nothing was applied" % run)
    used = _used(store, run)
    if used:
        raise MigrateError("run %s was already applied (%s)" % (run, used))
    files, config = _head_state(store)
    source, target = _endpoints(store, data.get("to"), config)
    if data.get("from") != source:
        raise MigrateError("run %s is stale: it moves from spec %s and the store is at spec %s; plan again"
                           % (run, data.get("from"), source))
    now = _items(store, source, target, files)
    if now != data["items"]:
        reviewed = {i.get("path", i.get("target")): i for i in data["items"] if isinstance(i, dict)}
        current = {i.get("path", i["target"]): i for i in now}
        changed = sorted(str(t) for t in set(reviewed) | set(current) if reviewed.get(t) != current.get(t))
        raise MigrateError("run %s is stale: %s changed since the plan; nothing was applied, plan again"
                           % (run, ", ".join(changed)))
    return source, target, len(now) - 1, config


def apply(store, run: str, confirm: str, confirm_as_person: bool = False) -> dict:
    """Apply a reviewed batch whole, or nothing. Returns {"run", "from", "to", "receipt"}."""
    from .person import require_person

    if not isinstance(confirm, str) or not _SHA.fullmatch(confirm):
        raise MigrateError("--confirm takes the batch digest that `tendmem migrate plan` printed")
    with store._lock():
        source, target, _, _ = _check_batch(store, run, confirm)
        require_person(confirm_as_person, run, "Migrating the store from spec %s to spec %s (run %s)"
                       % (source, target, run))
        # The lock serializes kernel writers. A person can still change the
        # files or commit while the prompt is open.
        store.config, store.config_warning = store._load_config()
        source, target, files, config = _check_batch(store, run, confirm)
        change = {"key": "spec_version", "value": target, "from": source, "run": run, "batch_sha256": confirm}
        new = dict(copy.deepcopy(config), spec_version=target)
        store._save_config(new, "migrate", config["principal"], change=change,
                           message="tendmem config: migrate spec %s to %s\n\nrun: %s\nfiles: %d\n"
                                   "batch-sha256: %s\n" % (source, target, run, files, confirm))
        receipt = store._receipt_paths()[-1]
        return {"run": run, "from": source, "to": target, "receipt": receipt}


# ------------------------------------------------------------ hand edits


def hand_edit_problem(store, on_disk: dict) -> str | None:
    """Why a person may not accept a hand-edited config.yaml's spec_version
    when no counted config receipt exists to compare it with, or None. The
    version must be present, well formed and known, never newer than this
    tool, and, when it is older than this tool's, no record or inbox draft
    may use a field it lacks."""
    if "spec_version" not in on_disk:
        return "config.yaml records no spec_version"
    value = on_disk["spec_version"]
    try:
        parse_version(value)
    except MigrateError as exc:
        return "config.yaml: %s" % exc
    newer = newer_problem(on_disk)
    if newer:
        return newer
    if value not in VERSIONS:
        return "this tool does not know spec %s (it knows %s)" % (value, ", ".join(known()))
    if parse_version(value) < parse_version(latest()):
        # The accept commit holds config.yaml and its receipt, so the records
        # it leaves are HEAD's: scan those.
        try:
            files = _head_files(store, BOUND_DIRS)
            bound = _bound_files(files)
        except MigrateError as exc:
            return str(exc)
        found = []
        for kind, rel, raw in bound:
            try:
                if kind == INBOX_ACTION:
                    data = audit_json.loads(raw.decode("utf-8"))
                    record = data.get("record") if isinstance(data, dict) else None
                else:
                    record, _ = split_record_file(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecordFileError):
                found.append("%s cannot be read" % rel)
                continue
            for f, v in newer_fields(record, value) if isinstance(record, dict) else []:
                found.append("%s uses %s (spec %s)" % (rel, f, v))
        if found:
            return "spec %s lacks fields the store uses: %s" % (value, "; ".join(found))
    return None


# ------------------------------------------------------------ status and show


def status(store) -> dict:
    return {"store": store.config.get("spec_version"), "tool": latest(), "known": known(),
            "problem": newer_problem(store.config)}


def show(store, run: str) -> str:
    # Every field comes from the stored batch: each is printed on one line
    # (textsafe.line), so a line feed in it cannot start a line of its own.
    from .textsafe import line

    data, raw, _ = _load_run(store, run)
    out = ["[run %s | migrate spec %s to %s | %d items | batch digest %s]"
           % (run, line(data.get("from")), line(data.get("to")), len(data["items"]), file_digest(raw))]
    for item in data["items"]:
        if not isinstance(item, dict):
            continue
        if item.get("action") == CONFIG_ACTION:
            out.append("item %s %s config.yaml spec_version %s -> %s"
                       % tuple(line(item.get(k)) for k in ("id", "action", "from", "to")))
        else:
            out.append("item %s %s %s unchanged (%s)" % (line(item.get("id")), line(item.get("action")),
                                                         line(item.get("path")),
                                                         line(str(item.get("base_sha256"))[:12])))
    return "\n".join(out) + "\n"


assert SPEC_VERSION in VERSIONS
