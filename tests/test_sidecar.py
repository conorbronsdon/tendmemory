"""The sensitive-sidecar module: keys, the encrypted entry, the stub split
(MODULES section 7). Every test here runs with no OS keyring: the autouse
fixture in conftest.py points the key store at a temporary key directory,
which is the documented fallback (ROADMAP v1.0: tests 6 and 7 with no keyring).
"""
import json
import os
import subprocess

import pytest

from tendmemory import sidecar
from tendmemory.schema import record_errors, sidecar_errors
from tendmemory.store import CaptureInput, SourceInput, StoreError

from conftest import basic_input


def sensitive_input(**over):
    data = dict(
        claim="The owner's on-call phone number is 555-0100.",
        subject="owner/contact/on-call-phone",
        sources=[SourceInput(ref="session:2026-12-07-a/turn-3",
                             quote="My on-call number is 555-0100. Mark that sensitive.")],
        invalidated_if=[{"kind": "event", "detail": "The owner gives a different number."}],
        entities=["on-call phone"],
        body="Why: the number may change hands.",
        sensitive=True,
    )
    data.update(over)
    return CaptureInput(**data)


# ------------------------------------------------------------------ keys


def test_key_directory_is_the_fallback_without_a_keyring(monkeypatch, tmp_path):
    monkeypatch.delenv("TENDMEM_KEYS", raising=False)
    monkeypatch.setattr(sidecar, "_import_keyring", lambda: None)
    keys = sidecar.key_store(tmp_path / "store")
    assert keys.primary.name == "key directory"
    assert all(b.name == "key directory" for b in keys.backends)


def test_a_keyring_with_no_usable_backend_is_not_used(monkeypatch, tmp_path):
    class Fail:
        priority = 0

    class FakeKeyring:
        @staticmethod
        def get_keyring():
            return Fail()

    monkeypatch.delenv("TENDMEM_KEYS", raising=False)
    monkeypatch.setattr(sidecar, "_import_keyring", lambda: FakeKeyring)
    assert sidecar.key_store(tmp_path / "store").primary.name == "key directory"


def test_asking_for_a_keyring_that_is_not_there_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv("TENDMEM_KEYS", "keyring")
    monkeypatch.setattr(sidecar, "_import_keyring", lambda: None)
    with pytest.raises(sidecar.SidecarError):
        sidecar.key_store(tmp_path / "store")


def test_a_key_directory_inside_the_store_is_refused(monkeypatch, tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    monkeypatch.setenv("TENDMEM_KEY_DIR", str(store / "keys"))
    with pytest.raises(sidecar.SidecarError, match="outside the store"):
        sidecar.key_store(store)


def test_dir_keys_create_read_destroy(tmp_path):
    keys = sidecar.DirKeys(tmp_path / "keys")
    key = keys.create("rec-s-abcdefghij12")
    assert len(key) == 32 and keys.get("rec-s-abcdefghij12") == key
    with pytest.raises(sidecar.SidecarError):
        keys.create("rec-s-abcdefghij12")  # never overwritten
    assert keys.destroy("rec-s-abcdefghij12") is True
    assert keys.get("rec-s-abcdefghij12") is None
    assert keys.destroy("rec-s-abcdefghij12") is False
    assert not list((tmp_path / "keys").iterdir())


def test_a_key_id_that_is_not_a_plain_name_is_refused(tmp_path):
    keys = sidecar.DirKeys(tmp_path / "keys")
    for bad in ("../x", "a/b", "", "a b"):
        with pytest.raises(sidecar.SidecarError):
            keys.create(bad)


# ---------------------------------------------------------------- crypto


def test_entry_round_trip_and_binding_to_the_id():
    key = os.urandom(32)
    entry = {"schema_version": 1, "id": "s-abcdefghij12", "subject": "a/b", "claim": "x",
             "sources": [{"ref": "session:a"}]}
    blob = sidecar.encrypt(key, "s-abcdefghij12", entry)
    assert b"session:a" not in blob and b"a/b" not in blob
    assert sidecar.decrypt(key, "s-abcdefghij12", blob) == entry
    with pytest.raises(sidecar.SidecarError):
        sidecar.decrypt(key, "s-otherotherot", blob)  # the id is authenticated data
    with pytest.raises(sidecar.SidecarError):
        sidecar.decrypt(os.urandom(32), "s-abcdefghij12", blob)
    tampered = blob[:-1] + bytes([blob[-1] ^ 1])
    with pytest.raises(sidecar.SidecarError):
        sidecar.decrypt(key, "s-abcdefghij12", tampered)


def test_keyed_digest_is_keyed_and_normalized():
    key = os.urandom(32)
    a = sidecar.keyed_digest(key, "The number is 555-0100.")
    assert a.startswith("hmac-sha256:") and len(a) == len("hmac-sha256:") + 64
    assert sidecar.keyed_digest(key, "  the NUMBER is   555-0100. ") == a
    assert sidecar.keyed_digest(os.urandom(32), "The number is 555-0100.") != a
    # The plain digest of the claim is not what is written.
    import hashlib
    assert hashlib.sha256(b"The number is 555-0100.").hexdigest() not in a


# ------------------------------------------------------------ split, merge


def test_split_leaves_no_text_on_the_stub(standard):
    record = {
        "schema_version": 1, "id": "s-abcdefghij12", "type": "semantic", "mode": "value",
        "subject": "owner/contact/phone", "claim": "The number is 555-0100.", "stance": "asserted",
        "scope": {"level": "private", "name": "owner"}, "status": "active",
        "valid_from": "2026-12-07", "recorded_at": "2026-12-07T12:00:00Z",
        "sources": [{"ref": "session:a/turn-1", "quote": "555-0100", "sha256": "0" * 64,
                     "authority": "agent_report", "observed_at": "2026-12-07T12:00:00Z"}],
        "authority": "agent_report",
        "invalidated_if": [{"kind": "event", "detail": "It changes."},
                           {"kind": "date_reached", "date": "2027-12-07"}],
        "review": {"volatility": "slow", "consequence": "low", "next_review": "2027-03-07"},
        "entities": ["phone"], "created_by": {"runtime": "test-runtime", "principal": "owner"},
    }
    key = os.urandom(32)
    stub, entry = sidecar.split(record, "Body text.", key)
    assert not sidecar_errors(entry), sidecar_errors(entry)
    assert not record_errors(stub, "standard"), record_errors(stub, "standard")
    dumped = json.dumps(stub)
    for text in ("555-0100", "session:a", "owner/contact", "It changes", "phone\"", "Body"):
        assert text not in dumped
    assert stub["sidecar"]["digest"] == sidecar.keyed_digest(key, record["claim"])
    assert stub["sidecar"]["key_id"] == "rec-s-abcdefghij12"
    merged = sidecar.merge(stub, entry)
    assert merged["claim"] == record["claim"] and merged["subject"] == record["subject"]
    assert merged["sources"][0]["ref"] == "session:a/turn-1"
    assert merged["invalidated_if"][0]["detail"] == "It changes."
    assert "detail" not in merged["invalidated_if"][1]


def test_personal_data_shapes():
    assert sidecar.personal_data_shapes("Mail ana@example.com today") == ["email address"]
    assert sidecar.personal_data_shapes("Call +1 (360) 555-0100") == ["phone number"]
    assert sidecar.personal_data_shapes("call 555-0100 for incidents") == ["phone number"]
    for clean in ("Released on 2026-12-07.", "Run make test-fast.", "Issue #1234 and PR 5678",
                  "version 1.2.3", "port 8080", "sha 0123456789abcdef"):
        assert sidecar.personal_data_shapes(clean) == [], clean
