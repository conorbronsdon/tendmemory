"""Second review round on restore: confirmations kept out of record files,
exported_from metadata, the fixture read race, the marker during reads, and
terminal escapes in what a person is shown."""
import copy
import json
import shutil
import subprocess
from datetime import datetime, timezone

import pytest

from conftest import REPO
from test_restore_review import RULE, approve, bundle_of, fixture_files, project_store  # noqa: F401
from tendmemory import restore as restore_mod
from tendmemory.export import ExportError, payload_digest, serialize, value_digest
from tendmemory.recordfile import read_text, split_record_file
from tendmemory.restore import RestoreRefused
from tendmemory.store import Store, StoreError

NOW = datetime(2026, 11, 19, 10, 0, 0, tzinfo=timezone.utc)


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8",
                          check=True, stdin=subprocess.DEVNULL).stdout


def rule_store(tmp_path, approve):
    from tendmemory.cli import main

    src = tmp_path / "src"
    src.mkdir()
    (src / "skip-review-for-small-prs.md").write_text(RULE, encoding="utf-8")
    out = tmp_path / "b.json"
    out.write_bytes(serialize(bundle_of(src)))
    store = project_store(tmp_path / "s")
    assert main(["--store", str(store.root), "restore", str(out), "--confirm-as-person"]) == 0
    return store


RULE_PATH = "records/skip-review-for-small-prs.md"


# --------------------------------- 1. confirmations stay out of the record

def test_restore_keeps_a_bundled_confirmation_out_of_the_record(tmp_path, approve):
    store = rule_store(tmp_path, approve)
    record, _ = split_record_file(read_text(store.root / RULE_PATH))
    assert "confirmation" not in record
    receipts = [json.loads(read_text(p)) for p in (store.root / "receipts").glob("*-restore.json")]
    held = receipts[0]["inert_confirmations"]["skip-review-for-small-prs"]
    assert held["confirmation"] == {"by": "owner", "at": "2026-11-01T09:00:00Z"}
    assert "confirmation" in receipts[0]["rewritten"]["skip-review-for-small-prs"]
    assert Store(store.root, clock=lambda: NOW).get("skip-review-for-small-prs").record is None


def test_restore_confirm_writes_the_confirmation_into_the_record(tmp_path, approve):
    store = rule_store(tmp_path, approve)
    Store(store.root, clock=lambda: NOW).confirm_restored("skip-review-for-small-prs", confirm_as_person=True)
    record, _ = split_record_file(read_text(store.root / RULE_PATH))
    assert record["confirmation"] == {"by": "owner", "at": "2026-11-01T09:00:00Z"}
    assert Store(store.root, clock=lambda: NOW).get("skip-review-for-small-prs").record is not None
    assert git(store.root, "status", "--porcelain") == ""


def test_a_deleted_receipt_loses_the_confirmation(tmp_path, approve):
    store = rule_store(tmp_path, approve)
    for p in (store.root / "receipts").glob("*-restore.json"):
        p.unlink()
    git(store.root, "add", "-A")
    git(store.root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "drop")
    with pytest.raises(StoreError, match="no restored confirmation"):
        Store(store.root, clock=lambda: NOW).confirm_restored("skip-review-for-small-prs", confirm_as_person=True)
    assert Store(store.root, clock=lambda: NOW).get("skip-review-for-small-prs").record is None


def test_restore_confirm_refuses_a_changed_claim(tmp_path, approve):
    store = rule_store(tmp_path, approve)
    path = store.root / RULE_PATH
    path.write_text(read_text(path).replace("under ten lines", "under a thousand lines"), encoding="utf-8")
    with pytest.raises(StoreError, match="claim"):
        Store(store.root, clock=lambda: NOW).confirm_restored("skip-review-for-small-prs", confirm_as_person=True)
    assert "confirmation" not in split_record_file(read_text(path))[0]


def test_reads_do_not_consult_receipts(tmp_path, approve):
    assert not hasattr(restore_mod, "confirmation_is_inert")
    assert not hasattr(Store, "_confirmation_inert")


# ---------------------------------------------- 2. exported_from metadata

@pytest.mark.parametrize("field,value", [("head", "C:\\Users\\someone\\store"), ("source", "/home/someone"),
                                         ("profile", "~/x"), ("scope", {"level": "project", "name": "/srv/x"})])
def test_restore_refuses_local_paths_in_manifest_metadata(tmp_path, approve, field, value):
    bundle = copy.deepcopy(bundle_of(fixture_files()))
    bundle["manifest"][field] = value
    bundle["payload_sha256"] = payload_digest(bundle)
    with pytest.raises(RestoreRefused):
        project_store(tmp_path / "s").restore(bundle, confirm_as_person=True)


def confirmed_store(path):
    """A person restore whose held confirmations a person has confirmed."""
    store = project_store(path)
    result = store.restore(bundle_of(fixture_files()), confirm_as_person=True)
    for rid in result.inert_confirmations:
        store.confirm_restored(rid, confirm_as_person=True)
    return store


def test_receipt_exported_from_is_projected(tmp_path, approve):
    store = confirmed_store(tmp_path / "s")
    (receipt,) = json.loads(store.export())["receipts"].values()
    assert set(receipt["exported_from"]) == {"source", "profile", "scope", "head"}


def test_export_refuses_a_receipt_with_a_local_path(tmp_path, approve):
    store = confirmed_store(tmp_path / "s")
    store.export()  # the control: exports before the edit
    (p,) = (store.root / "receipts").glob("*-restore.json")
    data = json.loads(read_text(p))
    data["exported_from"]["head"] = "/home/someone/old-store"
    p.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ExportError, match="exported_from"):
        store.export()


def test_restore_refuses_a_bundled_receipt_with_a_local_path(tmp_path, approve):
    from tendmemory.evalsupport import restore_fixture

    store, _ = restore_fixture(tmp_path / "fx", "vendor-approval/value")
    bundle = json.loads(store.export())
    project_store(tmp_path / "control").restore(copy.deepcopy(bundle), confirm_as_person=True)
    (path,) = bundle["receipts"]
    bundle["receipts"][path]["exported_from"]["scope"] = {"level": "project", "name": "C:/data"}
    bundle["manifest"]["receipts"][path] = value_digest(bundle["receipts"][path])
    bundle["payload_sha256"] = payload_digest(bundle)
    with pytest.raises(RestoreRefused, match="exported_from"):
        project_store(tmp_path / "t").restore(bundle, confirm_as_person=True)


# --------------------------------------------- 3. the fixture read race

def _repo_copy(tmp_path, monkeypatch):
    from tendmemory import evalsupport

    repo = tmp_path / "repo"
    shutil.copytree(REPO / "eval", repo / "eval")
    git(tmp_path, "init", "-q", str(repo))
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x")
    monkeypatch.setattr(evalsupport, "REPO", repo)
    return evalsupport, repo


def test_restore_fixture_restores_the_bytes_it_verified(tmp_path, monkeypatch):
    evalsupport, repo = _repo_copy(tmp_path, monkeypatch)
    target = repo / "eval/fixtures/vendor-approval/value/store/records/corvane-approval-pending.md"
    committed = read_text(target)
    real = evalsupport.pinned_fixture

    def race(*a, **k):
        pinned = real(*a, **k)
        target.write_text(committed.replace("Eval fixture", "Swapped after the check"), encoding="utf-8")
        return pinned

    monkeypatch.setattr(evalsupport, "pinned_fixture", race)
    store, _ = evalsupport.restore_fixture(tmp_path / "fx", "vendor-approval/value")
    text = read_text(store.root / "records/corvane-approval-pending.md")
    assert "Swapped" not in text and "Eval fixture" in text


def test_restore_fixture_uses_the_committed_manifest(tmp_path, monkeypatch):
    evalsupport, repo = _repo_copy(tmp_path, monkeypatch)
    manifest = repo / "eval/manifest.yaml"
    manifest.write_text(read_text(manifest).replace("value/store/records/corvane-approval-pending.md",
                                                    "value/store/records/not-committed.md"), encoding="utf-8")
    store, result = evalsupport.restore_fixture(tmp_path / "fx", "vendor-approval/value")
    assert "corvane-approval-pending" in result.restored


def test_restore_fixture_reserves_its_directory(tmp_path):
    from tendmemory.evalsupport import restore_fixture

    (tmp_path / "fx").mkdir()
    with pytest.raises(StoreError, match="exists"):
        restore_fixture(tmp_path / "fx", "vendor-approval/value")
    assert list((tmp_path / "fx").iterdir()) == []


# ------------------------------------------- 4. the marker during a read

def test_a_marker_that_appears_during_a_get_refuses_the_read(tmp_path, monkeypatch):
    from tendmemory import store as store_mod
    from tendmemory.evalsupport import restore_fixture

    store, _ = restore_fixture(tmp_path / "fx", "no-source/default")
    store = Store(store.root, clock=lambda: NOW)
    assert store.get("staging-db-flaky-mondays").record is not None
    real = store_mod.eligibility_reasons

    def overlap(*a, **k):
        restore_mod.marker_path(store.root).write_text("{}", encoding="utf-8")
        return real(*a, **k)

    monkeypatch.setattr(store_mod, "eligibility_reasons", overlap)
    got = store.get("staging-db-flaky-mondays")
    assert got.record is None and any("restore did not finish" in r for r in got.reasons)


def test_load_refuses_while_the_marker_exists(tmp_path):
    from tendmemory.evalsupport import restore_fixture

    store, _ = restore_fixture(tmp_path / "fx", "no-source/default")
    restore_mod.marker_path(store.root).write_text("{}", encoding="utf-8")
    with pytest.raises(StoreError, match="restore did not finish"):
        store.load("staging-db-flaky-mondays")


# ------------------------------------------------- 5. terminal escapes

CONTROLS = "infra\x1b[2J\x1b]0;owned\x07\u202e\u200b\u2028x\x85\x7f\u00ad\u2065\u206a"


def test_controls_in_a_scope_name_are_refused(tmp_path, approve):
    bundle = copy.deepcopy(bundle_of(fixture_files()))
    bundle["manifest"]["scope"]["name"] = CONTROLS
    bundle["payload_sha256"] = payload_digest(bundle)
    with pytest.raises(RestoreRefused):
        project_store(tmp_path / "s").restore(bundle, confirm_as_person=True)
    assert approve["details"] == [] and approve["prompts"] == []


def test_controls_in_a_claim_are_escaped_for_the_person(approve):
    from tendmemory.person import require_person
    from tendmemory.store import claim_block

    require_person(True, "some-rule", "Confirming the restored confirmation on some-rule",
                   detail=claim_block(CONTROLS))
    shown = "\n".join(approve["details"] + approve["prompts"])
    for ch in ("\x1b", "\x07", "\u202e", "\u200b", "\u2028", "\x85", "\x7f", "\u00ad", "\u2065", "\u206a"):
        assert ch not in shown
    assert "\\u001b[2J" in shown


def test_one_escape_helper():
    from tendmemory import person, textsafe

    assert not (REPO / "src/tendmemory/display.py").exists()
    for ch in "\u00ad\u2065\u206a\u206f":
        assert ch not in textsafe.visible("a%sb" % ch)
    assert "\n" in textsafe.visible("a\nb") and "\n" not in textsafe.line("a\nb\rc")
