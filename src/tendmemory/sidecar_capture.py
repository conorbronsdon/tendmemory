"""Where the store meets the sidecar: sensitive capture, reading a stub's
text back, and the sensitive-sidecar checks in `lint` and `doctor`
(docs/MODULES.md section 7). Store calls these from one place each, so the
module's logic stays here.
"""
from __future__ import annotations

import re

from . import sidecar
from .schema import RECORD_SCHEMA, record_errors, record_validator, sidecar_errors

MODULE = "sensitive-sidecar"
IDENTIFIER = re.compile(RECORD_SCHEMA["$defs"]["identifier"]["pattern"])
new_id = sidecar.new_id


def module_on(store) -> bool:
    return bool(store.config["modules"].get(MODULE))


def may_be_sensitive(store, inp) -> bool:
    """Whether decide() could make this capture sensitive: asked for, or
    left to the kernel with the module on and a personal-data shape in the
    input. Known before the record is built."""
    if inp.sensitive is not None:
        return bool(inp.sensitive)
    if not module_on(store):
        return False
    return any(sidecar.personal_data_shapes(t) for t in sidecar.capture_text(inp, inp.body or ""))


# What a build refusal may say about a capture that may be sensitive: the
# field it concerns and the kind of problem, never a value, a locator digest
# or a caller-supplied selector part.
_BUILD_REASONS = (
    "contains path traversal", "has no locator", "unknown source channel", "the selector cannot run",
    "a selector needs a local file", "could not read the selected file", "must match exactly once",
    "the quote differs from the selected span", "needs a pointer block", "needs at least one source",
    "needs a locator and a selector", "must be a mapping", "volatility must be one of",
    "the transcript cannot be read", "restates",
)
_FIELD = re.compile(r"^(source \d+|pointer|the pointer|a pointer)")


def redacted_reason(message: str) -> str:
    field = _FIELD.match(message)
    reason = next((r for r in _BUILD_REASONS if r in message), "rejected")
    return "%s: %s (details withheld: the capture may be sensitive)" % (
        field.group(1) if field else "capture", reason)


def decide(store, inp, record: dict, body: str) -> tuple:
    """(sensitive, warnings) for a capture. Refuses --sensitive with the
    module off, and a caller-chosen id on a sensitive record."""
    from .store import CaptureRejected

    from .erase import recaptured

    erased, warning = recaptured(store, record.get("claim"))
    if erased is not None:
        raise CaptureRejected("this claim was erased as %s, and that erase blocked recapture; "
                              "nothing was written" % erased)
    on = module_on(store)
    shapes = []
    for text in sidecar.capture_text(inp, body):
        shapes += [s for s in sidecar.personal_data_shapes(text) if s not in shapes]
    notes = [warning] if warning else []
    wanted = inp.sensitive
    if wanted is True and not on:
        raise CaptureRejected("--sensitive needs the sensitive-sidecar module, which is off in this "
                              "store; without it nothing is erasable and the text would stay in git")
    if wanted is None and shapes:
        if on:
            wanted = True
            notes.append("captured as sensitive because it holds a personal-data shape (%s); its text "
                         "is in the encrypted sidecar, not git. Pass --not-sensitive to keep it in git."
                         % ", ".join(shapes))
        else:
            notes.append("it holds a personal-data shape (%s), and with sensitive-sidecar off its text "
                         "goes into git, where only `tendmem scrub` can remove it" % ", ".join(shapes))
    elif wanted is False and shapes:
        notes.append("kept in git at the caller's request although it holds a personal-data shape "
                     "(%s); only `tendmem scrub` can remove it later" % ", ".join(shapes))
    sensitive = bool(wanted)
    if sensitive and inp.id is not None:
        raise CaptureRejected("a sensitive record gets an opaque id (s- and random characters); a "
                              "chosen id can give its content away, so --id is refused")
    return sensitive, notes


class Sealed:
    """The entry and key one capture wrote, until its stub is committed."""

    def __init__(self, root, rid, keys):
        self.root, self.rid, self.keys = root, rid, keys
        self.notes = []

    def discard(self) -> None:
        sidecar.delete_entry(self.root, self.rid)
        try:
            self.keys.destroy(sidecar.record_key_id(self.rid))
        except sidecar.SidecarError:
            pass


def profile_errors(store, record: dict) -> list:
    """Schema errors for a sensitive capture that name the field, the rule,
    and for a length rule the limit and the length, never the value."""
    out = []
    validator = record_validator(store.config["profile"], authority=store.config["modules"].get("authority"))
    for e in validator.iter_errors(record):
        where = "/".join(str(p) for p in e.absolute_path) or "record"
        if e.validator == "required" and isinstance(e.instance, dict):
            missing = [k for k in e.validator_value if k not in e.instance]
            out.append("%s: missing %s" % (where, ", ".join(missing)))
        elif e.validator in ("maxLength", "minLength", "maxItems", "minItems") and hasattr(e.instance, "__len__"):
            out.append("%s: %s %s, length %d" % (where, e.validator, e.validator_value, len(e.instance)))
        else:
            out.append("%s: fails %s" % (where, e.validator))
    return out


def _paths_only(errors) -> str:
    # Schema messages quote the offending value, which here can be the
    # record's text: name the field only.
    return "; ".join(sorted({e.split(":", 1)[0] for e in errors}))


def _cap_to_stub(store, stub: dict) -> list:
    """Stamp a sensitive stub at the class the stub alone supports (choice
    N+16). Every read, lint and history recompute a class from the stub,
    which keeps no quote, locator or selector, so a class only those can
    verify (system_of_record, principal_statement) could never be read
    back: the record would be withheld as stored above its class."""
    from . import authority as auth
    from .eligibility import with_recomputed_authority

    stamped, recomputed = with_recomputed_authority(stub, store._parent, store._authority())
    for source, now in zip(stub.get("sources") or [], stamped.get("sources") or []):
        if isinstance(source, dict) and isinstance(now, dict) and source.get("authority") in auth.RANK:
            source["authority"] = auth.weakest([source["authority"], now["authority"]])
    before = stub.get("authority")
    if before in auth.RANK:
        stub["authority"] = auth.weakest([before, recomputed])
    if stub.get("authority") != before:
        return ["stamped %s, not %s: a sensitive record keeps its quotes, locators and selectors in the "
                "sidecar, so its class is what its stub alone supports" % (stub["authority"], before)]
    return []


def seal(store, record: dict, body: str) -> tuple:
    """Write the entry and the record's key, and return (stub, "", Sealed).
    The stub is validated for the profile in force before anything is
    written; a refusal leaves no key and no entry behind."""
    from .store import CaptureRejected

    created = record.get("created_by") or {}
    # Names left on a stub come from the kernel's configuration, never from
    # capture input (record-schema.json, identifier): the run id is input.
    created.pop("run_id", None)
    for name in ("runtime", "principal"):
        if name in created and not IDENTIFIER.match(str(created[name])):
            raise CaptureRejected("the %s name must be an identifier (no spaces) on a sensitive record"
                                  % name)
    try:
        keys = sidecar.key_store(store.root)
    except sidecar.SidecarError as exc:
        raise CaptureRejected(str(exc)) from None
    rid = record["id"]
    try:
        key = keys.create(sidecar.record_key_id(rid))
    except sidecar.SidecarError as exc:
        raise CaptureRejected("no key could be made for the record: %s" % exc) from None
    sealed = Sealed(store.root, rid, keys)
    try:
        sidecar.write_locator(store.root, rid, keys.primary.locator())
        stub, entry = sidecar.split(record, body, key)
        sealed.notes = _cap_to_stub(store, stub)
        if store.config["profile"] == "strict" and "readers" not in (entry.get("access") or {}):
            raise CaptureRejected("the strict profile needs readers (access.readers); a sensitive record "
                                  "keeps them in its sidecar entry")
        errors = record_errors(stub, store.config["profile"],
                               authority=store.config["modules"].get("authority"))
        if errors:
            raise CaptureRejected("the stub fails the %s profile at %s"
                                  % (store.config["profile"], _paths_only(errors)))
        errors = sidecar_errors(entry)
        if errors:
            raise CaptureRejected("the sidecar entry fails the sidecar schema at %s" % _paths_only(errors))
        sidecar.write_entry(store.root, rid, entry, key)
    except sidecar.SidecarError as exc:
        sealed.discard()
        raise CaptureRejected("the record could not be sealed: %s" % exc) from None
    except BaseException:
        sealed.discard()
        raise
    return stub, "", sealed


def _keys(store):
    try:
        return sidecar.key_store(store.root)
    except sidecar.SidecarError:
        return None


def hydrate(store, record: dict):
    """(record with its text, body) when this machine holds the stub's entry
    and key and the module is on, else None."""
    if not module_on(store) or not record.get("sensitive") or record.get("status") == "erased":
        return None
    keys = _keys(store)
    if keys is None:
        return None
    entry, _ = sidecar.open_entry(store.root, record, keys)
    if entry is None:
        return None
    return sidecar.merge(record, entry), entry.get("body", "")


def sensitive_holder(store, subject: str, scope: tuple):
    """Id of an active sensitive record holding subject in scope, read from
    the sidecar entries this machine can open, or None. An entry this
    machine cannot open cannot be compared (MODULES section 7, the costs)."""
    from .recordfile import RecordFileError, split_record_file
    from .store import ACTIVE_DIRS

    keys = _keys(store)
    if keys is None:
        return None
    for _, p in store.iter_record_files(ACTIVE_DIRS):
        try:
            record, _ = split_record_file(store._read_record_text(p))
        except (OSError, UnicodeDecodeError, RecordFileError):
            continue
        if not (isinstance(record, dict) and record.get("sensitive") and record.get("status") == "active"):
            continue
        entry, _ = sidecar.open_entry(store.root, record, keys)
        if entry is not None and entry.get("subject") == subject and store.scope_key(record) == scope:
            return record.get("id")
    return None


# ------------------------------------------------------------ lint, doctor


def lint(store, report) -> None:
    """A record that names a sensitive parent in derived_from must itself
    be sensitive (SPEC section 2, writer rule 6)."""
    from .recordfile import RecordFileError, split_record_file

    for _, p in store.iter_record_files():
        try:
            record, _ = split_record_file(store._read_record_text(p))
        except (OSError, UnicodeDecodeError, RecordFileError):
            continue
        if not isinstance(record, dict) or record.get("sensitive"):
            continue
        parents = record.get("derived_from")
        for pid in parents if isinstance(parents, list) else []:
            parent = store._parent(pid)
            if isinstance(parent, dict) and parent.get("sensitive"):
                report.errors.append("%s: derives from the sensitive record %s and is not sensitive "
                                     "(SPEC section 2, writer rule 6)" % (p.relative_to(store.root).as_posix(), pid))


def doctor(store, report) -> None:
    from .store import _git

    listed = _git(store.root, "ls-files", "-z", "--", sidecar.SIDECAR_DIR, check=False)
    tracked = [name for name in listed.stdout.split("\0") if name]
    if listed.returncode:
        report.errors.append("git cannot say whether it tracks %s/; sensitive text must never enter git"
                             % sidecar.SIDECAR_DIR)
    if tracked:
        report.errors.append("%s/ is tracked by git (%d files); sensitive text must never enter git"
                             % (sidecar.SIDECAR_DIR, len(tracked)))
    if not module_on(store):
        return
    try:
        keys = sidecar.key_store(store.root)
    except sidecar.SidecarError as exc:
        report.errors.append("sidecar keys: %s" % exc)
        return
    report.info.append("sidecar keys: %s" % keys.describe())
    missing = []
    from .recordfile import RecordFileError, split_record_file

    for _, p in store.iter_record_files():
        try:
            record, _ = split_record_file(store._read_record_text(p))
        except (OSError, UnicodeDecodeError, RecordFileError):
            continue
        if isinstance(record, dict) and record.get("sensitive") and record.get("status") != "erased":
            entry, why = sidecar.open_entry(store.root, record, keys)
            if entry is None:
                missing.append("%s (%s)" % (record.get("id"), why))
    if missing:
        report.warnings.append("sensitive records whose content is not available here: %s"
                               % ", ".join(missing))
