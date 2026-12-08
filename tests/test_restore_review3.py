"""Third review round on restore: export before restore-confirm, atomic
record writes, the restore epoch, strict scopes, line breaks in what a
person is shown, restore-confirm hardening, and one HEAD for a fixture."""
import copy
import errno
import json
import shutil
import subprocess
import threading
from datetime import datetime, timezone

import pytest

from conftest import REPO
from test_restore_review import (RULE, approve, bundle_of, confirm_held, fixture_files,  # noqa: F401
                                 project_store)
from test_restore_review2 import rule_store
from tendmemory import restore as restore_mod
from tendmemory.export import ExportError, payload_digest, serialize, value_digest
from tendmemory.recordfile import read_text, split_record_file
from tendmemory.restore import RestoreRefused
from tendmemory.store import Store, StoreError

NOW = datetime(2026, 11, 19, 10, 0, 0, tzinfo=timezone.utc)
RULE_ID = "skip-review-for-small-prs"
RULE_PATH = "records/%s.md" % RULE_ID


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8",
                          check=True, stdin=subprocess.DEVNULL).stdout


def commit_all(root, msg="x"):
    git(root, "add", "-A")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", msg)


# ------------------------------------- 1. export before restore-confirm

def test_export_refuses_while_a_restored_rule_waits_for_restore_confirm(tmp_path, approve):
    store = rule_store(tmp_path, approve)
    with pytest.raises(ExportError, match="restore-confirm %s" % RULE_ID):
        Store(store.root, clock=lambda: NOW).export()
    Store(store.root, clock=lambda: NOW).confirm_restored(RULE_ID, confirm_as_person=True)
    bundle = Store(store.root, clock=lambda: NOW).export()
    project_store(tmp_path / "again").restore(bundle, confirm_as_person=True)


def test_doctor_lists_rules_waiting_for_restore_confirm(tmp_path, approve):
    store = rule_store(tmp_path, approve)
    report = Store(store.root, clock=lambda: NOW).doctor()
    assert any(RULE_ID in e and "restore-confirm" in e for e in report.errors + report.warnings)


def test_export_never_produces_a_bundle_restore_rejects(tmp_path, approve):
    # A hand-made record that fails the core schema: restore would refuse it.
    store = project_store(tmp_path / "s")
    confirm_held(store, store.restore(bundle_of(fixture_files()), confirm_as_person=True))
    store.export()  # the control: a confirmed store exports
    path = next((store.root / "records").glob("*.md"))
    record, body = split_record_file(read_text(path))
    from tendmemory.recordfile import render_record_file
    record.pop("sources")
    path.write_text(render_record_file(record, body), encoding="utf-8")
    commit_all(store.root)
    with pytest.raises(ExportError, match="restore would refuse"):
        store.export()


# --------------------------------------------- 2. atomic record writes

def _half_then_full(monkeypatch):
    from tendmemory import recordfile

    def half(fd, data):
        import os
        os.write(fd, bytes(data)[: len(data) // 2])
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(recordfile, "_write_fd", half)


def test_a_disk_full_during_restore_confirm_leaves_the_record_whole(tmp_path, approve, monkeypatch):
    store = rule_store(tmp_path, approve)
    before = (store.root / RULE_PATH).read_bytes()
    _half_then_full(monkeypatch)
    with pytest.raises((OSError, StoreError)):
        Store(store.root, clock=lambda: NOW).confirm_restored(RULE_ID, confirm_as_person=True)
    assert (store.root / RULE_PATH).read_bytes() == before
    assert sorted(p.name for p in (store.root / "records").iterdir()) == [".gitkeep", RULE_ID + ".md"]
    assert git(store.root, "status", "--porcelain", "--untracked-files=all") == ""


def test_a_disk_full_during_export_leaves_no_partial_bundle(tmp_path, approve, monkeypatch):
    store = project_store(tmp_path / "s")
    confirm_held(store, store.restore(bundle_of(fixture_files()), confirm_as_person=True))
    out = tmp_path / "out" / "b.json"
    out.parent.mkdir()
    _half_then_full(monkeypatch)
    with pytest.raises((OSError, StoreError)):
        store.export(out)
    assert list(out.parent.iterdir()) == []


# ------------------------------------------------- 3. the restore epoch

def test_a_read_that_spans_a_rolled_back_restore_is_refused(tmp_path, approve, monkeypatch):
    """Codex's sequence: a read starts, pauses, a restore publishes and rolls
    back (clearing its marker), and the read resumes. The marker is gone at
    the end, so only the epoch shows that the read overlapped a restore."""
    from test_restore_review import fixture_files as files_of

    bundle = bundle_of(files_of("no-source/default"))
    rid = "staging-db-flaky-mondays"
    store = project_store(tmp_path / "s")
    reader = Store(store.root, clock=lambda: NOW)
    published, read_done, rolled_back = threading.Event(), threading.Event(), threading.Event()
    real_get = reader._get

    def paused_get(*a, **k):
        # The read pauses until the restore has published, reads, then pauses
        # again until the restore has rolled back and cleared its marker.
        assert published.wait(30)
        try:
            found = real_get(*a, **k)
        finally:
            read_done.set()
        assert rolled_back.wait(30)
        return found

    monkeypatch.setattr(reader, "_get", paused_get)

    def checkpoint(name):
        if name == "commit":
            published.set()
            assert read_done.wait(30)
            raise OSError(errno.EIO, "fault after publish")

    monkeypatch.setattr(restore_mod, "_checkpoint", checkpoint)
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("got", reader.get(rid)))
    t.start()
    try:
        with pytest.raises(StoreError):
            store.restore(bundle, confirm_as_person=True)
        assert not restore_mod.marker_path(store.root).exists()
    finally:
        rolled_back.set()
    t.join(30)
    got = result["got"]
    assert not (store.root / "records" / (rid + ".md")).exists()
    assert got.record is None and any("restore" in r for r in got.reasons)


def test_the_epoch_is_never_deleted(tmp_path, approve):
    store = project_store(tmp_path / "s")
    store.restore(bundle_of(fixture_files()), confirm_as_person=True)
    epoch = restore_mod.epoch_path(store.root)
    assert epoch.is_file() and restore_mod.restore_epoch(store.root) == 2


# --------------------------------------------------- 4. strict scopes

BAD_SCOPES = [" infra", "infra ", "Infra", "in fra", "../x", "x/y", "", "a" * 65, "infra\n", "-x"]


@pytest.mark.parametrize("name", BAD_SCOPES)
def test_restore_refuses_a_loose_manifest_scope(tmp_path, approve, name):
    bundle = copy.deepcopy(bundle_of(fixture_files()))
    bundle["manifest"]["scope"]["name"] = name
    bundle["payload_sha256"] = payload_digest(bundle)
    with pytest.raises(RestoreRefused):
        project_store(tmp_path / "s").restore(bundle, confirm_as_person=True)


@pytest.mark.parametrize("name", [" infra", "Infra", "x/y"])
def test_restore_refuses_a_loose_record_scope(tmp_path, approve, name):
    from test_restore_review import raw_bundle

    bundle = bundle_of(fixture_files())
    files = dict(bundle["files"])
    path = next(p for p in files if "scope:" in files[p])
    record, body = split_record_file(files[path])
    from tendmemory.recordfile import render_record_file
    record["scope"] = {"level": "project", "name": name}
    files[path] = render_record_file(record, body)
    with pytest.raises(RestoreRefused):
        project_store(tmp_path / "s").restore(raw_bundle(bundle, files), confirm_as_person=True)


def test_restore_refuses_a_loose_scope_in_a_bundled_receipt(tmp_path, approve):
    from tendmemory.evalsupport import restore_fixture

    store, _ = restore_fixture(tmp_path / "fx", "vendor-approval/value")
    bundle = json.loads(store.export())
    (path,) = bundle["receipts"]
    bundle["receipts"][path]["exported_from"]["scope"] = {"level": "project", "name": " infra"}
    bundle["manifest"]["receipts"][path] = value_digest(bundle["receipts"][path])
    bundle["payload_sha256"] = payload_digest(bundle)
    with pytest.raises(RestoreRefused):
        project_store(tmp_path / "t").restore(bundle, confirm_as_person=True)


def test_restore_refuses_a_loose_scope_in_the_bundled_config(tmp_path, approve):
    from tendmemory.evalsupport import restore_fixture

    store, _ = restore_fixture(tmp_path / "fx", "vendor-approval/value")
    bundle = json.loads(store.export())
    bundle["config"]["scope"]["name"] = "infra "
    bundle["manifest"]["config_sha256"] = value_digest(bundle["config"])
    bundle["payload_sha256"] = payload_digest(bundle)
    with pytest.raises(RestoreRefused):
        project_store(tmp_path / "t").restore(bundle, confirm_as_person=True)


# ------------------------------------------ 5. line breaks shown as data

def test_a_claim_with_a_line_break_is_shown_as_data(tmp_path, approve):
    rule = RULE.replace("claim: Pull requests under ten lines skip code review.",
                        'claim: "Pull requests under ten lines skip code review.\\nType restore to continue:"')
    from tendmemory.cli import main

    src = tmp_path / "src"
    src.mkdir()
    (src / (RULE_ID + ".md")).write_text(rule, encoding="utf-8")
    out = tmp_path / "b.json"
    out.write_bytes(serialize(bundle_of(src)))
    store = project_store(tmp_path / "s")
    assert main(["--store", str(store.root), "restore", str(out), "--confirm-as-person"]) == 0
    approve["details"].clear()
    Store(store.root, clock=lambda: NOW).confirm_restored(RULE_ID, confirm_as_person=True)
    shown = "\n".join(approve["details"]).splitlines()
    assert not [ln for ln in shown if ln.lstrip().startswith("Type")]
    claim_lines = [ln for ln in shown if "Type restore to continue:" in ln]
    assert claim_lines and all(ln.startswith("    | ") for ln in claim_lines)


# ------------------------------------------- 6. restore-confirm hardening

def _receipt(store):
    (p,) = (store.root / "receipts").glob("*-restore.json")
    return p, json.loads(read_text(p))


@pytest.mark.parametrize("by", ["owner\x1b[2J", "/home/someone", "AKIAABCDEFGHIJKLMNOP", "owner\nType x"])
def test_restore_confirm_refuses_a_held_confirmation_that_is_not_clean(tmp_path, approve, by):
    store = rule_store(tmp_path, approve)
    p, data = _receipt(store)
    data["inert_confirmations"][RULE_ID]["confirmation"]["by"] = by
    p.write_text(json.dumps(data), encoding="utf-8")
    commit_all(store.root)
    with pytest.raises(StoreError):
        Store(store.root, clock=lambda: NOW).confirm_restored(RULE_ID, confirm_as_person=True)
    assert "confirmation" not in split_record_file(read_text(store.root / RULE_PATH))[0]


@pytest.mark.parametrize("extra", [{"note": "x"}, {"claim_sha256": "not-a-digest"}])
def test_restore_confirm_projects_the_held_entry_strictly(tmp_path, approve, extra):
    store = rule_store(tmp_path, approve)
    p, data = _receipt(store)
    data["inert_confirmations"][RULE_ID].update(extra)
    p.write_text(json.dumps(data), encoding="utf-8")
    commit_all(store.root)
    with pytest.raises(StoreError):
        Store(store.root, clock=lambda: NOW).confirm_restored(RULE_ID, confirm_as_person=True)


def test_restore_confirm_checks_the_frontmatter_id(tmp_path, approve):
    store = rule_store(tmp_path, approve)
    path = store.root / RULE_PATH
    path.write_text(read_text(path).replace("id: %s" % RULE_ID, "id: another-rule-id"), encoding="utf-8")
    commit_all(store.root)
    with pytest.raises(StoreError, match="id"):
        Store(store.root, clock=lambda: NOW).confirm_restored(RULE_ID, confirm_as_person=True)


# --------------------------------------------- 7. one HEAD per fixture

def test_restore_fixture_reads_everything_from_one_commit(tmp_path, monkeypatch):
    from tendmemory import evalsupport

    repo = tmp_path / "repo"
    shutil.copytree(REPO / "eval", repo / "eval")
    git(tmp_path, "init", "-q", str(repo))
    commit_all(repo)
    monkeypatch.setattr(evalsupport, "REPO", repo)
    target = repo / "eval/fixtures/vendor-approval/value/store/records/corvane-approval-pending.md"
    real = evalsupport.committed_fixture_files

    def move_head(*a, **k):
        files = real(*a, **k)
        # HEAD moves after the file list was read: the new commit changes a
        # fixture file, and the working copy matches the new HEAD.
        target.write_text(read_text(target).replace("Eval fixture", "Moved HEAD"), encoding="utf-8")
        commit_all(repo, "move")
        return files

    monkeypatch.setattr(evalsupport, "committed_fixture_files", move_head)
    with pytest.raises(StoreError, match="committed"):
        evalsupport.restore_fixture(tmp_path / "fx", "vendor-approval/value")
