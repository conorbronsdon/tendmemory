"""Every receipt read goes through one helper (issue 48).

A receipt is read only when it is a regular file reached through no link
(lstat on the leaf and on each parent under the store), and any payload
that does not parse, one nested past what the parser can hold included,
counts as "does not parse": it counts for nothing and is reported
(choice 66). Record writers check the record file with lstat before they
replace it."""
import os
import stat
import subprocess

import pytest

from tendmemory import erase as erase_mod
from tendmemory import export as export_mod
from tendmemory import migrate as migrate_mod
from tendmemory import restore as restore_mod
from tendmemory import scrub as scrub_mod
from tendmemory.store import Store, StoreError

from conftest import git, selected_input

DEPTH = 100000
NESTED = "[" * DEPTH + "]" * DEPTH


def _commit(store, rel, message):
    git(store.root, "add", "--", rel)
    git(store.root, "commit", "-qm", message)


def _plant(store, name, text):
    path = store.root / "receipts" / name
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _as_link(monkeypatch, *paths):
    """lstat reports these paths as symbolic links, on every platform."""
    keys = {os.path.normcase(os.path.abspath(os.fspath(p))) for p in paths}
    real = os.lstat

    def lstat(candidate, *args, **kwargs):
        if os.path.normcase(os.path.abspath(os.fspath(candidate))) in keys:
            return os.stat_result((stat.S_IFLNK, 0, 0, 0, 0, 0, 0, 0, 0, 0))
        return real(candidate, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)


def _head(store):
    return git(store.root, "rev-parse", "HEAD").strip()


# ---------------------------------------------------- nested payloads


def test_a_nested_receipt_in_a_kernel_commit_does_not_crash_opening_the_store(sstore):
    """_outside_scope, _receipt_kind and counted_receipts each parse it."""
    path = _plant(sstore, "000090-20261001T000000Z-renew.json", NESTED)
    _commit(sstore, "receipts/" + path.name, "tendmem renew: 1 records")
    store = Store(sstore.root, clock=sstore.clock)
    counted, problems = store.counted_receipts()
    assert path not in {p for p, _ in counted}
    assert path.name in problems


def test_a_nested_receipt_written_by_this_call_is_reported_not_raised(sstore):
    path = _plant(sstore, "000090-20261001T000000Z-renew.json", NESTED)
    with sstore._counting([path]):
        counted, problems = sstore.counted_receipts()
    assert path not in {p for p, _ in counted}
    assert path.name in problems


def test_a_nested_restore_receipt_holds_no_confirmation(sstore):
    _plant(sstore, "000090-20261001T000000Z-restore.json", NESTED)
    assert sstore._held_confirmations() == {}
    assert sstore.pending_restore_confirmations() == {}
    sstore.doctor()
    with pytest.raises(StoreError, match="no restored confirmation"):
        sstore.confirm_restored("0000000000000000000000000a", confirm_as_person=True)


def test_export_refuses_a_nested_receipt_instead_of_crashing(sstore):
    _plant(sstore, "000090-20261001T000000Z-renew.json", NESTED)
    with pytest.raises(export_mod.ExportError, match="not readable JSON"):
        export_mod.export_store(sstore)


def test_a_nested_receipt_is_not_a_config_receipt_for_restore(sstore):
    _plant(sstore, "000090-20261001T000000Z-config.json", NESTED)
    problems = restore_mod.destination_problems(sstore)
    assert any("receipts/ holds a non-config receipt" in p for p in problems)


def test_migrate_skips_a_nested_receipt_when_it_looks_for_a_run(sstore):
    _plant(sstore, "000090-20261001T000000Z-config.json", NESTED)
    assert migrate_mod._used(sstore, "some-run") is None


def test_erase_skips_a_nested_committed_receipt(sstore):
    path = _plant(sstore, "000090-20261001T000000Z-erase.json", NESTED)
    _commit(sstore, "receipts/" + path.name, "hand edit: a nested receipt")
    assert erase_mod._erase_receipts_at(sstore, _head(sstore)) == (set(), 0)


def test_erase_skips_a_nested_pending_receipt(sstore):
    _plant(sstore, "000090-20261001T000000Z-erase.json", NESTED)
    assert erase_mod._pending_receipt(sstore, "0000000000000000000000000a") is None


def test_scrub_skips_a_nested_restore_receipt(sstore):
    path = _plant(sstore, "000090-20261001T000000Z-restore.json", NESTED)
    scrub_mod._refuse_stranded_confirmations(sstore, set(), ["receipts/" + path.name])


def test_scrub_skips_a_nested_committed_receipt_naming_the_record(sstore):
    rid = sstore.capture(selected_input()).id
    path = _plant(sstore, "000090-20261001T000000Z-attest.json",
                  "[" * DEPTH + '"%s"' % rid + "]" * DEPTH)
    _commit(sstore, "receipts/" + path.name, "hand edit: a nested receipt")
    assert scrub_mod._record_receipts(sstore, [_head(sstore)], rid) == set()


def test_scrub_skips_a_committed_receipt_that_is_not_utf8_naming_the_record(sstore, monkeypatch):
    """git grep finds the id in the raw bytes; the read must not decode
    them as text before parse_receipt sees them. On Windows a text-mode
    read fails in subprocess's reader thread, so that is watched too."""
    import threading

    raised = []
    monkeypatch.setattr(threading, "excepthook", lambda args: raised.append(args.exc_type))
    rid = sstore.capture(selected_input()).id
    path = sstore.root / "receipts" / "000090-20261001T000000Z-attest.json"
    path.write_bytes(b'{"kind": "attest", "id": "' + rid.encode("ascii") + b'", "x": "\xff\xfe"}\n')
    _commit(sstore, "receipts/" + path.name, "hand edit: a receipt that is not UTF-8")
    assert scrub_mod._record_receipts(sstore, [_head(sstore)], rid) == set()
    assert raised == []


# ------------------------------------------------------- linked paths


def test_a_restore_receipt_lstat_says_is_a_link_holds_no_confirmation(sstore, monkeypatch):
    path = _plant(sstore, "000090-20261001T000000Z-restore.json",
                  '{"kind": "restore", "inert_confirmations": {"0000000000000000000000000a": {}}}\n')
    assert "0000000000000000000000000a" in sstore._held_confirmations()
    _as_link(monkeypatch, path)
    assert sstore._held_confirmations() == {}


def test_a_counted_receipt_lstat_says_is_a_link_does_not_count(sstore, monkeypatch):
    counted, _ = sstore.counted_receipts()
    path = counted[-1][0]
    _as_link(monkeypatch, path)
    counted, problems = sstore.counted_receipts()
    assert path not in {p for p, _ in counted}
    assert path.name in problems


def test_restore_does_not_read_a_config_receipt_lstat_says_is_a_link(sstore, monkeypatch):
    counted, _ = sstore.counted_receipts()
    path = counted[-1][0]
    assert restore_mod.destination_problems(sstore) == []
    _as_link(monkeypatch, path)
    assert any("non-config" in p for p in restore_mod.destination_problems(sstore))


def test_export_does_not_read_a_receipt_lstat_says_is_a_link(sstore, monkeypatch):
    path = _plant(sstore, "000090-20261001T000000Z-renew.json", '{"kind": "renew"}\n')
    export_mod.export_store(sstore)
    _as_link(monkeypatch, path)
    with pytest.raises(export_mod.ExportError, match="not readable JSON"):
        export_mod.export_store(sstore)


def test_migrate_does_not_read_a_receipt_lstat_says_is_a_link(sstore, monkeypatch):
    path = _plant(sstore, "000090-20261001T000000Z-config.json", '{"change": {"run": "some-run"}}\n')
    assert migrate_mod._used(sstore, "some-run")
    _as_link(monkeypatch, path)
    assert migrate_mod._used(sstore, "some-run") is None


def test_erase_does_not_read_a_pending_receipt_lstat_says_is_a_link(sstore, monkeypatch):
    rid = "0000000000000000000000000a"
    path = _plant(sstore, "000090-20261001T000000Z-erase.json", '{"kind": "erase", "id": "%s"}\n' % rid)
    assert erase_mod._pending_receipt(sstore, rid) is not None
    _as_link(monkeypatch, path)
    assert erase_mod._pending_receipt(sstore, rid) is None


def test_scrub_does_not_read_a_restore_receipt_lstat_says_is_a_link(sstore, monkeypatch):
    rid = sstore.capture(selected_input()).id
    path = _plant(sstore, "000090-20261001T000000Z-restore.json",
                  '{"kind": "restore", "inert_confirmations": {"%s": {}}}\n' % rid)
    # A second, plain restore receipt keeps the confirmation pending while
    # the first is masked, so only the scrub read of the masked one is tested.
    _plant(sstore, "000091-20261001T000000Z-restore.json",
           '{"kind": "restore", "inert_confirmations": {"%s": {}}}\n' % rid)
    # The record is here without a confirmation, so the receipt holds a pending one.
    assert rid in sstore.pending_restore_confirmations()
    with pytest.raises(StoreError, match="pending confirmation"):
        scrub_mod._refuse_stranded_confirmations(sstore, set(), ["receipts/" + path.name])
    _as_link(monkeypatch, path)
    assert rid in sstore.pending_restore_confirmations()
    scrub_mod._refuse_stranded_confirmations(sstore, set(), ["receipts/" + path.name])


def _commit_as_link(store, rel, text, message):
    """Commit rel with git mode 120000 (a symbolic link whose target is
    text), and leave a regular file with those bytes in the working tree,
    as a checkout with core.symlinks off does."""
    path = store.root / rel
    path.write_text(text, encoding="utf-8", newline="\n")
    oid = subprocess.run(["git", "hash-object", "-w", "--", rel], cwd=store.root, capture_output=True,
                         text=True, check=True).stdout.strip()
    git(store.root, "update-index", "--add", "--cacheinfo", "120000,%s,%s" % (oid, rel))
    git(store.root, "commit", "-qm", message)
    return path


def test_the_audit_does_not_count_a_receipt_committed_as_a_link(sstore):
    path = _commit_as_link(sstore, "receipts/000090-20261001T000000Z-renew.json",
                           '{"kind": "renew", "files": {}}', "tendmem renew: 0 records")
    store = Store(sstore.root, clock=sstore.clock)
    counted, problems = store.counted_receipts()
    assert path not in {p for p, _ in counted}
    assert "link" in problems[path.name]


def test_a_link_receipt_beside_a_regular_one_counts_for_nothing_alone(sstore):
    """_outside_scope reads only regular blobs: a link committed beside a
    valid receipt in one kernel commit is reported, and its neighbour still
    counts (issue #50)."""
    good = _plant(sstore, "000090-20261001T000000Z-renew.json", '{"kind": "renew", "files": {}}')
    git(sstore.root, "add", "--", "receipts/" + good.name)
    link = _commit_as_link(sstore, "receipts/000091-20261001T000000Z-renew.json",
                           '{"kind": "renew", "files": {}}', "tendmem renew: 0 records")
    store = Store(sstore.root, clock=sstore.clock)
    counted, problems = store.counted_receipts()
    names = {p.name for p, _ in counted}
    assert good.name in names and link.name not in names
    assert "link" in problems[link.name] and good.name not in problems


def test_erase_skips_an_erase_receipt_committed_as_a_link(sstore):
    rid = "0000000000000000000000000a"
    _commit_as_link(sstore, "receipts/000090-20261001T000000Z-erase.json",
                    '{"kind": "erase", "id": "%s", "cascade": []}' % rid, "hand edit: a linked receipt")
    assert erase_mod._erase_receipts_at(sstore, _head(sstore)) == (set(), 0)


# ------------------------------------------------------ sequence number


def test_restore_numbers_its_receipt_after_the_receipts_that_parse(sstore, monkeypatch):
    """restore takes its sequence number as every writer does."""
    from tendmemory.export import export_store

    from conftest import store_on

    source = sstore
    source.capture(selected_input())
    bundle = export_store(source)
    dest = store_on(source.root.parent / "dest", source.clock, source.root.parent.parent / "src")
    count = dest._parsed_receipt_count()
    _plant(dest, "%06d-20261001T000000Z-renew.json" % (count + 1), '{"by": "kernel", "files": {')
    monkeypatch.setattr(restore_mod, "destination_problems", lambda store: [])
    _allow_person(monkeypatch)
    restore_mod.restore(dest, bundle, confirm_as_person=True)
    names = sorted(p.name for p in (dest.root / "receipts").glob("*-restore.json"))
    assert len(names) == 1 and names[0].startswith("%06d-" % (count + 1))


def _allow_person(monkeypatch):
    from tendmemory import person

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.rsplit("Type ", 1)[1].split(" ", 1)[0])
    monkeypatch.setattr(person, "show", lambda text: None)


# ------------------------------------------------------ record writers


def test_confirm_restored_refuses_a_record_lstat_says_is_a_link(sstore, monkeypatch):
    rid = sstore.capture(selected_input()).id
    path = sstore.root / "records" / (rid + ".md")
    before = path.read_bytes()
    _plant(sstore, "000090-20261001T000000Z-restore.json",
           '{"kind": "restore", "inert_confirmations": {"%s": {}}}\n' % rid)
    _as_link(monkeypatch, path)
    _allow_person(monkeypatch)
    with pytest.raises(StoreError, match="link or not a regular file"):
        sstore.confirm_restored(rid, confirm_as_person=True)
    assert path.read_bytes() == before


def test_attest_refuses_a_record_lstat_says_is_a_link(sstore, monkeypatch):
    rid = sstore.capture(selected_input()).id
    path = sstore.root / "records" / (rid + ".md")
    before = path.read_bytes()
    _as_link(monkeypatch, path)
    _allow_person(monkeypatch)
    with pytest.raises(StoreError, match="link or not a regular file"):
        sstore.attest(rid, confirm_as_person=True)
    assert path.read_bytes() == before


def test_a_link_cannot_widen_a_sibling_receipts_scope(sstore, monkeypatch):
    rid = "0000000000000000000000000a"
    valid = "receipts/000090-20261001T000000Z-renew.json"
    (sstore.root / valid).write_text('{"kind":"renew","files":{}}', encoding="utf-8")
    outside = "records/" + rid + ".md"
    (sstore.root / outside).write_text("outside", encoding="utf-8")
    git(sstore.root, "add", valid, outside)
    link = _commit_as_link(sstore, "receipts/000091-20261001T000000Z-renew.json",
                           '{"kind":"renew","files":{"%s":"anything"}}' % outside, "tendmem renew: 0 records")
    oid = subprocess.check_output(["git", "hash-object", "--", str(link)], cwd=sstore.root, text=True).strip()
    original = sstore._blob_contents

    def regular_only(oids):
        assert oid not in oids
        return original(oids)

    monkeypatch.setattr(sstore, "_blob_contents", regular_only)
    audit = sstore._audit_receipts()
    assert "outside" in audit[valid][1]


def test_scrub_skips_a_link_receipt_in_history(sstore):
    rid = "0000000000000000000000000a"
    _commit_as_link(sstore, "receipts/000090-20261001T000000Z-attest.json",
                    '{"kind":"attest","id":"%s"}' % rid, "hand edit: linked receipt")
    assert scrub_mod._record_receipts(sstore, [_head(sstore)], rid) == set()
