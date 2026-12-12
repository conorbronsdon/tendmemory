"""Round eight review fixes: a plan hashes what it shows, from one read, and
no public curate, review or proposals read serves a store mid-restore."""

import pytest

from tendmemory import curate, review
from tendmemory import proposals as props
from tendmemory import restore as restore_mod
from tendmemory.proposals import MATERIAL_KEYS, digest, record_digest
from tendmemory.store import StoreError

from test_slice_c_fixes3 import at_terminal, change_claim, mstore, two_rules  # noqa: F401


def test_1_a_write_between_selection_and_hashing_never_binds_unshown_content(mstore, monkeypatch):
    a, b = two_rules(mstore)
    shown_bytes = record_digest(mstore, b)
    real, edited = curate.priority, []

    def overlap(*args, **kw):
        if not edited:
            edited.append(1)
            change_claim(mstore, b, "Never squash commits, not even on main.")
        return real(*args, **kw)

    monkeypatch.setattr(curate, "priority", overlap)
    plan = curate.plan(mstore, "contradiction")
    assert edited
    [entry] = [e for e in plan["selection"] if e["id"] == b]
    assert entry["record"]["claim"] == "Never squash commits before merging."      # what it shows
    assert entry["material"] == digest({k: entry["record"].get(k) for k in MATERIAL_KEYS})
    assert entry["base_sha256"] == shown_bytes != record_digest(mstore, b)        # the bytes it read


def mark_restore(store):
    restore_mod.marker_path(store.root).write_text("{}", encoding="utf-8")


def test_2_public_reads_refuse_a_store_mid_restore_and_doctor_still_reports(mstore):
    two_rules(mstore)
    mark_restore(mstore)
    for call in (lambda: curate.select(mstore, "rot"),
                 lambda: curate.select(mstore, "contradiction"),
                 lambda: review.plan_writes(mstore, {}, {}, "run"),
                 lambda: props.open_flags(mstore),
                 lambda: props.needs_recheck(mstore, "contradiction"),
                 lambda: props.open_flag_labels(mstore, False, None),
                 lambda: props.escalated_rechecks(mstore)):
        with pytest.raises(StoreError, match="restore did not finish"):
            call()
    report = mstore.doctor()
    assert any("restore did not finish" in e for e in report.errors)


def test_2_retract_reads_its_target_inside_the_guard(mstore, monkeypatch):
    a, b = two_rules(mstore)
    real, moved = curate.record_digest, []

    def overlap(store, rid):
        if not moved:
            moved.append(1)
            restore_mod.bump_epoch(store.root)
        return real(store, rid)

    monkeypatch.setattr(curate, "record_digest", overlap)
    with pytest.raises(StoreError, match="a restore ran during this read"):
        curate.retract(mstore, a, "withdrawn")
    assert moved


def test_2_a_restore_during_select_refuses_it(mstore, monkeypatch):
    two_rules(mstore)
    real, moved = curate.priority, []

    def overlap(*args, **kw):
        if not moved:
            moved.append(1)
            restore_mod.bump_epoch(mstore.root)
        return real(*args, **kw)

    monkeypatch.setattr(curate, "priority", overlap)
    with pytest.raises(StoreError, match="a restore ran during this read"):
        curate.select(mstore, "rot")
