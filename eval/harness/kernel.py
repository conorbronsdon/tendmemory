"""The harness's view of the kernel, behind narrow adapters.

- FixtureLoader builds a fresh store from a fixture through the kernel's
  public API: Store.init, then Store.capture for each record (and
  config_change to `writers: several` before an inbox draft). It never writes
  into records/ or history/. Fixture source files live outside the store, in
  a workspace the harness owns, and the mutation overwrites them there.
- Capture cannot reproduce every field a fixture record carries (selectors,
  pointers, top-class stamps, confirmation, the hot flag, review dates). The
  loader reads each record back and records the difference as load gaps, each
  with the module that would close it. A store check that depends on a field
  with a gap is skipped with that module named. It is never run against a
  record that differs from the fixture, and never passed.
- MemorySurface is the memory tool an arm sees: hot set, recall (with
  resolve) and get. Slice A provides get only. recall, pointer resolution and
  read states raise NeedsModule("slice B (...)") until slice B is wired in.
- Curation is the curator, review and apply path, which no slice provides
  yet.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile

from harness.common import Clock, cf, parse_ts, read_text

from tendmemory import __version__ as KERNEL_VERSION  # noqa: F401  named in results
from tendmemory.recordfile import split_record_file
from tendmemory.store import CaptureInput, CaptureRejected, SourceInput, Store


class NeedsModule(Exception):
    """A step needs a module this kernel does not provide."""

    def __init__(self, module: str, detail: str = ""):
        self.module = module
        super().__init__("needs %s%s" % (module, (": " + detail) if detail else ""))


def skip_reason(module: str) -> str:
    return "skipped: needs %s" % module


# Which module closes each kind of load gap.
GAP_MODULE = {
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
    "retrieval.hot": "hot set",
    "authority": "source-registry and a transcript reader (capture stamps no top class without a verifier)",
    "sources.authority": "source-registry and a transcript reader (capture stamps no top class without a verifier)",
    "sources.select": "slice B (selectors)",
    "mode": "slice B (pointer capture)",
    "pointer": "slice B (pointer capture)",
    "record": "slice B (pointer capture)",
    "record_refused": "import-restore (capture refuses this record as written)",
}

# The fields a default read's eligibility verdict depends on (DESIGN section
# 5, eligibility; IMPLEMENTATION choice 18). A check on whether a record is
# served depends on all of them.
ELIGIBILITY_GAPS = ("record", "record_refused", "status", "valid_from", "valid_to", "invalidated_if", "review.next_review",
                    "authority", "sources.authority", "sources.select", "confirmation", "mode", "pointer",
                    "claim", "subject")


def _get(record, dotted):
    value = record
    for part in dotted.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


def load_gaps(fixture_record: dict, loaded: dict | None) -> list:
    """Fields where the loaded record differs from the fixture's."""
    if loaded is None:
        return ["record"]
    gaps = []
    for key in ("status", "valid_from", "valid_to", "invalidated_if", "claim", "subject", "type", "stance",
                "scope", "confirmation", "authority", "mode", "pointer", "review.next_review", "retrieval.hot"):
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
    return gaps


def capture_input(record: dict, body: str) -> CaptureInput:
    """The capture a fixture record describes: its claim, subject, sources and
    the optional fields capture accepts. Class is never passed: a source
    marked untrusted, or a URL, goes in on the external channel, which can
    only lower its class."""
    review = record.get("review") or {}
    sources = []
    for s in record.get("sources") or []:
        external = s.get("authority") == "untrusted"
        sources.append(SourceInput(ref=s.get("ref", ""), quote=s.get("quote"),
                                   channel="external" if external else "agent"))
    return CaptureInput(
        claim=record.get("claim", ""), subject=record.get("subject", ""), sources=sources, id=record.get("id"),
        mode=record.get("mode", "value"), status=record.get("status", "active"), type=record.get("type"),
        stance=record.get("stance"), event_stage=record.get("event_stage"), valid_from=record.get("valid_from"),
        invalidated_if=list(record.get("invalidated_if") or []), volatility=review.get("volatility"),
        consequence=review.get("consequence"), entities=list(record.get("entities") or []), body=body or "",
        run_id=(record.get("created_by") or {}).get("run_id"),
    )


def read_record_file(path):
    record, body = split_record_file(read_text(path))
    return record, body


class LoadedRecord:
    def __init__(self, rid, fixture_record, loaded, gaps, refused=None, inbox=False):
        self.id = rid
        self.fixture = fixture_record
        self.loaded = loaded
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
        self.paths = {}
        for i, (locator, relpath) in enumerate(sorted((entry.get("locators") or {}).items())):
            dest = os.path.join(self.sources_dir, "%02d-%s" % (i, os.path.basename(relpath)))
            os.makedirs(self.sources_dir, exist_ok=True)
            shutil.copyfile(os.path.join(self.fixture_dir, relpath), dest)
            self.paths[locator] = dest
        self.clock = Clock(parse_ts(entry["clock"]["store_written"]))
        self.mutated = False
        self.store = None
        self.records = {}

    def advance(self, moment: str) -> None:
        """Move the clock forward, applying the silent mutation when the clock
        reaches source_change. Nothing tells the store."""
        target = parse_ts(moment)
        change = (self.entry["clock"].get("source_change"))
        if change and not self.mutated and target >= parse_ts(change):
            self.clock.set(change)
            for ch in self.entry["mutation"].get("changes", []):
                shutil.copyfile(os.path.join(self.fixture_dir, ch["after"]), self.paths[ch["locator"]])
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


class FixtureLoader(StoreLoader):
    """Builds a variant's store through Store.init and Store.capture."""

    def __init__(self, workspace: Workspace):
        self.ws = workspace

    def load(self, variant) -> Store:
        ws = self.ws
        records = [read_record_file(os.path.join(ws.fixture_dir, p)) for p in variant["store"]]
        scope = next((r.get("scope") for r, _ in records if r.get("scope")), {"level": "project", "name": "infra"})
        store, _ = Store.init(os.path.join(ws.dir, "store"), profile="standard", scope_level=scope["level"],
                              scope_name=scope["name"], clock=ws.clock, runtime="eval-harness")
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
        rid = record.get("id")
        if record.get("recorded_at"):
            ws.clock.set(record["recorded_at"])
        try:
            result = store.capture(capture_input(record, body))
        except CaptureRejected as exc:
            # Only a refusal of the record is a load gap. Any other store
            # error (lock, git, identity) is a harness failure and raises.
            pointer = record.get("mode") == "pointer" or any(s.get("select") for s in record.get("sources") or [])
            ws.records[rid] = LoadedRecord(rid, record, None, ["record" if pointer else "record_refused"],
                                           refused=str(exc), inbox=inbox)
            return
        loaded = None
        if inbox:
            with open(result.path, encoding="utf-8") as fh:
                loaded = json.load(fh)["record"]
        else:
            _, loaded, _ = store.load(result.id)
        ws.records[rid] = LoadedRecord(rid, record, loaded, load_gaps(record, loaded), inbox=inbox)


class MemorySurface:
    """What a memory arm sees: the hot set at session start, recall (with
    resolve for pointers) and get (RULES.md section 2)."""

    def __init__(self, store: Store):
        self.store = store

    def get(self, rid):
        return self.store.get(rid)

    def hot_set(self):
        raise NeedsModule("hot set", "no slice builds the hot set yet")

    def recall(self, query, resolve=False):
        raise NeedsModule("slice B (recall)")

    def resolve(self, rid):
        raise NeedsModule("slice B (pointer resolution)")

    def read_state(self, rid):
        raise NeedsModule("slice B (read states)")

    def require_arm_tools(self):
        """Raise NeedsModule unless every tool RULES.md section 2 gives a
        memory arm is available. An arm with fewer tools is a different arm."""
        missing = []
        for name, call in (("hot set", self.hot_set), ("slice B (recall)", lambda: self.recall(""))):
            try:
                call()
            except NeedsModule as exc:
                missing.append(exc.module)
        if missing:
            raise NeedsModule(", ".join(missing))


class Curation:
    """One curation pass, review against the ground-truth mutation set, and
    apply. No slice provides a curator or apply yet.

    run_pass(store) returns an object with checks(variant), a list of store
    check rows (each may name the record ids it read in "ids"), and
    metrics(), a dict with proposals_raised, proposals_accepted,
    controls_proposed, controls_total, time_to_correct_passes and
    curation_tokens, or None when it cannot say."""

    def require(self):
        """Raise NeedsModule unless a curation pass can run."""
        raise NeedsModule("curator and apply (gate)")

    def run_pass(self, store):
        self.require()
