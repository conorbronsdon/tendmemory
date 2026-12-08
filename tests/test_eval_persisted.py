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
