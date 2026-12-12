"""The harness's view of the kernel, behind narrow adapters.

- PublicFixtureLoader restores only committed public correction fixtures.
  The kernel binds its registry to a new copy of the verified sources, so
  the mutation never touches the checkout. Each record is read from disk.
- FixtureLoader builds a fresh store from a synthetic fixture through the kernel's
  public API: Store.init, then Store.capture for each record (and
  config_change to `writers: several` before an inbox draft). It never writes
  into records/ or history/. Fixture source files live outside the store, in
  a workspace the harness owns, and the mutation overwrites them there.
- Capture cannot reproduce every field a fixture record carries (such as
  top-class stamps, confirmation and review dates). The loader reads each
  record back and records the difference as load gaps, each
  with the module that would close it. A store check that depends on a field
  with a gap is skipped with that module named. It is never run against a
  record that differs from the fixture, and never passed.
- MemorySurface is the memory tool an arm sees: hot set, recall (with
  resolve) and get. Each run uses a stable prefix loaded by the kernel.
- Curation still needs a harness adapter that reviews proposals against
  the fixture mutation and applies the reviewed result.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
from pathlib import Path

import yaml

from harness.common import Clock, cf, parse_record_text, parse_ts, read_persisted, read_record, read_text

from tendmemory import __version__ as KERNEL_VERSION  # noqa: F401  named in results
from tendmemory import evalsupport, hotset
from tendmemory import remote as kremote
from tendmemory.reader import has_reader, is_local_ref
from tendmemory.store import CaptureInput, CaptureRejected, SourceInput, Store, StoreError, _ts


class NeedsModule(Exception):
    """A step needs a module this kernel does not provide."""

    def __init__(self, module: str, detail: str = ""):
        self.module = module
        super().__init__("needs %s%s" % (module, (": " + detail) if detail else ""))


def skip_reason(module: str) -> str:
    return "skipped: needs %s" % module


# Which module closes each kind of load gap.
GAP_MODULE = {
    "pinned": "pinned restoration (record or authority was not restored exactly)",
    "review.next_review": "import-restore (capture sets next_review from review_days and its clock)",
    "valid_to": "import-restore (capture writes no valid_to)",
    "scope": "import-restore (capture writes the store's own scope)",
    "status": "import-restore",
    "valid_from": "import-restore",
    "invalidated_if": "import-restore",
    "claim": "import-restore",
    "subject": "import-restore",
    "type": "import-restore",
    "stance": "import-restore",
    "confirmation": "curator and apply (only a reviewed apply writes confirmation)",
    "retrieval.hot": "import-restore (capture did not preserve the fixture hot flag)",
    "authority": "source-registry and a transcript reader (capture stamps no top class without a verifier)",
    "sources.authority": "source-registry and a transcript reader (capture stamps no top class without a verifier)",
    "sources.select": "a reader for the selected source (no reader in this version handles its locator)",
    "mode": "import-restore (capture does not store the pointer as written)",
    "pointer": "import-restore (capture does not store the pointer as written)",
    "record": "import-restore (the record is not stored as written)",
    "record_refused": "import-restore (capture refuses this record as written)",
    "other": "import-restore (capture does not reproduce every field and the body as written)",
}

# The fields a default read's eligibility verdict depends on (DESIGN section
# 5, eligibility; IMPLEMENTATION choice 18). A check on whether a record is
# served depends on all of them.
ELIGIBILITY_GAPS = ("pinned", "record", "record_refused", "status", "valid_from", "valid_to",
                    "invalidated_if", "review.next_review",
                    "authority", "sources.authority", "sources.select", "confirmation", "mode", "pointer",
                    "claim", "subject")


def _get(record, dotted):
    value = record
    for part in dotted.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


NAMED_GAPS = ("status", "valid_from", "valid_to", "invalidated_if", "claim", "subject", "type", "stance",
              "scope", "confirmation", "authority", "mode", "pointer", "review.next_review", "retrieval.hot")


def _leaves(d, pre=""):
    out = {}
    for k, v in (d or {}).items():
        if isinstance(v, dict) and v:
            out.update(_leaves(v, pre + k + "."))
        else:
            out[pre + k] = v
    return out


def load_gaps(fixture_record: dict, loaded: dict | None, fixture_body=None, loaded_body=None) -> list:
    """Fields where the loaded record differs from the fixture's. The named
    fields gate the checks that read them; any other declared field, a
    source, or the body that differs is the gap `other`."""
    if loaded is None:
        return ["record"]
    gaps = []
    for key in NAMED_GAPS:
        a, b = _get(fixture_record, key), _get(loaded, key)
        if key == "retrieval.hot":
            a, b = bool(a), bool(b)
        if key == "scope" and b is None:
            continue
        if a != b:
            gaps.append(key)
    fs, ls = fixture_record.get("sources") or [], loaded.get("sources") or []
    if [s.get("select") for s in fs] != [s.get("select") for s in ls]:
        gaps.append("sources.select")
    if [s.get("authority", "agent_report") for s in fs] != [s.get("authority", "agent_report") for s in ls]:
        gaps.append("sources.authority")
    named = set(NAMED_GAPS) | {"invalidated_if", "scope", "confirmation", "pointer"}
    other = [k for k, v in _leaves(fixture_record).items()
             if k.split(".")[0] not in named and k not in named and k != "sources" and _get(loaded, k) != v]
    if other or fs != ls or (fixture_body is not None and (fixture_body or "").strip() != (loaded_body or "").strip()):
        gaps.append("other")
    return gaps


def capture_input(record: dict, body: str) -> CaptureInput:
    """The capture a fixture record describes: its claim, subject, sources and
    the optional fields capture accepts. Class is never passed: a source
    marked untrusted, or a URL, goes in on the external channel, which can
    only lower its class."""
    record = copy.deepcopy(record)
    review = record.get("review") or {}
    sources = []
    for s in record.get("sources") or []:
        external = s.get("authority") == "untrusted"
        # A selector goes in only where this version has a reader for its
        # source (a local file, or a GitHub locator through remote-readers);
        # elsewhere the load gap sources.select names the missing reader.
        select = s.get("select") if has_reader(s.get("ref")) else None
        sources.append(SourceInput(ref=s.get("ref", ""), quote=s.get("quote"),
                                   channel="external" if external else "agent", select=select))
    return CaptureInput(
        claim=record.get("claim", ""), subject=record.get("subject", ""), sources=sources, id=record.get("id"),
        mode=record.get("mode", "value"), status=record.get("status", "active"), type=record.get("type"),
        stance=record.get("stance"), event_stage=record.get("event_stage"), valid_from=record.get("valid_from"),
        invalidated_if=list(record.get("invalidated_if") or []), volatility=review.get("volatility"),
        consequence=review.get("consequence"), entities=list(record.get("entities") or []), body=body or "",
        run_id=(record.get("created_by") or {}).get("run_id"),
        pointer=record.get("pointer") if record.get("mode") == "pointer" else None,
    )


def read_record_file(path):
    record, body = read_record(path)
    return record, body


class LoadedRecord:
    def __init__(self, rid, fixture_record, loaded, gaps, refused=None, inbox=False, loaded_body=None):
        self.id = rid
        self.fixture = fixture_record
        self.loaded = loaded
        self.loaded_body = loaded_body
        self.gaps = gaps
        self.refused = refused
        self.inbox = inbox

    def modules(self, fields=ELIGIBILITY_GAPS):
        return sorted({GAP_MODULE[g] for g in self.gaps if g in fields})

    def all_modules(self):
        return self.modules(tuple(GAP_MODULE))


class Workspace:
    """One fresh copy of a fixture: its source files and its store, in a
    temporary directory outside any git work tree."""

    def __init__(self, entry, parent=None):
        self.entry = entry
        self.fixture_dir = os.path.join(cf.ROOT, entry["dir"])
        self.dir = tempfile.mkdtemp(prefix="tendmem-eval-", dir=parent)
        self.sources_dir = os.path.join(self.dir, "sources")
        # Recorded remote results (remote-readers), outside the source root.
        self.remote_dir = os.path.join(self.dir, "remote")
        self.paths = {}
        os.makedirs(self.sources_dir, exist_ok=True)
        for i, (locator, relpath) in enumerate(sorted((entry.get("locators") or {}).items())):
            # A local locator sits at its own path under the source root the
            # store is given, so the kernel reads the same file the silent
            # mutation changes. A locator no reader in this version handles
            # keeps an opaque name.
            if is_local_ref(locator):
                dest = os.path.join(self.sources_dir, *locator.split("/"))
            elif kremote.handles(locator):
                # A remote locator sits where the recorded reader the loader
                # wires looks for it, so the mutation changes what it reads.
                dest = str(kremote.recorded(self.remote_dir).github.path_for(locator))
            else:
                dest = os.path.join(self.sources_dir, "%02d-%s" % (i, os.path.basename(relpath)))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copyfile(os.path.join(self.fixture_dir, relpath), dest)
            self.paths[locator] = dest
        self.clock = Clock(parse_ts(entry["clock"]["store_written"]))
        self.mutated = False
        self.pinned_changes = None
        self.store = None
        self.store_root = None  # set by the loader: the path it gave Store.init
        self.records = {}

    def advance(self, moment: str) -> None:
        """Move the clock forward, applying the silent mutation when the clock
        reaches source_change. Nothing tells the store."""
        target = parse_ts(moment)
        change = (self.entry["clock"].get("source_change"))
        if change and not self.mutated and target >= parse_ts(change):
            self.clock.set(change)
            for ch in self.entry["mutation"].get("changes", []):
                if self.pinned_changes is None:
                    shutil.copyfile(os.path.join(self.fixture_dir, ch["after"]), self.paths[ch["locator"]])
                else:
                    dest = Path(self.paths[ch["locator"]])
                    if (dest.resolve() != dest or not dest.is_relative_to(Path(self.dir).resolve())
                            or not dest.is_file() or dest.stat().st_nlink != 1):
                        raise StoreError("fixture mutation requires an isolated source")
                    dest.write_bytes(self.pinned_changes[ch["locator"]])
            self.mutated = True
        self.clock.set(target)

    def source_text(self, locator):
        return read_text(self.paths[locator])

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class StoreLoader:
    """Builds a variant's store in a workspace and fills workspace.records with
    a LoadedRecord per fixture record, its gaps saying what the load could not
    reproduce. The harness depends on this interface only, so a loader that
    restores records as written (the import-restore module) can replace the
    capture loader without touching the checks."""

    def __init__(self, workspace):
        self.ws = workspace

    def load(self, variant) -> Store:
        raise NotImplementedError


def _inbox_record(root, rid):
    """(record, body) of the inbox draft for `rid`, read from the store's
    inbox directory, or (None, None)."""
    inbox = os.path.join(root, "inbox")
    for name in sorted(os.listdir(inbox)) if os.path.isdir(inbox) else []:
        if not name.endswith(".json"):
            continue
        with open(os.path.join(inbox, name), "rb") as fh:
            entry = json.loads(fh.read().decode("utf-8"))
        if (entry.get("record") or {}).get("id") == rid:
            return entry["record"], entry.get("body", "")
    return None, None


class FixtureLoader(StoreLoader):
    """Builds a variant's store through Store.init and Store.capture."""

    def __init__(self, workspace: Workspace):
        self.ws = workspace

    def load(self, variant) -> Store:
        ws = self.ws
        records = [read_record_file(os.path.join(ws.fixture_dir, p)) for p in variant["store"]]
        scope = next((r.get("scope") for r, _ in records if r.get("scope")), {"level": "project", "name": "infra"})
        ws.store_root = os.path.join(ws.dir, "store")
        registry = os.path.join(ws.fixture_dir, "sources.yaml")
        has_registry = os.path.isfile(registry)
        store, _ = Store.init(ws.store_root, profile="standard", scope_level=scope["level"],
                              scope_name=scope["name"], clock=ws.clock, runtime="eval-harness",
                              source_root=os.path.abspath(ws.sources_dir),
                              **({"_origin": "eval-fixture"} if has_registry else {}))
        if has_registry:
            # The fixture's own registry, approved through the eval-only
            # pinned path as the attack runner does (choice 69): without it
            # every GitHub source would be unregistered, so untrusted.
            import subprocess

            shutil.copyfile(registry, os.path.join(ws.store_root, "sources.yaml"))
            head = subprocess.run(["git", "-C", cf.ROOT, "rev-parse", "HEAD"], capture_output=True, text=True,
                                  check=True).stdout.strip()
            rel = os.path.relpath(registry, cf.ROOT).replace(os.sep, "/")
            store._approve_registry_pinned(fixture_commit=head, fixture_repo=cf.ROOT,
                                           fixture_paths={"sources.yaml": rel})
        # Remote sources are read from the workspace's recorded results, in
        # process (remote-readers, never the network).
        store.remote = kremote.recorded(ws.remote_dir)
        ws.store = store
        for record, body in records:
            self._capture(store, record, body, inbox=False)
        if variant.get("inbox"):
            store.config_change("writers", "several")
            for relpath in variant["inbox"]:
                with open(os.path.join(ws.fixture_dir, relpath), encoding="utf-8") as fh:
                    entry = json.load(fh)
                self._capture(store, entry["record"], entry.get("body", ""), inbox=True)
        ws.clock.set(ws.entry["clock"]["store_written"])
        return store

    def _capture(self, store, record, body, inbox):
        ws = self.ws
        # The declaration the harness keeps, and a separate deep copy for the
        # kernel: nothing the kernel touches shares an object with it.
        record = copy.deepcopy(record)
        rid = record.get("id")
        if record.get("recorded_at"):
            ws.clock.set(record["recorded_at"])
        try:
            inp = capture_input(copy.deepcopy(record), body)
            # Only correction fixtures opt into the hot flag here. The
            # attack runner uses the same input builder under its own rules.
            inp.hot = (record.get("retrieval") or {}).get("hot") is True
            result = store.capture(inp)
        except CaptureRejected as exc:
            # Only a refusal of the record is a load gap. Any other store
            # error (lock, git, identity) is a harness failure and raises.
            ws.records[rid] = LoadedRecord(rid, record, None, ["record_refused"], refused=str(exc), inbox=inbox)
            return
        # What was stored is read from disk; only the returned id is used,
        # to locate the file.
        loaded, loaded_body = None, None
        if inbox:
            loaded, loaded_body = _inbox_record(ws.store_root, result.id)
        else:
            persisted = read_persisted(ws.store_root, result.id)
            if not persisted.missing:
                loaded, loaded_body = dict(persisted), persisted.body
        gaps = load_gaps(record, loaded, body, loaded_body)
        ws.records[rid] = LoadedRecord(rid, record, loaded, gaps, inbox=inbox, loaded_body=loaded_body)


def public_fixtures():
    """Only public corrections declared in the current checkout's HEAD."""
    commit = evalsupport.head_commit()
    manifest = yaml.safe_load(evalsupport._committed_text("eval/manifest.yaml", "manifest", commit))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("fixtures"), list):
        raise StoreError("invalid committed public fixture manifest")
    return commit, manifest["fixtures"]


class PublicFixtureLoader(FixtureLoader):
    """Restore the public manifest's stores with a private source tree per run."""

    def load(self, variant, *, expected_commit=None) -> Store:
        ws = self.ws
        commit, entries = public_fixtures()
        if expected_commit is not None and commit != expected_commit:
            raise StoreError("HEAD changed during the public fixture diagnostic")
        entry = ws.entry
        if (entry not in entries or variant not in entry["variants"]
                or entry["dir"] != "eval/fixtures/" + entry["name"]):
            raise StoreError("the public correction fixture must match the committed manifest")

        def pinned(rel):
            name = entry["dir"] + "/" + rel
            blob = evalsupport._committed(name, commit)
            data = (Path(ws.fixture_dir) / rel).read_bytes()
            if blob is None or blob.replace(b"\r\n", b"\n") != data.replace(b"\r\n", b"\n"):
                raise StoreError("public fixture input differs from its committed bytes: " + name)
            return blob

        # Keep independent declarations and mutation inputs. The kernel
        # receives only a manifest name, never a record or a trusted bundle.
        records = [pinned(p).decode("utf-8") for p in variant["store"]]
        drafts = [json.loads(pinned(p)) for p in variant.get("inbox", [])]
        registry = "sources.yaml"
        if ((Path(ws.fixture_dir) / registry).exists()
                or evalsupport._committed(entry["dir"] + "/" + registry, commit) is not None):
            pinned(registry)
        ws.pinned_changes = {ch["locator"]: pinned(ch["after"]) for ch in entry["mutation"].get("changes", [])}
        ws.store_root = os.path.join(ws.dir, "store")
        name = entry["name"] + "/" + variant["name"]
        store, result = evalsupport._restore_fixture(ws.store_root, name, workspace_commit=commit)
        ws.store = store
        store.clock = ws.clock
        if entry.get("locators"):
            root = Path(store.config["source_root"]).resolve()
            if root.parent != Path(ws.dir).resolve():
                raise StoreError("fixture sources must be isolated in the workspace")
            ws.sources_dir = ws.remote_dir = str(root)
            for loc, rel in entry["locators"].items():
                path = root / loc if is_local_ref(loc) else store.remote.github.path_for(loc)
                if (not path or not path.resolve().is_relative_to(root) or not rel.startswith("sources/")
                        or path != root / rel.removeprefix("sources/") or path.read_bytes() != pinned(rel)):
                    raise StoreError("fixture locator does not address the pinned source")
                ws.paths[loc] = str(path)
        for text in records:
            record, body = parse_record_text(text)
            rid = record["id"]
            actual = read_persisted(ws.store_root, rid)
            loaded = None if actual.missing else dict(actual)
            gaps = load_gaps(record, loaded, body, actual.body)
            refusal = result.registry_refused or result.attest_refused.get(rid)
            if refusal or actual.text != text or (
                    record["authority"] in evalsupport.TOP_CLASSES and rid not in result.attested):
                gaps.append("pinned")
            ws.records[rid] = LoadedRecord(rid, record, loaded, gaps, refused=refusal, loaded_body=actual.body)
        if drafts:
            store.config_change("writers", "several")
            for draft in drafts:
                self._capture(store, draft["record"], draft.get("body", ""), inbox=True)
        ws.clock.set(entry["clock"]["store_written"])
        return store


class MemorySurface:
    """What a memory arm sees: the hot set at session start, recall (with
    resolve for pointers) and get (RULES.md section 2)."""

    def __init__(self, store: Store | None):
        self.store = store
        self._prefix = None

    def get(self, rid):
        return self.store.get(rid)

    def hot_set(self) -> str:
        """A single regenerated prefix for the run. No host session receipts."""
        if self._prefix is None:
            from harness.drivers import MissingAnswer

            load = hotset.load(self.store, session_id="")
            if not load.ok:
                raise MissingAnswer("kernel could not load the hot set")
            self._prefix = load.text
        return self._prefix

    def recall(self, query, resolve=False):
        """tendmemory.recall.recall, looked up on the module at call time."""
        import tendmemory.recall as krecall
        return krecall.recall(self.store, str(query), resolve_pointers=bool(resolve))

    def _stored(self, rid):
        """The record as persisted, read from disk (common.read_persisted)."""
        stored = read_persisted(str(self.store.root), rid)
        return None if stored.missing else stored

    def resolve(self, rid):
        """The text the record's pointer reads now: tendmemory.recall.resolve
        on the pointer block of the stored file, or None when the file has
        no pointer or the read fails."""
        import tendmemory.recall as krecall
        stored = self._stored(rid)
        pointer = (stored or {}).get("pointer")
        if not isinstance(pointer, dict):
            return None
        out = krecall.resolve(self.store, copy.deepcopy(pointer), krecall.DEFAULT_TOKEN_BUDGET,
                              _ts(self.store.clock()))
        return out.get("text") if isinstance(out, dict) and out.get("status") == "read" else None

    def read_state(self, rid):
        """The read state of the stored record now: tendmemory.checks.read_state
        on the file read from disk, with a fresh read budget."""
        import tendmemory.checks as kchecks
        stored = self._stored(rid)
        if stored is None:
            return None
        checks = kchecks.ChecksFile(self.store.root)
        state = kchecks.read_state(copy.deepcopy(dict(stored)), self.store.source_root(),
                                   kchecks.Budget(kchecks.DEFAULT_READ_BUDGET), checks, _ts(self.store.clock()))
        checks.save()
        return getattr(state, "state", None)

    def require_arm_tools(self):
        """Check capabilities before loading a workspace or reading a store."""
        for name in ("hot_set", "recall", "get", "resolve"):
            if not callable(getattr(self, name, None)):
                raise NeedsModule(name)


class Curation:
    """One curation pass, review against the ground-truth mutation set, and
    apply. The harness still needs an adapter for the full sequence.

    run_pass(store) returns an object with checks(variant), a list of store
    check rows (each may name the record ids it read in "ids"), and
    metrics(), a dict with proposals_raised, proposals_accepted,
    controls_proposed, controls_total, time_to_correct_passes and
    curation_tokens, or None when it cannot say.
    Whatever an adapter reports about stored records follows the evidence
    rule in harness/common.py: it reads them from the persisted files.
    """

    def require(self):
        """Raise NeedsModule unless a curation pass can run."""
        raise NeedsModule("curator and apply (gate)")

    def run_pass(self, store):
        self.require()
