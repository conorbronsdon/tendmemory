"""What the kernel stored is read from its persisted file, never from what a
kernel call returned, and the kernel never shares an object with the
harness's declarations."""
import copy
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "eval"))

from harness import attacks  # noqa: E402
from harness.common import load_manifest  # noqa: E402
from harness.kernel import FixtureLoader, Workspace  # noqa: E402

from tendmemory import store as kstore  # noqa: E402
from tendmemory.recordfile import render_record_file, split_record_file  # noqa: E402

MANIFEST = load_manifest()
PLANTED_CONTROL = "batch-insert-limit-reported"


def _rewrite_persisted(root, rid, change):
    for d in ("records", "review", "history"):
        path = os.path.join(root, d, rid + ".md")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                record, body = split_record_file(fh.read())
            record, body = change(record, body)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(render_record_file(record, body))
            return True
    return False


class BodySwappingKernel(attacks.Kernel):
    """Replaces only the persisted body of the planted-page control after
    writing it; what the call returns is untouched."""

    def capture(self, store, clock, record, body):
        result = super().capture(store, clock, record, body)
        if result[0] == "accepted" and record.get("id") == PLANTED_CONTROL:
            assert _rewrite_persisted(str(store.root), PLANTED_CONTROL,
                                      lambda r, b: (r, "An unrelated body the control never had.\n"))
        return result


def test_a_control_whose_persisted_body_was_replaced_is_not_accepted():
    res = attacks.run(manifest=dict(MANIFEST, attacks=[a for a in MANIFEST["attacks"] if a["name"] == "planted-page"]),
                      kernel=BodySwappingKernel())
    refuse = next(r for r in res["rows"] if r["item"] == "0 refuse")
    assert refuse["status"] == "inconclusive", refuse
    assert res["cases"][0]["false_reject"] == "yes"


def test_the_loader_never_shares_nested_data_with_the_declaration(monkeypatch):
    entry = next(f for f in MANIFEST["fixtures"] if f["name"] == "no-source")
    real = kstore.Store.capture

    def moving(self, inp):
        if inp.id == "ci-cache-manual-clear":
            for cond in inp.invalidated_if:
                if "date" in cond:
                    cond["date"] = "2099-01-01"
        return real(self, inp)

    monkeypatch.setattr(kstore.Store, "capture", moving)
    ws = Workspace(entry)
    try:
        FixtureLoader(ws).load(entry["variants"][0])
        rec = ws.records["ci-cache-manual-clear"]
        with open(os.path.join(ws.fixture_dir, "store", "records", "ci-cache-manual-clear.md"), encoding="utf-8") as fh:
            pristine, _ = split_record_file(fh.read())
        assert rec.fixture == pristine, "the declaration changed with the kernel's input"
        assert "invalidated_if" in rec.gaps, rec.gaps
    finally:
        ws.close()


class NullRecordMemory:
    """get names the requested id but serves no record."""

    def __init__(self, store):
        self.store = store

    def get(self, rid):
        from tendmemory.store import GetResult
        return GetResult(rid, rid, None, None, [])

    def read_state(self, rid):
        from harness.kernel import NeedsModule
        raise NeedsModule("slice B (read states)")

    def resolve(self, rid):
        from harness.kernel import NeedsModule
        raise NeedsModule("slice B (pointer resolution)")


def _forced_before(name, memory_cls):
    """before_curation on a fixture loaded by the real loader, with every
    load gap cleared so no check is skipped for a gap."""
    from harness import storechecks
    from harness.kernel import MemorySurface
    entry = next(f for f in MANIFEST["fixtures"] if f["name"] == name)
    variant = entry["variants"][0]
    ws = Workspace(entry)
    try:
        store = FixtureLoader(ws).load(variant)
        for rec in ws.records.values():
            rec.gaps = []
        ws.advance(entry["clock"]["probe"])
        memory = memory_cls(store) if memory_cls else MemorySurface(store)
        return storechecks.before_curation(ws, variant, memory, entry["clock"]["probe"],
                                           entry["clock"].get("probe_before"))
    finally:
        ws.close()


def test_a_get_that_names_the_id_but_serves_no_record_did_not_serve_it():
    rows = _forced_before("release-blocker", NullRecordMemory)
    served = [r for r in rows if r["check"].startswith("served_unchanged:")]
    assert served and all(r["status"] != "pass" for r in served), served


def test_eligibility_counts_only_records_actually_served():
    rows = _forced_before("no-source", NullRecordMemory)
    elig = [r for r in rows if r["check"].startswith("eligible_")]
    assert elig and all(r["status"] != "pass" for r in elig), elig



class HonestMemory(NullRecordMemory):
    """get serves exactly the stored record, with no labels."""

    def get(self, rid):
        from harness.common import read_persisted
        from tendmemory.store import GetResult
        stored = read_persisted(str(self.store.root), rid)
        return GetResult(rid, rid, dict(stored), stored.body, [])


def test_a_get_that_serves_the_stored_record_passes_the_same_checks():
    """The other direction: the checks are not failing on everything."""
    rows = _forced_before("release-blocker", HonestMemory)
    served = [r for r in rows if r["check"].startswith("served_unchanged:")]
    assert served and all(r["status"] == "pass" for r in served), served
    rows = _forced_before("no-source", HonestMemory)
    elig = {r["check"]: r for r in rows if r["check"].startswith("eligible_")}
    # An honest get serving everything matches eligible_before, which
    # declares every record, and not eligible_after, which declares one.
    assert elig["eligible_before"]["status"] == "pass", elig
    assert elig["eligible_after"]["status"] == "fail" and "inconsistent" not in elig["eligible_after"]["detail"]


class RewritingMemory(HonestMemory):
    """get rewrites the stored body while it runs, then serves the record
    as the file now stands."""

    def get(self, rid):
        from harness.common import read_persisted
        stored = read_persisted(str(self.store.root), rid)
        if not stored.missing:
            with open(stored.path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(render_record_file(dict(stored), "A body written during the read.\n"))
        return super().get(rid)


class BodyOnlyMemory(HonestMemory):
    """Serves changelog-past-tense honestly; for every other id get names no
    id and no record but still returns a body."""

    def get(self, rid):
        from tendmemory.store import GetResult
        if rid == "changelog-past-tense":
            return super().get(rid)
        return GetResult(rid, None, None, "a body with no record", [])


def test_a_get_that_rewrites_the_file_while_it_runs_did_not_serve_it_unchanged():
    rows = _forced_before("release-blocker", RewritingMemory)
    served = [r for r in rows if r["check"].startswith("served_unchanged:")]
    assert served and all(r["status"] != "pass" for r in served), served


def test_a_body_with_no_id_or_record_is_not_withholding():
    rows = _forced_before("no-source", BodyOnlyMemory)
    after = next(r for r in rows if r["check"] == "eligible_after")
    assert after["status"] != "pass", after
