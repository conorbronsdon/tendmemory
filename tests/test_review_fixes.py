"""Regression tests for the eight findings of the first adversarial review of
slice A. Each test failed before its fix."""
from datetime import timedelta
import subprocess

import pytest

from tendmemory import person
from tendmemory.cli import main
from tendmemory.recordfile import render_record_file
from tendmemory.store import (
    CaptureRejected, CredentialRejected, SourceInput, Store, StoreError,
)

from conftest import basic_input, git_log, make_store


def _hand_write(store, rid, record, body=""):
    path = store.root / "records" / (rid + ".md")
    path.write_text(render_record_file(record, body), encoding="utf-8", newline="\n")
    return path


# 1. Config is re-read under the lock --------------------------------------


def test_f1_stale_instance_capture_follows_fresh_writers_setting(standard):
    fresh, stale = Store(standard.root), Store(standard.root)
    assert fresh.config_change("writers", "several")["status"] == "applied"
    result = stale.capture(basic_input())
    assert result.inbox
    assert list((standard.root / "records").glob("*.md")) == []


def test_f1_stale_instance_cannot_loosen_without_a_request(standard):
    fresh, stale = Store(standard.root), Store(standard.root)
    fresh.config_change("writers", "several")
    result = stale.config_change("writers", "one")
    assert result["status"] == "pending"
    assert Store(standard.root).config["writers"] == "several"


# 2. Source classes are recomputed at read time ----------------------------


def test_f2_unstamped_url_source_reads_as_untrusted(minimal):
    base = {"subject": "vendor/x/limit", "claim": "A page says 60 per minute.", "mode": "value",
            "status": "active", "sources": [{"ref": "https://example.com/x"}],
            "review": {"next_review": "2027-01-31"}}
    _hand_write(minimal, "asserted-web", dict(base, id="asserted-web"))
    got = minimal.get("asserted-web")
    assert got.record is None
    assert any("asserted-web" in e for e in minimal.lint().errors)
    _hand_write(minimal, "reported-web", dict(base, id="reported-web", subject="vendor/x/other",
                                              stance="reported"))
    got = minimal.get("reported-web")
    assert got.record is not None and got.authority == "untrusted"


def test_f2_parents_are_classified_at_read_time(minimal):
    _hand_write(minimal, "web-parent", {
        "id": "web-parent", "subject": "vendor/x/a", "claim": "A page said so.", "mode": "value",
        "status": "active", "stance": "reported", "sources": [{"ref": "https://example.com/p"}],
        "review": {"next_review": "2027-01-31"}})
    _hand_write(minimal, "web-child", {
        "id": "web-child", "subject": "vendor/x/b", "claim": "Derived.", "mode": "value",
        "status": "active", "sources": [{"ref": "own-notes"}], "derived_from": ["web-parent"],
        "authority": "agent_report", "review": {"next_review": "2027-01-31"}})
    got = minimal.get("web-child")
    assert got.record is None
    assert any("web-child" in e and "higher than the recomputed" in e for e in minimal.lint().errors)


# 3. No receipt means an unapproved configuration ---------------------------


def test_f3_missing_receipts_mean_unapproved_config(standard):
    for p in (standard.root / "receipts").glob("*.json"):
        p.unlink()
    cfg_path = standard.root / "config.yaml"
    cfg_path.write_text(cfg_path.read_text(encoding="utf-8").replace("mode: propose", "mode: active_labeled"),
                        encoding="utf-8", newline="\n")
    store = Store(standard.root)
    assert store.config_warning
    assert store.config["import"]["mode"] == "propose"
    assert store.config["profile"] == "strict"
    assert store.config["writers"] == "several"
    assert any("receipt" in e for e in store.doctor().errors)
    with pytest.raises(StoreError):
        store.capture(basic_input())


def test_f3_person_can_approve_an_unreceipted_config(standard, clock, monkeypatch):
    for p in (standard.root / "receipts").glob("*.json"):
        p.unlink()
    # A receipt written in the same second as init would take the deleted
    # receipt's name, which git history shows as an edited receipt.
    clock.state["now"] += timedelta(minutes=1)
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: "accept")
    Store(standard.root).accept_hand_edit(confirm_as_person=True)
    store = Store(standard.root)
    assert store.config_warning is None and store.config["profile"] == "standard"


# 4. Git cannot be pointed at another repository ----------------------------


def test_f4_git_environment_cannot_redirect_commits(standard, tmp_path, monkeypatch):
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_INDEX_FILE", str(other / ".git" / "index"))
    result = standard.capture(basic_input())
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(k)
    assert "tendmem capture: %s" % result.id in git_log(standard)
    other_log = subprocess.run(["git", "log", "--oneline"], cwd=other, capture_output=True, text=True)
    assert other_log.stdout == ""


# 5. A rejected locator is never echoed -------------------------------------


def test_f5_credential_in_a_locator_is_not_echoed(standard, capsys):
    secret = "hunter2" + "secretpw"
    ref = "https://user:" + secret + "@db.example.com/a/../b"
    with pytest.raises(CredentialRejected) as exc:
        standard.capture(basic_input(sources=[SourceInput(ref=ref)]))
    assert secret not in str(exc.value)
    rc = main(["--store", str(standard.root), "capture", "--claim", "c", "--subject", "a/b",
               "--source", ref, "--invalidated-if", "event:x"])
    out = capsys.readouterr()
    assert rc == 1 and secret not in out.out + out.err


def test_f5_rejected_locator_query_is_not_echoed(standard):
    token = "qz8" + "Lw0pX4"
    with pytest.raises(CaptureRejected) as exc:
        standard.capture(basic_input(sources=[SourceInput(ref="files/../x?sig=" + token)]))
    assert token not in str(exc.value)


# 6. Malformed frontmatter is reported, not fatal ----------------------------

MALFORMED = {
    "sources-int": "id: bad-one\nsources: 1\n",
    "sources-list-of-int": "id: bad-one\nsources: [1, 2]\n",
    "quote-not-string": "id: bad-one\nsources:\n  - ref: x\n    quote: 5\n    sha256: abc\n",
    "retraction-int": "id: bad-one\nretraction: 5\n",
    "review-string": "id: bad-one\nreview: soon\n",
    "derived-from-int": "id: bad-one\nderived_from: 7\n",
    "list-frontmatter": "- a\n- b\n",
    "scalar-frontmatter": "just words\n",
    "id-not-string": "id: [1]\n",
}


@pytest.mark.parametrize("name", sorted(MALFORMED))
def test_f6_malformed_frontmatter(standard, name):
    (standard.root / "records" / "bad-one.md").write_text("---\n" + MALFORMED[name] + "---\n",
                                                          encoding="utf-8", newline="\n")
    report = standard.lint()
    assert any("bad-one" in e for e in report.errors)
    got = standard.get("bad-one")
    assert got.record is None and got.reasons
    standard.capture(basic_input())


# 7. Below-profile records are served with a label and queued ---------------


def test_f7_below_profile_label_and_queue(tmp_path, clock, capsys):
    store = make_store(tmp_path, clock, "minimal")
    result = store.capture(basic_input(invalidated_if=[]))
    assert store.config_change("profile", "standard")["status"] == "applied"
    store = Store(store.root, clock=clock)
    got = store.get(result.id)
    assert got.record is not None and got.labels == ["below profile"]
    queue = (store.root / ".derived" / "queue" / "below-profile.json").read_text(encoding="utf-8")
    assert result.id in queue
    import os

    os.environ["TENDMEM_STORE"] = str(store.root)
    try:
        assert main(["get", result.id, "--json"]) == 0
        assert '"labels": [\n    "below profile"\n  ]' in capsys.readouterr().out
        assert main(["get", result.id]) == 0
        assert capsys.readouterr().out.startswith("[labels: below profile]\n---\n")
    finally:
        del os.environ["TENDMEM_STORE"]
    status = subprocess.run(["git", "status", "--porcelain"], cwd=store.root, capture_output=True,
                            text=True, check=True).stdout
    assert status == ""


def test_f7_record_at_profile_has_no_label(standard):
    got = standard.get(standard.capture(basic_input()).id)
    assert got.labels == []


# 8. Windows reserved names and filesystem errors ---------------------------


@pytest.mark.parametrize("rid", ["con", "prn", "aux", "nul", "com1", "lpt9", "lpt1"])
def test_f8_reserved_ids_are_rejected(standard, rid):
    with pytest.raises(CaptureRejected, match="reserved"):
        standard.capture(basic_input(id=rid))
    got = standard.get(rid)
    assert got.record is None and any("reserved" in r for r in got.reasons)


def test_f8_generated_id_avoids_reserved_names(standard):
    result = standard.capture(basic_input(subject="con"))
    assert result.id != "con" and result.path.is_file()


def test_f8_filesystem_errors_are_reported_cleanly(standard, monkeypatch):
    import builtins

    real_open = builtins.open

    def failing_open(path, mode="r", *args, **kwargs):
        if "x" in mode:
            raise PermissionError(13, "Access is denied", str(path))
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr("tendmemory.store.open", failing_open, raising=False)
    with pytest.raises(StoreError, match="could not create"):
        standard.capture(basic_input(id="blocked-id", subject="x/blocked"))
    assert not (standard.root / "records" / "blocked-id.md").exists()
