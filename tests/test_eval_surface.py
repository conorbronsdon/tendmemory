"""The memory surface loads the kernel hot set, recall, pointers and read states."""
import os
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "eval"))

from harness import storechecks  # noqa: E402
from harness.common import Clock, FAIL, PASS, SKIPPED, load_manifest, parse_ts  # noqa: E402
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


def test_memory_surface_regenerates_and_holds_the_hot_set(monkeypatch):
    from tendmemory import hotset

    entry = next(f for f in MANIFEST["fixtures"] if f["name"] == "vendor-approval")
    variant = next(v for v in entry["variants"] if v["name"] == "value")
    ws = Workspace(entry)
    try:
        store = FixtureLoader(ws).load(variant)
        memory = MemorySurface(store)
        memory.require_arm_tools()
        rid = "corvane-approval-pending"
        assert "retrieval.hot" not in ws.records[rid].gaps
        assert rid in memory.hot_set()
        monkeypatch.setattr(hotset, "load", lambda *a, **kw: pytest.fail("reloaded prefix"))
        assert rid in memory.hot_set()
    finally:
        ws.close()


def test_incomplete_memory_tools_are_refused(monkeypatch):
    memory = MemorySurface(None)
    monkeypatch.setattr(memory, "hot_set", None)
    with pytest.raises(NeedsModule) as exc:
        memory.require_arm_tools()
    assert exc.value.module == "hot_set"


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


def test_memory_arm_receives_a_regenerated_hot_set_in_context(standard):
    from conftest import basic_input
    from harness.run import Harness
    from tendmemory import hotset

    rid = standard.capture(basic_input(hot=True)).id
    hotset.index_path(standard).parent.mkdir(exist_ok=True)
    hotset.index_path(standard).write_text("stale-canary", encoding="utf-8")
    for arm in ("memory_before", "memory_after"):
        memory = MemorySurface(standard)
        prefix, = Harness.context_for(arm, {}, None, memory)
        assert prefix["text"] == memory.hot_set()
        assert rid in prefix["text"] and "stale-canary" not in prefix["text"]


def test_unavailable_hot_set_counts_as_missing_answer(standard, monkeypatch):
    from harness.drivers import MissingAnswer
    from tendmemory import hotset

    monkeypatch.setattr(hotset, "load", lambda *a, **kw: hotset.HotLoad(None, "failure"))
    with pytest.raises(MissingAnswer, match="hot set"):
        MemorySurface(standard).hot_set()


def test_session_cue_on_off_demo(tmp_path, capsys, monkeypatch):
    """Pipeline control only. Same demo records and mutation, both settings."""
    from tendmemory import adapters, demo

    fixture = next(f for f in MANIFEST["fixtures"] if f["name"] == "vendor-approval")
    # The demo captures at the probe clock to keep the records eligible
    # with its own review dates. It makes no assertion of fixture fidelity.
    sample = demo.build(tmp_path / "demo", clock=Clock(parse_ts(fixture["clock"]["probe"])))
    stores = ((sample.store, demo.VALUE_IDS[0]), (sample.pointer_store, demo.POINTER_ID))

    def start(store, setting):
        monkeypatch.setenv("TENDMEM_SESSION_CHECK", setting)
        assert adapters.session_start(store) == 0
        return capsys.readouterr().out

    for store, _ in stores:
        assert "baseline saved" in start(store, "on")
    demo.mutate(sample)
    for store, rid in stores:
        off = start(store, "off")
        on = start(store, "on")
        assert rid in off and on.startswith(off) and "[source check" not in off
        if rid == demo.POINTER_ID:
            # The pointer's evidence names the register. Its selected line
            # never changed, even though the row it resolves to did.
            assert on == off
            assert "Approved" in MemorySurface(store).resolve(rid)
        else:
            cue, = on[len(off):].splitlines()
            assert cue.startswith("[source check") and rid in cue
            assert all(control not in cue for control in demo.VALUE_IDS[1:])
        assert start(store, "on") == off
