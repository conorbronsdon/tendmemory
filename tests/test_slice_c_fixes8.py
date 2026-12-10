"""Round 18: one shape authority for every stored document of a run, and a
run with anything malformed in it is refused whole."""

import os
import shutil
import stat
import subprocess
import sys

import pytest

from test_slice_c_fixes3 import at_terminal, change_validity, contradiction, down, gone_run, mstore, two_rules  # noqa: F401
from test_slice_c_fixes7 import _rewrite_run
from test_stage2_review import forge
from tendmemory import curate, gate, proposals, review
from tendmemory.proposals import ProposalError


def _item(data, iid):
    [item] = [i for i in data["items"] if i.get("id") == iid]
    return item


def refused(store, run):
    """The run is refused whole: show, diff and json all raise, and the
    run counts as absent for curation."""
    for fmt in ("text", "diff", "json"):
        with pytest.raises(ProposalError, match="refused"):
            review.show(store, run, fmt)
    assert run in [r for r, _ in proposals.refused_runs(store)]


# ------------------------------------------------ R1: a missing target


def test_r18_an_item_missing_its_target_refuses_the_run(mstore):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    _rewrite_run(mstore, run, lambda data: _item(data, flag["id"]).pop("target"))
    refused(mstore, run)
    curate.plan(mstore, "contradiction")


def test_r18_an_original_missing_its_target_refuses_the_run(mstore):
    from conftest import selected_input

    rid = mstore.capture(selected_input()).id
    p = dict(down(mstore, rid), evidence=[{"ref": "ops/nothing-here.md", "select": {"kind": "whole"}}])
    result = curate.curate(mstore, "rot", proposals=[p])
    assert len(result.items) == 1, [r["reasons"] for r in result.rejected]
    [item] = result.items
    assert item["action"] == "flag" and isinstance(item.get("original"), dict), item
    _rewrite_run(mstore, result.run, lambda data: _item(data, item["id"])["original"].pop("target"))
    refused(mstore, result.run)


# --------------------------------- R2: shape rules for every known action


@pytest.mark.parametrize("key,value", [("bound", [5]), ("cites", [{"id": "squash-always", "sha256": "x"}]),
                                       ("records", [5]), ("records", ["ordinary-rule"]),
                                       ("bound", [{"id": "ordinary-rule", "material": "0" * 64}])], ids=repr)
def test_r18_a_change_carrying_a_malformed_flag_field_refuses_the_run(mstore, key, value):
    from conftest import basic_input

    a = mstore.capture(basic_input(id="ordinary-rule")).id
    b = mstore.capture(basic_input(id="other-rule", subject="x/other")).id
    result = curate.curate(mstore, "rot", proposals=[down(mstore, a, 0), down(mstore, b, 1)])
    iid = result.items[0]["id"]
    _rewrite_run(mstore, result.run, lambda data: _item(data, iid).__setitem__(key, value))
    refused(mstore, result.run)


# ----------------------------------- B2: nested evidence needs its ref


def test_r18_an_open_flag_whose_evidence_has_no_ref_refuses_the_run_and_curation_runs(mstore):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)

    def bad(data):
        _item(data, flag["id"])["evidence"] = [{"ref": "ops/approvals.md"}, {"quote": "no ref, no digest"}]
    _rewrite_run(mstore, run, bad)
    refused(mstore, run)
    curate.curate(mstore, "contradiction", proposals=[])
    assert any(run in w and "refused" in w for w in mstore.doctor().warnings)


# --------------------------------------- B3: stored bookkeeping

@pytest.mark.parametrize("value", [5, [5], [{"flag": ["x"], "outcome": "pending", "items": []}]], ids=repr)
def test_r18_malformed_rechecks_refuse_the_run_and_curation_runs(mstore, value):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    later = curate.curate(mstore, "contradiction", proposals=[]).run
    _rewrite_run(mstore, later, lambda data: data.__setitem__("rechecks", value))
    refused(mstore, later)
    curate.plan(mstore, "contradiction")
    curate.curate(mstore, "contradiction", proposals=[])


@pytest.mark.parametrize("key,value", [("stale", 5), ("refused", 5), ("stale", [{"id": ["x"]}]),
                                       ("refused", [{"id": "not an item id"}]), ("review_seq", True)], ids=repr)
def test_r18_a_malformed_apply_receipt_for_the_run_refuses_it(mstore, at_terminal, key, value):
    from conftest import basic_input

    a = mstore.capture(basic_input(id="ordinary-rule")).id
    b = mstore.capture(basic_input(id="other-rule", subject="x/other")).id
    c = mstore.capture(basic_input(id="third-rule", subject="x/third")).id
    result = curate.curate(mstore, "rot", proposals=[down(mstore, x, n) for n, x in enumerate((a, b, c))])
    run = result.run
    payload = {"run": run, "review_seq": 1, "review_sha256": "0" * 64, "applied": [], "stale": [], "refused": []}
    payload[key] = value
    forge(mstore, "apply", payload, commit_message="notes: by hand")
    refused(mstore, run)
    curate.plan(mstore, "rot")


# ------------------------------------------ B1: record reads never follow a link


def _dir_link(link, target):
    if sys.platform == "win32":
        out = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True,
                             stdin=subprocess.DEVNULL)
        return out.returncode == 0
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        return False
    return True


def _two_changes(store):
    from conftest import basic_input

    a = store.capture(basic_input(id="ordinary-rule")).id
    b = store.capture(basic_input(id="other-rule", subject="x/other")).id
    return a, curate.curate(store, "rot", proposals=[down(store, a, 0), down(store, b, 1)]).run


def _spy_record_reads(monkeypatch):
    opened = []
    for module in (review, proposals, gate, curate):
        real = module.read_text

        def spy(path, *args, _real=real, **kw):
            opened.append(str(path))
            return _real(path, *args, **kw)
        monkeypatch.setattr(module, "read_text", spy)
    return opened


def test_r18_review_never_reads_a_record_through_a_linked_records_directory(mstore, tmp_path, monkeypatch):
    _, run = _two_changes(mstore)
    elsewhere = tmp_path / "elsewhere"
    shutil.copytree(mstore.root / "records", elsewhere)
    shutil.rmtree(mstore.root / "records")
    assert _dir_link(mstore.root / "records", elsewhere), "no directory link could be made"
    opened = _spy_record_reads(monkeypatch)
    shown = review.show(mstore, run, "diff")
    assert curate.plan(mstore, "rot")["selection"] == []
    assert not any(p.endswith(".md") for p in opened), opened
    assert "no diff" in shown and proposals.record_digest(mstore, "ordinary-rule") is None


def test_r18_review_never_reads_a_record_file_that_is_a_link(mstore, monkeypatch):
    """The leaf check, on every platform: lstat reports the record file as
    a symlink (a real one needs a privilege Windows runners lack)."""
    a, run = _two_changes(mstore)
    leaf = mstore._record_path(a)[1]
    real_lstat = os.lstat

    def lstat(path, *args, **kw):
        st = real_lstat(path, *args, **kw)
        if os.path.abspath(str(path)) == os.path.abspath(str(leaf)):
            return os.stat_result((stat.S_IFLNK | 0o777,) + tuple(st)[1:])
        return st
    monkeypatch.setattr(os, "lstat", lstat)
    opened = _spy_record_reads(monkeypatch)
    shown = review.show(mstore, run, "diff")
    assert str(leaf) not in opened and proposals.record_digest(mstore, a) is None
    assert "no diff" in shown


@pytest.mark.skipif(sys.platform == "win32", reason="file symlinks need a privilege here")
def test_r18_a_symlinked_record_file_is_not_read(mstore, tmp_path):
    a, run = _two_changes(mstore)
    leaf = mstore._record_path(a)[1]
    outside = tmp_path / "outside.md"
    shutil.move(str(leaf), str(outside))
    os.symlink(outside, leaf)
    assert proposals.record_digest(mstore, a) is None
    assert "no diff" in review.show(mstore, run, "diff")
