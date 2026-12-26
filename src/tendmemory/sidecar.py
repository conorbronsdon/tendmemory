"""The sensitive-sidecar module (docs/MODULES.md section 7).

A sensitive record is two things:

- a stub in git, under records/, review/ or history/, that carries no text:
  an opaque id, metadata, source classes and times, and a digest of the
  claim keyed with the record's own key;
- an entry at <store>/.sidecar/<id>.enc, untracked, holding every field
  that can carry text (docs/sidecar-schema.json), encrypted with a key used
  for that record only.

Keys live outside the store: in the operating system keyring when one is
usable, otherwise in a key directory outside the store (the documented
fallback, and what CI uses). Erasing a record destroys its key and deletes
its entry (tendmemory.erase).

Cryptography comes from the `cryptography` package: AES-256-GCM for the
entry, HMAC-SHA256 for the keyed claim digest, and HKDF-SHA256 to derive
one subkey for each from the record's key. No primitive is implemented here.
"""
from __future__ import annotations

import copy
import hmac
import hashlib
import json
import os
import re
import secrets
import string
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .recordfile import replace_file

CIPHER = "aes-256-gcm"
MAGIC = b"tendmem-sidecar-1\n"
SERVICE = "tendmemory"
SIDECAR_DIR = ".sidecar"
UNAVAILABLE = "sensitive record, content not available here"
# An invalidation condition with no detail still needs one item in the entry
# (the sidecar schema requires a detail per item, one item per condition).
NO_DETAIL = "(no detail)"
KEY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ALNUM = string.ascii_lowercase + string.digits
_ENTRY_INFO = b"tendmemory sidecar entry v1"
_DIGEST_INFO = b"tendmemory claim digest v1"
_AAD = b"tendmemory sidecar v1 "


class SidecarError(Exception):
    """A sidecar or key operation was refused or failed. The message never
    holds record text or key material."""


# ------------------------------------------------------------------ crypto
# cryptography is imported where it is used, so a read that opens no sidecar
# entry does not load it.


def _subkey(key: bytes, info: bytes) -> bytes:
    if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
        raise SidecarError("a record key is 32 bytes")
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(bytes(key))


def normalize_claim(text: str) -> str:
    """The form a claim is digested in: NFKC, case folded, runs of white
    space collapsed to one space, trimmed."""
    return " ".join(unicodedata.normalize("NFKC", text or "").casefold().split())


def keyed_digest(key: bytes, claim: str) -> str:
    mac = hmac.new(_subkey(key, _DIGEST_INFO), normalize_claim(claim).encode("utf-8"), hashlib.sha256)
    return "hmac-sha256:" + mac.hexdigest()


def encrypt(key: bytes, rid: str, entry: dict) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = secrets.token_bytes(12)
    plain = json.dumps(entry, sort_keys=True, ensure_ascii=False).encode("utf-8")
    sealed = AESGCM(_subkey(key, _ENTRY_INFO)).encrypt(nonce, plain, _AAD + rid.encode("ascii"))
    return MAGIC + nonce + sealed


def decrypt(key: bytes, rid: str, data: bytes) -> dict:
    if not data.startswith(MAGIC) or len(data) < len(MAGIC) + 12 + 16:
        raise SidecarError("not a sidecar entry")
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = data[len(MAGIC):len(MAGIC) + 12]
    try:
        plain = AESGCM(_subkey(key, _ENTRY_INFO)).decrypt(nonce, data[len(MAGIC) + 12:],
                                                          _AAD + rid.encode("ascii"))
    except InvalidTag:
        raise SidecarError("the entry does not open with this record's key") from None
    try:
        entry = json.loads(plain.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise SidecarError("the entry is not JSON") from None
    if not isinstance(entry, dict):
        raise SidecarError("the entry is not a JSON object")
    return entry


# -------------------------------------------------------------------- keys


def _check_kid(kid) -> str:
    if not isinstance(kid, str) or not KEY_ID_RE.match(kid):
        raise SidecarError("not a usable key id")
    return kid


def _is_link(path: Path) -> bool:
    """A symbolic link or a Windows junction (or reparse point). Erase never
    overwrites or removes through one: the bytes it would destroy are not
    the store's."""
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    if os.path.islink(path):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT


def guard_paths(root, paths) -> None:
    """The one guard every removal and overwrite in erase, scrub and key
    destruction runs, over all its targets before any material is touched
    and again after the person confirms. Each path must lie under root, and
    no component from root down to the path itself may be a symbolic link
    or a junction: whatever sits behind one is not the store's to destroy.
    root itself is where the caller chose to keep the store or the keys."""
    root = Path(os.path.abspath(str(root)))
    for p in paths:
        p = Path(os.path.abspath(str(p)))
        try:
            rel = p.relative_to(root)
        except ValueError:
            raise SidecarError("%s is outside %s; nothing was removed" % (p, root)) from None
        current = root
        for part in rel.parts:
            current = current / part
            if _is_link(current):
                raise SidecarError("%s is a link (on the way to %s); nothing is removed or overwritten "
                                   "through a link, and nothing was removed" % (current, p))


class DirKeys:
    """Keys as files in a directory outside the store, one per key id. The
    user keeps this directory out of backups and sync folders; a backup
    that holds it can open every entry it also holds."""

    name = "key directory"

    def __init__(self, path):
        self.path = Path(path)

    def _file(self, kid) -> Path:
        return self.path / (_check_kid(kid) + ".key")

    def locator(self) -> dict:
        return {"kind": "dir", "store": _fingerprint("dir:" + os.path.normcase(os.path.abspath(str(self.path))))}

    def get(self, kid, strict: bool = False):
        try:
            text = self._file(kid).read_text(encoding="ascii").strip()
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError):
            raise SidecarError("the key file for a key id cannot be read") from None
        try:
            key = bytes.fromhex(text)
        except ValueError:
            raise SidecarError("the key file for a key id is not a key") from None
        if len(key) != 32:
            raise SidecarError("the key file for a key id is not a key")
        return key

    def create(self, kid) -> bytes:
        path = self._file(kid)
        self.path.mkdir(parents=True, exist_ok=True)
        if sys.platform != "win32":
            os.chmod(self.path, 0o700)
        key = secrets.token_bytes(32)
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise SidecarError("a key already exists for this key id; keys are never replaced") from None
        with os.fdopen(fd, "w", encoding="ascii") as fh:
            fh.write(key.hex() + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return key

    def destroy(self, kid) -> bool:
        path = self._file(kid)
        guard_paths(self.path, [path])
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return False
        # Overwrite before unlinking. On a journaling or copy-on-write file
        # system, or an SSD, the old blocks may survive; the receipt's
        # residue list says so.
        try:
            with open(path, "r+b") as fh:
                fh.write(b"\0" * size)
                fh.flush()
                os.fsync(fh.fileno())
        except OSError:
            pass
        os.remove(path)
        return True


class KeyringKeys:
    """Keys in the operating system keyring, through the `keyring` package,
    under the service name `tendmemory`."""

    name = "OS keyring"

    def __init__(self, module):
        self.module = module

    def locator(self) -> dict:
        try:
            backend = self.module.get_keyring()
        except Exception as exc:  # noqa: BLE001
            raise SidecarError("the keyring backend cannot be named (%s)" % type(exc).__name__) from None
        name = type(backend).__module__ + "." + type(backend).__name__
        return {"kind": "keyring", "store": _fingerprint("keyring:" + name)}

    def get(self, kid, strict: bool = False):
        """A read for hydration treats a keyring failure as no key, so the
        record shows as not available. strict (create, destroy, and the check
        after a destroy) raises instead: a locked or failing keyring must
        never read as a destroyed key."""
        try:
            value = self.module.get_password(SERVICE, _check_kid(kid))
        except Exception as exc:  # noqa: BLE001
            if strict:
                raise SidecarError("the keyring could not be read (%s)" % type(exc).__name__) from None
            return None
        if not value:
            return None
        try:
            key = bytes.fromhex(value)
        except ValueError:
            raise SidecarError("the keyring entry for a key id is not a key") from None
        return key if len(key) == 32 else None

    def create(self, kid) -> bytes:
        if self.get(kid, strict=True) is not None:
            raise SidecarError("a key already exists for this key id; keys are never replaced")
        key = secrets.token_bytes(32)
        try:
            self.module.set_password(SERVICE, _check_kid(kid), key.hex())
        except Exception as exc:  # noqa: BLE001
            raise SidecarError("the keyring refused the key (%s)" % type(exc).__name__) from None
        if self.get(kid, strict=True) != key:
            raise SidecarError("the keyring did not keep the key")
        return key

    def destroy(self, kid) -> bool:
        if self.get(kid, strict=True) is None:
            return False
        try:
            self.module.delete_password(SERVICE, _check_kid(kid))
        except Exception as exc:  # noqa: BLE001
            raise SidecarError("the keyring refused to delete a key (%s)" % type(exc).__name__) from None
        return True


@dataclass
class Keys:
    """Where new keys go (primary) and every place a key is looked for and
    destroyed (backends): a key made under one setting is still found, and
    still destroyed, after the setting changes."""

    primary: object
    backends: list

    def get(self, kid, strict: bool = False):
        for backend in self.backends:
            key = backend.get(kid, strict=strict)
            if key is not None:
                return key
        return None

    def create(self, kid) -> bytes:
        if self.get(kid, strict=True) is not None:
            raise SidecarError("a key already exists for this key id; keys are never replaced")
        return self.primary.create(kid)

    def get_or_create(self, kid) -> bytes:
        key = self.get(kid, strict=True)
        return key if key is not None else self.primary.create(kid)

    def destroy(self, kid) -> bool:
        found = False
        for backend in self.backends:
            found = backend.destroy(kid) or found
        if self.get(kid, strict=True) is not None:
            raise SidecarError("a key is still present after it was destroyed")
        return found

    def guard(self, kid) -> None:
        """guard_paths over this key id's file in every key directory."""
        for b in self.backends:
            if isinstance(b, DirKeys):
                guard_paths(b.path, [b._file(kid)])

    def find(self, where):
        """The backend a locator names, when it is reachable now, else None."""
        for backend in self.backends:
            if backend.locator() == where:
                return backend
        return None

    def describe(self) -> str:
        return ", ".join(b.name + (" (%s)" % b.path if isinstance(b, DirKeys) else "")
                         for b in self.backends)


KIND_NAMES = {"dir": "key directory", "keyring": "OS keyring"}


def _fingerprint(text: str) -> str:
    """A non-secret name for a key store: enough to tell two apart, not
    enough to read back a path."""
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _import_keyring():
    try:
        import keyring  # noqa: PLC0415 - optional dependency
    except Exception:  # noqa: BLE001 - absent or broken: not usable
        return None
    return keyring


def _usable_keyring():
    module = _import_keyring()
    if module is None:
        return None
    try:
        backend = module.get_keyring()
        priority = float(getattr(backend, "priority", 0))
    except Exception:  # noqa: BLE001
        return None
    kind = type(backend).__module__ + "." + type(backend).__name__
    if priority <= 0 or ".fail" in kind.lower() or ".null" in kind.lower():
        return None
    return module


def default_key_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        return Path(base) / "tendmemory" / "keys"
    if sys.platform == "darwin":
        return Path(os.path.expanduser("~/Library/Application Support/tendmemory/keys"))
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return Path(base) / "tendmemory" / "keys"


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def key_store(store_root, everywhere: bool = False) -> Keys:
    """The key store for a store directory.

    TENDMEM_KEYS picks where new keys go: `keyring`, `dir`, or unset (auto:
    the keyring when the `keyring` package is installed and has a usable
    backend, otherwise the key directory). TENDMEM_KEY_DIR names the key
    directory (default: a per-user data directory). Neither is read from
    config.yaml, which is committed: no key location goes into git. A key
    directory inside the store is refused.

    everywhere (erase): every key store reachable now, the keyring included
    whenever one is usable, whatever TENDMEM_KEYS says, so a key is found and
    destroyed where it was made."""
    choice = (os.environ.get("TENDMEM_KEYS") or "auto").strip().lower()
    if choice not in ("auto", "keyring", "dir"):
        raise SidecarError("TENDMEM_KEYS must be keyring, dir or auto")
    key_dir = Path(os.environ.get("TENDMEM_KEY_DIR") or default_key_dir()).expanduser()
    key_dir = Path(os.path.abspath(key_dir))
    root = Path(os.path.abspath(Path(store_root)))
    resolved = key_dir.resolve() if key_dir.exists() else key_dir
    if _inside(key_dir, root) or _inside(resolved, root.resolve() if root.exists() else root):
        raise SidecarError("the key directory must be outside the store: a key beside its entry "
                           "would travel with every copy of the store")
    dir_keys = DirKeys(key_dir)
    module = _usable_keyring() if choice in ("auto", "keyring") or everywhere else None
    if choice == "keyring" and module is None and not everywhere:
        raise SidecarError("TENDMEM_KEYS=keyring, but no usable OS keyring is available (install "
                           "the `keyring` package, or set TENDMEM_KEYS=dir)")
    dirs = [dir_keys]
    if everywhere:
        default = Path(os.path.abspath(Path(default_key_dir()).expanduser()))
        if os.path.normcase(str(default)) != os.path.normcase(str(key_dir)) and not _inside(default, root):
            dirs.append(DirKeys(default))
    if module is None:
        return Keys(dir_keys, dirs)
    ring = KeyringKeys(module)
    return Keys(ring if choice != "dir" else dir_keys, [ring] + dirs)


def record_key_id(rid: str) -> str:
    return "rec-" + rid


# ------------------------------------------------------------------ entries


def new_id(taken) -> str:
    while True:
        rid = "s-" + "".join(secrets.choice(_ALNUM) for _ in range(12))
        if rid not in taken:
            return rid


def entry_path(root, rid: str) -> Path:
    return Path(root) / SIDECAR_DIR / (rid + ".enc")


def write_entry(root, rid: str, entry: dict, key: bytes) -> Path:
    path = entry_path(root, rid)
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_file(path, encrypt(key, rid, entry))
    return path


def locator_path(root, rid: str) -> Path:
    return Path(root) / SIDECAR_DIR / (rid + ".where")


def write_locator(root, rid: str, where: dict) -> None:
    """Which key store holds the record's key, as a non-secret locator, kept
    beside the entry (untracked): erase destroys the key there."""
    path = locator_path(root, rid)
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_file(path, (json.dumps(where, sort_keys=True) + "\n").encode("utf-8"))


def read_locator(root, rid: str):
    try:
        where = json.loads(locator_path(root, rid).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, ValueError):
        raise SidecarError("the key locator of a sensitive record cannot be read") from None
    if not isinstance(where, dict) or where.get("kind") not in KIND_NAMES:
        raise SidecarError("the key locator of a sensitive record is not a locator")
    return where


def delete_entry(root, rid: str) -> bool:
    guard_paths(root, [locator_path(root, rid), entry_path(root, rid)])
    try:
        os.remove(locator_path(root, rid))
    except FileNotFoundError:
        pass
    path = entry_path(root, rid)
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return False
    try:
        with open(path, "r+b") as fh:
            fh.write(secrets.token_bytes(size))
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        pass
    os.remove(path)
    return True


def open_entry(root, stub: dict, keys: Keys):
    """(entry, None) when this machine holds the stub's entry and key and the
    entry belongs to the stub, else (None, reason)."""
    from .schema import sidecar_errors

    block = stub.get("sidecar")
    rid = stub.get("id")
    if not stub.get("sensitive") or not isinstance(block, dict) or not isinstance(rid, str):
        return None, "not a sensitive stub with a sidecar block"
    try:
        key = keys.get(block.get("key_id"))
    except SidecarError as exc:
        return None, str(exc)
    if key is None:
        return None, "its key is not on this machine"
    try:
        data = entry_path(root, rid).read_bytes()
    except FileNotFoundError:
        return None, "its sidecar entry is not on this machine"
    except OSError:
        return None, "its sidecar entry cannot be read"
    try:
        entry = decrypt(key, rid, data)
    except SidecarError as exc:
        return None, str(exc)
    if sidecar_errors(entry) or entry.get("id") != rid:
        return None, "its sidecar entry fails the sidecar schema"
    if not hmac.compare_digest(keyed_digest(key, entry["claim"]), str(block.get("digest"))):
        return None, "its sidecar entry does not belong to this stub"
    return entry, None


# ------------------------------------------------------------- split, merge

_SOURCE_TEXT = ("ref", "select", "quote", "sha256")


# Fields a stub may carry, copied whole: the kernel writes each of them, and
# every string among them is an enum, a date, a digest, a record id, or a
# name from the store's configuration. Everything a caller supplies (subject,
# claim, entities, body, locators, quotes, selectors, details, readers, run
# ids) goes to the entry. A field on neither list stops the capture.
_STUB_KERNEL = ("schema_version", "id", "type", "mode", "stance", "event_stage", "status", "valid_from",
                "valid_to", "recorded_at", "supersedes", "superseded_by", "authority", "derived_from",
                "depends_on", "review", "retrieval", "confirmation", "erasure", "sensitive")
_STUB_SPLIT = ("subject", "claim", "entities", "sources", "invalidated_if", "pointer", "access", "scope",
               "created_by", "sidecar")


def split(record: dict, body: str, key: bytes) -> tuple:
    """(stub, entry) for a full record. The stub is built from an allowlist
    of kernel fields; the entry holds every caller-supplied value, in
    docs/sidecar-schema.json's shape."""
    unknown = sorted(k for k in record if k not in _STUB_KERNEL and k not in _STUB_SPLIT)
    if unknown:
        raise SidecarError("these fields have no place on a sensitive stub or in its entry: %s"
                           % ", ".join(unknown))
    rid = record["id"]
    stub = {k: copy.deepcopy(record[k]) for k in _STUB_KERNEL if k in record}
    entry = {"schema_version": 1, "id": rid, "subject": record["subject"], "claim": record["claim"]}
    if record.get("entities"):
        entry["entities"] = list(record["entities"])
    if body:
        entry["body"] = body
    if isinstance(record.get("scope"), dict):
        stub["scope"] = {k: record["scope"][k] for k in ("level", "name") if k in record["scope"]}
    if isinstance(record.get("created_by"), dict):
        stub["created_by"] = {k: record["created_by"][k] for k in ("runtime", "principal")
                              if k in record["created_by"]}
    stub["sources"], entry["sources"] = [], []
    for source in record.get("sources") or []:
        stub["sources"].append({k: source[k] for k in ("authority", "observed_at") if k in source})
        entry["sources"].append({k: copy.deepcopy(source[k]) for k in _SOURCE_TEXT if k in source})
    conditions = record.get("invalidated_if") or []
    if conditions:
        stub["invalidated_if"] = [{k: c[k] for k in ("kind", "date") if k in c} for c in conditions]
        if any("detail" in c or "ref" in c for c in conditions):
            items = []
            for c in conditions:
                item = {"detail": c.get("detail", NO_DETAIL)}
                if "ref" in c:
                    item["ref"] = c["ref"]
                items.append(item)
            entry["invalidated_if"] = items
    pointer = record.get("pointer")
    if isinstance(pointer, dict):
        stub["pointer"] = {k: pointer[k] for k in ("read_before", "if_unreadable") if k in pointer}
        entry["pointer"] = {k: copy.deepcopy(pointer[k]) for k in ("ref", "select", "read") if k in pointer}
    if isinstance(record.get("access"), dict):
        entry["access"] = {"readers": list(record["access"].get("readers") or [])}
    stub["sensitive"] = True
    stub["sidecar"] = {"digest": keyed_digest(key, entry["claim"]), "key_id": record_key_id(rid),
                       "cipher": CIPHER}
    return stub, entry


def _items(value) -> list:
    return value if isinstance(value, list) else []


def merge(stub: dict, entry: dict) -> dict:
    """The record as `get` shows it: the stub with the entry's text put back."""
    record = copy.deepcopy(stub)
    record["subject"] = entry["subject"]
    record["claim"] = entry["claim"]
    if entry.get("entities"):
        record["entities"] = list(entry["entities"])
    for source, text in zip(_items(record.get("sources")), _items(entry.get("sources"))):
        if isinstance(source, dict):
            source.update(text)
    for cond, text in zip(_items(record.get("invalidated_if")), _items(entry.get("invalidated_if"))):
        if isinstance(cond, dict):
            if text.get("detail") != NO_DETAIL:
                cond["detail"] = text["detail"]
            if "ref" in text:
                cond["ref"] = text["ref"]
    if isinstance(record.get("pointer"), dict) and isinstance(entry.get("pointer"), dict):
        record["pointer"].update(entry["pointer"])
    if isinstance(entry.get("access"), dict):
        record["access"] = {"readers": list(entry["access"].get("readers") or [])}
    return record


# ------------------------------------------------------- personal data shapes

PERSONAL_SHAPES = (
    ("email address", re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")),
    ("phone number", re.compile(
        r"(?<![\w.])(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)\s?|\d{2,4}[\s.-])\d{3,4}[\s.-]\d{3,4}(?![\w.])")),
    ("phone number", re.compile(r"(?<![\w.-])\d{3}-\d{4}(?![\w-]|\.\d)")),
)


def personal_data_shapes(text) -> list:
    """Names of the personal-data shapes in text (DESIGN open question 4:
    this version recognises email addresses and phone numbers)."""
    found = []
    for name, pattern in PERSONAL_SHAPES:
        if isinstance(text, str) and pattern.search(text) and name not in found:
            found.append(name)
    return found


NOT_STORED_INPUT = ("transcript", "expected_sha256")


def capture_text(inp, body: str = "") -> list:
    """Every caller-supplied string a personal-data shape is looked for in:
    every field of the capture input, nested ones included (locators,
    selectors, quotes, details, readers, run ids), and the body. Not the
    session transcript: it is read for restatement taint only and never
    stored, so it cannot decide where the record's text is kept."""
    import dataclasses

    out = []

    def walk(value):
        if isinstance(value, str):
            out.append(value)
        elif dataclasses.is_dataclass(value) and not isinstance(value, type):
            for f in dataclasses.fields(value):
                if f.name in NOT_STORED_INPUT:
                    continue
                walk(getattr(value, f.name))
        elif isinstance(value, dict):
            for k, v in value.items():
                walk(k)
                walk(v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                walk(v)

    walk(inp)
    walk(body)
    return out
