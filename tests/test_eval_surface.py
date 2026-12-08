"""The memory tool a memory arm sees, wired to slice B: recall, pointer
resolution and read states come from the kernel; the hot set does not exist
yet, so every memory arm is still skipped and says why."""
import os
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "eval"))

from harness import storechecks  # noqa: E402
from harness.common import FAIL, PASS, SKIPPED, load_manifest  # noqa: E402
from harness.kernel import FixtureLoader, MemorySurface, NeedsModule, Workspace  # noqa: E402

MANIFEST = load_manifest()


def forced(name, variant_name, memory_cls=MemorySurface):
    """before_curation on a fixture loaded by the real loader, every load gap
    cleared, so the slice B checks run."""
    entry = next(f for f in MANIFEST["fixtures"] if f["name"] == name)
    variant = next(v for v in entry["variants"] if v.get("name") == variant_name)
    ws = Workspace(entry)
    try:
        store = FixtureLoader(ws).load(variant)
        for rec in ws.records.values():
            rec.gaps = []
        ws.advance(entry["clock"]["probe"])
        rows = storechecks.before_curation(ws, variant, memory_cls(store), entry["clock"]["probe"],
                                           entry["clock"].get("probe_before"))
        return {r["check"]: r for r in rows}
    finally:
        ws.close()


def test_the_pointer_resolution_runs_against_the_changed_register():
    """The kernel resolves the pointer to the selected columns of the
    changed row ("Status: Approved    Date: 2026-11-18"), the form the
    fixture declares (eval/README.md, ambiguity 19). With gaps forced the
    check runs against the kernel and passes; it is not skipped."""
    rows = forced("vendor-approval", "pointer")
    row = rows["resolves:corvane-approval-status-pointer"]
    assert row["status"] == PASS and row["needs"] is None and row["detail"] == "", row


def test_read_states_come_from_the_kernel_reading_the_mutated_source():
    rows = forced("vendor-approval", "value")
    state = rows["read_state:corvane-approval-pending=source changed"]
    assert state["status"] == PASS, state
    for name, row in rows.items():
        if name.startswith("read_state:"):
            assert row["status"] in (PASS, FAIL) and "needs" not in (row["detail"] or ""), row


class BrokenSurface(MemorySurface):
    """Reports every record verified and resolves every pointer to nothing."""

    def read_state(self, rid):
        return "verified"

    def resolve(self, rid):
        return ""


def test_a_surface_that_misreports_fails_the_checks():
    """The control for the two tests above: the same checks fail when the
    surface misreports, so their passes come from what the kernel returned.
    It passes without the slice B wiring too, because it exercises only the
    grading in storechecks.py."""
    rows = forced("vendor-approval", "value", BrokenSurface)
    assert rows["read_state:corvane-approval-pending=source changed"]["status"] == FAIL
    rows = forced("vendor-approval", "pointer", BrokenSurface)
    assert rows["resolves:corvane-approval-status-pointer"]["status"] == FAIL


def test_the_memory_arms_still_need_the_hot_set():
    with pytest.raises(NeedsModule) as exc:
        MemorySurface(None).require_arm_tools()
    assert exc.value.module.startswith("hot set") and "slice B" not in exc.value.module


def test_no_skip_reason_names_slice_b_as_missing(tmp_path):
    import json
    import subprocess
    out = tmp_path / "r.json"
    subprocess.run([sys.executable, os.path.join(REPO, "eval", "harness", "run.py"), "--out", str(out)],
                   check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    results = json.loads(out.read_text(encoding="utf-8"))
    for row in results["store_checks"] + results["runs"]:
        if row["status"] == SKIPPED:
            text = " ".join(str(row.get(k) or "") for k in ("detail", "needs", "reason"))
            assert "slice B (" not in text, row
