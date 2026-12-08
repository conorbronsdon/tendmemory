"""The OS keyring backend, through a fake `keyring` module held in memory.
CI has no keyring; these tests cover the code path a desktop takes by
default. A keyring that fails must never read as a destroyed key."""
import pytest

from tendmemory import sidecar
from tendmemory.store import StoreError

from conftest import git
from test_erase import person  # noqa: F401 - fixture
from test_store_sensitive import CLAIM, sensitive_input


class FakeBackend:
    priority = 5


class FakeKeyring:
    def __init__(self):
        self.store = {}
        self.broken = False
        self.deletes = True

    def get_keyring(self):
        return FakeBackend()

    def get_password(self, service, name):
        if self.broken:
            raise RuntimeError("locked")
        return self.store.get((service, name))

    def set_password(self, service, name, value):
        if self.broken:
            raise RuntimeError("locked")
        self.store[(service, name)] = value

    def delete_password(self, service, name):
        if self.broken:
            raise RuntimeError("locked")
        if self.deletes:
            del self.store[(service, name)]


@pytest.fixture
def ring(monkeypatch):
    fake = FakeKeyring()
    monkeypatch.setattr(sidecar, "_import_keyring", lambda: fake)
    monkeypatch.setenv("TENDMEM_KEYS", "auto")
    return fake


def key_dir_files():
    import os
    from pathlib import Path

    d = Path(os.environ["TENDMEM_KEY_DIR"])
    return sorted(p.name for p in d.glob("*")) if d.exists() else []


def test_auto_picks_a_usable_keyring_and_round_trips_a_key(ring, tmp_path):
    keys = sidecar.key_store(tmp_path / "store")
    assert isinstance(keys.primary, sidecar.KeyringKeys)
    key = keys.create("rec-s-abcdefghij12")
    assert keys.get("rec-s-abcdefghij12") == key
    assert ("tendmemory", "rec-s-abcdefghij12") in ring.store
    assert key_dir_files() == []
    assert keys.destroy("rec-s-abcdefghij12") is True
    assert ring.store == {} and keys.get("rec-s-abcdefghij12") is None


def test_capture_read_and_erase_through_the_keyring(standard, ring, person):
    rid = standard.capture(sensitive_input()).id
    assert ("tendmemory", "rec-" + rid) in ring.store and key_dir_files() == []
    assert standard.get(rid).record["claim"] == CLAIM
    standard.erase(rid, confirm_as_person=True)
    assert ring.store == {}
    assert not (standard.root / ".sidecar" / (rid + ".enc")).exists()


def test_a_failing_keyring_reads_as_not_available_but_stops_an_erase(standard, ring, person):
    rid = standard.capture(sensitive_input()).id
    head = git(standard.root, "rev-parse", "HEAD")
    ring.broken = True
    assert standard.get(rid).record is None  # a read fails soft
    with pytest.raises(StoreError, match="keyring could not be read"):
        standard.erase(rid, confirm_as_person=True)
    # Nothing destroyed, nothing committed.
    assert (standard.root / ".sidecar" / (rid + ".enc")).exists()
    assert ("tendmemory", "rec-" + rid) in ring.store
    assert git(standard.root, "rev-parse", "HEAD") == head
    ring.broken = False
    assert standard.get(rid).record["claim"] == CLAIM


def test_a_keyring_that_keeps_a_deleted_key_fails_the_erase(standard, ring, person):
    rid = standard.capture(sensitive_input()).id
    head = git(standard.root, "rev-parse", "HEAD")
    ring.deletes = False
    with pytest.raises(StoreError, match="still present"):
        standard.erase(rid, confirm_as_person=True)
    assert git(standard.root, "rev-parse", "HEAD") == head


def test_keys_destroy_checks_the_key_is_gone(ring, tmp_path):
    keys = sidecar.key_store(tmp_path / "store")
    keys.create("rec-s-abcdefghij12")
    ring.deletes = False
    with pytest.raises(sidecar.SidecarError, match="still present"):
        keys.destroy("rec-s-abcdefghij12")
