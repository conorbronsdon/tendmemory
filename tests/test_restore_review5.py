"""Fifth review round on restore: a person recovers a kept marker safely
(restore-recover), and a confirming principal is checked by the core schema
plus the content scans, the same way at export, restore and restore-confirm."""
import copy
import errno
import subprocess
import threading

import pytest

from conftest import REPO
from test_export_restore import SCOPE, fixture_tool, raw_bundle, store_records
from test_export_restore import project_store as infra_store
from test_restore_review import approve, bundle_of, confirm_held, fixture_files, project_store  # noqa: F401
from tendmemory import restore as restore_mod
from tendmemory.export import claim_digest
from tendmemory.person import PersonRequired
from tendmemory.restore import RestoreRefused, read_bundle
from tendmemory.store import Store, StoreError, held_confirmation_problems

RID = "staging-db-flaky-mondays"


def head(root):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True,
                          check=True, stdin=subprocess.DEVNULL).stdout.strip()


def record_files(store):
    return [p for d in ("records", "review", "history") for p in (store.root / d).glob("*.md")]


def restore_receipts(store):
    return [p for p in (store.root / "receipts").iterdir() if p.name.endswith("-restore.json")]


def killed_after_commit(store, monkeypatch):
    """A restore whose process dies after its commit lands: nothing is rolled
    back and the marker stays."""
    def checkpoint(name):
        if name == "committed":
            raise OSError(errno.EIO, "killed")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(restore_mod, "_checkpoint", checkpoint)
        mp.setattr(restore_mod, "_roll_back", lambda *a, **k: False)
        with pytest.raises(StoreError):
            store.restore(bundle_of(fixture_files("no-source/default")), confirm_as_person=True)


# ------------------------------------------------- 1. restore-recover

def test_recover_after_both_epoch_writes_fail(tmp_path, approve, monkeypatch):
    """Both epoch writes at the end fail, so the marker stays. A read began
    after the first epoch move and read the published record. I/O recovers,
    a person runs restore-recover, and the read, which ends after it, is
    refused. The store is then empty and readable, and a restore works."""
    store = project_store(tmp_path / "s")
    before = head(store.root)
    reader = Store(store.root, clock=store.clock)
    began, published, read_done, release = (threading.Event() for _ in range(4))
    real_get, real_bump = reader._get, restore_mod.bump_epoch
    result, bumps = {}, []

    def paused_get(*a, **k):
        began.set()
        assert published.wait(30)
        try:
            return real_get(*a, **k)
        finally:
            read_done.set()
            assert release.wait(30)

    mp = pytest.MonkeyPatch()
    mp.setattr(reader, "_get", paused_get)
    t = threading.Thread(target=lambda: result.setdefault("got", reader.get(RID)))
    failing = {"on": True}

    def bump(root):
        bumps.append(1)
        if len(bumps) == 1:
            real_bump(root)
            t.start()
            assert began.wait(30)
            return
        if failing["on"]:
            raise OSError(errno.ENOSPC, "No space left on device")
        real_bump(root)

    def checkpoint(name):
        if name == "committed":
            published.set()
            assert read_done.wait(30)

    mp.setattr(restore_mod, "bump_epoch", bump)
    mp.setattr(restore_mod, "_checkpoint", checkpoint)
    try:
        with pytest.raises(StoreError, match="marker stays"):
            store.restore(bundle_of(fixture_files("no-source/default")), confirm_as_person=True)
        assert restore_mod.marker_path(store.root).exists()
        failing["on"] = False  # the disk has room again
        store.restore_recover(confirm_as_person=True)
    finally:
        release.set()
        published.set()
        if t.is_alive():
            t.join(30)
    got = result["got"]
    assert got.record is None and any("restore" in r for r in got.reasons)
    mp.undo()
    assert not restore_mod.marker_path(store.root).exists()
    assert head(store.root) == before
    assert record_files(store) == [] and restore_receipts(store) == []
    fresh = Store(store.root, clock=store.clock)
    assert fresh.lint().errors == []
    assert any("no record" in r for r in fresh.get(RID).reasons)
    assert fresh.restore(bundle_of(fixture_files("no-source/default")), confirm_as_person=True).restored


def test_recover_resets_a_landed_commit_and_removes_what_restore_created(tmp_path, approve, monkeypatch):
    store = project_store(tmp_path / "s")
    before = head(store.root)
    epoch = restore_mod.restore_epoch(store.root)
    killed_after_commit(store, monkeypatch)
    assert head(store.root) != before and record_files(store)
    assert restore_mod.marker_path(store.root).exists()
    store.restore_recover(confirm_as_person=True)
    assert head(store.root) == before
    assert record_files(store) == [] and restore_receipts(store) == []
    assert restore_mod.restore_epoch(store.root) > epoch + 1
    assert not restore_mod.marker_path(store.root).exists()
    status = subprocess.run(["git", "status", "--porcelain"], cwd=store.root, capture_output=True, text=True,
                            check=True, stdin=subprocess.DEVNULL).stdout
    assert status == ""
    assert store.restore(bundle_of(fixture_files("no-source/default")), confirm_as_person=True).restored


def test_recover_refuses_a_file_changed_since_it_was_published(tmp_path, approve, monkeypatch):
    store = project_store(tmp_path / "s")
    killed_after_commit(store, monkeypatch)
    landed = head(store.root)
    path = store.root / "records" / (RID + ".md")
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(StoreError, match=RID) as exc:
        store.restore_recover(confirm_as_person=True)
    assert "marker stays" in str(exc.value)
    assert restore_mod.marker_path(store.root).exists()
    assert head(store.root) == landed and path.exists()


def test_recover_keeps_the_marker_when_its_epoch_write_fails(tmp_path, approve, monkeypatch):
    store = project_store(tmp_path / "s")
    killed_after_commit(store, monkeypatch)

    def bump(root):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(restore_mod, "bump_epoch", bump)
    with pytest.raises(StoreError, match="epoch") as exc:
        store.restore_recover(confirm_as_person=True)
    assert "marker stays" in str(exc.value)
    assert restore_mod.marker_path(store.root).exists()


def test_recover_needs_a_person(tmp_path, approve, monkeypatch):
    store = project_store(tmp_path / "s")
    killed_after_commit(store, monkeypatch)
    landed = head(store.root)
    with pytest.raises(PersonRequired):
        store.restore_recover(confirm_as_person=False)
    assert restore_mod.marker_path(store.root).exists() and head(store.root) == landed


def test_recover_with_no_marker_changes_nothing(tmp_path, approve):
    store = project_store(tmp_path / "s")
    with pytest.raises(StoreError, match="no unfinished restore"):
        store.restore_recover(confirm_as_person=True)


def test_doctor_and_reads_name_restore_recover(tmp_path, approve, monkeypatch):
    store = project_store(tmp_path / "s")
    killed_after_commit(store, monkeypatch)
    errors = Store(store.root, clock=store.clock).doctor().errors
    assert any("tendmem restore-recover --confirm-as-person" in e for e in errors)
    assert not any("by hand" in e for e in errors)


def test_restore_recover_on_the_command_line(tmp_path, approve, monkeypatch):
    from tendmemory.cli import main

    store = project_store(tmp_path / "s")
    killed_after_commit(store, monkeypatch)
    assert main(["--store", str(store.root), "restore-recover", "--confirm-as-person"]) == 0
    assert not restore_mod.marker_path(store.root).exists() and record_files(store) == []


# ------------------------------------- 2. one rule for a confirming principal

CFR = "records/cross-family-code-review.md"
BILLING = "records/billing-event-sourcing-declined.md"


def examples_bundle():
    return fixture_tool.fixture_bundle(REPO / "examples", scope=SCOPE)


def test_an_alice_confirmed_rule_round_trips(tmp_path, approve):
    src = examples_bundle()
    files = dict(src["files"])
    assert "  by: owner\n" in files[CFR]
    files[CFR] = files[CFR].replace("  by: owner\n", "  by: Alice\n")
    a = infra_store(tmp_path / "a")
    confirm_held(a, a.restore(raw_bundle(src, files), confirm_as_person=True))
    assert store_records(a)[CFR][0]["confirmation"]["by"] == "Alice"
    exported = a.export()
    b = infra_store(tmp_path / "b", clock=a.clock)
    confirm_held(b, b.restore(exported, confirm_as_person=True))
    before, after = store_records(a), store_records(b)
    assert before.keys() == after.keys()
    for path in before:
        old, new = copy.deepcopy(before[path]), copy.deepcopy(after[path])
        old[0].get("review", {}).pop("last_verified", None)
        new[0].get("review", {}).pop("last_verified", None)
        assert old == new, path
    assert after[CFR][0]["confirmation"]["by"] == "Alice"


def with_confirmation(bundle, by=None, at=None):
    files = dict(bundle["files"])
    text = files[BILLING]
    if by is not None:
        text = text.replace("  by: platform-team-approver\n", "  by: %s\n" % by)
    if at is not None:
        text = text.replace('  at: "2026-07-23T09:15:00Z"\n', "  at: %s\n" % at)
    files[BILLING] = text
    return raw_bundle(bundle, files)


Z = '"2026-07-23T09:15:00Z"'
# The core schema's rule for a confirming principal on a record that is not
# sensitive: a non-empty string. The scans then refuse credentials, local
# paths and controls. The scope pattern does not apply.
GRID = {
    "platform-team-approver": True, "Alice": True, "owner": True, "a.b_c-d": True, "-x": True,
    "x" * 64: True, "x" * 65: True, "'a b'": True, "Ada Lovelace": True,
    "AKIAIOSFODNN7EXAMPLE": False, "'/home/a'": False, "'C:/Users/a'": False, '"a\\x1b[2Jb"': False,
    '"a\\nb"': False, "''": False,
}


@pytest.mark.parametrize("by", sorted(GRID))
@pytest.mark.parametrize("at", [Z, '"2026-07-23T09:15:00+00:00"', '"2026-07-23"'])
def test_planning_accepts_exactly_the_schema_rule_plus_the_scans(tmp_path, by, at):
    config = infra_store(tmp_path / "s").config
    try:
        bundle = read_bundle(with_confirmation(examples_bundle(), by=by, at=at))
        planned = restore_mod.plan(bundle, config, "2026-11-19T10:00:00Z")
    except RestoreRefused:
        planned = None
    assert (planned is not None) == (GRID[by] and at == Z), (by, at)
    for p in planned or []:
        if "confirmation" in p.record:
            entry = {"confirmation": p.record["confirmation"], "claim_sha256": claim_digest(p.record.get("claim"))}
            assert held_confirmation_problems(entry) == [], (p.id, by, at)
