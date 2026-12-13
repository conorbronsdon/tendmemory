"""Record reads must agree about which files belong to a store (#54)."""
import pytest

from conftest import selected_input
from tendmemory import gate, history
from tendmemory.export import ExportError, export_store
from tendmemory.store import StoreError


def link(path, target):
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("requires symlink support")


@pytest.fixture(params=["leaf", "parent"])
def linked(sstore, tmp_path, request):
    result = sstore.capture(selected_input())
    path = result.path if request.param == "leaf" else result.path.parent
    other = tmp_path / "elsewhere"
    path.rename(other)
    link(path, other)
    return sstore, result


def test_indirect_reads_respect_the_same_boundary(linked):
    store, result = linked
    assert not list(store.iter_eligible())
    assert not store.get(result.id).record
    assert not store._parent(result.id)
    assert store.active_holder("vendor/acme-hosting/approval-status", store.scope_key({})) is None
    assert store.lint().errors
    with pytest.raises(StoreError):
        history.why(store, result.id)
    with pytest.raises(StoreError):
        store.attest_preview(result.id)
    with pytest.raises(ExportError):
        export_store(store)


def test_gate_does_not_index_an_external_file(linked):
    store, result = linked
    # Distinct from the original committed blob the index should still know.
    result.path.write_text("A note that belongs elsewhere.", encoding="utf-8")
    assert not gate.MemoryIndex(store).matches("A note that belongs elsewhere.")


def test_inbox_scan_does_not_reference_a_linked_draft(sstore, tmp_path):
    draft = sstore.capture(selected_input(), proposal_only=True)
    other = tmp_path / "another-draft"
    draft.path.rename(other)
    link(draft.path, other)
    assert list(sstore._inbox_records()) == []
    assert any("inbox" in error for error in sstore.lint().errors)


@pytest.mark.parametrize("rid", ["../other", "..", "name\n", "name/child", "con", "", None])
def test_load_rejects_unusable_record_names_before_lookup(sstore, rid):
    assert sstore._record_path(rid) == (None, None)
    assert sstore.load(rid) == (None, None, None)
