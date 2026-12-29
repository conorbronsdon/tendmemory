"""Store test 7 (DESIGN section 9) and sensitive capture and reads
(MODULES section 7). With no keyring: conftest points keys at a directory.
"""
import hashlib
import json
import re
import subprocess

import pytest

from tendmemory import sidecar
from tendmemory.cli import main
from tendmemory.recordfile import file_errors, split_record_file
from tendmemory.schema import RECORD_SCHEMA, record_errors
from tendmemory.spans import span_digest
from tendmemory.store import CaptureInput, CaptureRejected, SourceInput, SubjectHeld

from conftest import basic_input, make_store

IDENTIFIER = re.compile(RECORD_SCHEMA["$defs"]["identifier"]["pattern"])
CLAIM = "The owner's on-call phone number is 555-0100."
QUOTE = "My on-call number is 555-0100. Mark that sensitive."
SUBJECT = "owner/contact/on-call-phone"
LOCATOR = "session:2026-12-07-a/turn-3"
DETAIL = "The owner gives a different number."
BODY = "Why: the number may change hands."


def sensitive_input(**over):
    data = dict(
        claim=CLAIM, subject=SUBJECT,
        sources=[SourceInput(ref=LOCATOR, quote=QUOTE)],
        invalidated_if=[{"kind": "event", "detail": DETAIL}],
        entities=["on-call phone"], body=BODY, sensitive=True, run_id="run-with-a-name",
    )
    data.update(over)
    return CaptureInput(**data)


def texts():
    """Every value that would disclose the record or confirm a guess of it."""
    return [CLAIM, QUOTE, SUBJECT, LOCATOR, DETAIL, BODY, "on-call phone", "555-0100",
            hashlib.sha256(CLAIM.encode()).hexdigest(), span_digest(QUOTE), span_digest(CLAIM),
            hashlib.sha256(QUOTE.encode()).hexdigest()]


def git_objects(store) -> bytes:
    """The content of every object in the store's git database."""
    return subprocess.run(["git", "-C", str(store.root), "cat-file", "--batch-all-objects", "--batch"],
                          capture_output=True, check=True).stdout


def committed(store, path) -> str:
    return subprocess.run(["git", "-C", str(store.root), "show", "HEAD:" + path], capture_output=True,
                          check=True, text=True, encoding="utf-8").stdout


def names_on(value, path=()):
    """Every string on a stub that is a name (scope, principal, runtime, key)."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from names_on(v, path + (k,))
    elif isinstance(value, list):
        for v in value:
            yield from names_on(v, path)
    elif isinstance(value, str) and path and path[-1] in (
            "name", "by", "key_id", "runtime", "run_id", "principal", "readers"):
        yield "/".join(path), value


# ------------------------------------------------------------------ test 7


def test_7_a_sensitive_stub_carries_no_text_on_the_committed_file(standard):
    result = standard.capture(sensitive_input())
    rid = result.id
    assert re.fullmatch(r"s-[a-z0-9]{12}", rid)
    text = committed(standard, "records/%s.md" % rid)
    stub, body = split_record_file(text)
    assert body.strip() == "" and not file_errors(text)
    assert stub["sensitive"] is True and stub["id"] == rid
    for field in ("subject", "claim", "entities"):
        assert field not in stub
    for source in stub["sources"]:
        assert set(source) <= {"authority", "observed_at"}
    for cond in stub["invalidated_if"]:
        assert "detail" not in cond and "ref" not in cond
    assert stub["sidecar"]["digest"].startswith("hmac-sha256:")
    assert not record_errors(stub, "standard")
    for where, name in names_on(stub):
        assert IDENTIFIER.fullmatch(name), where
    assert "run_id" not in stub["created_by"]  # capture input, never written on a stub
    for t in texts():
        assert t not in text, t
    # Nowhere in git: not the file, not the commit message, not any object.
    blob = git_objects(standard)
    for t in texts():
        assert t.encode() not in blob, t
    # The sidecar is untracked and ciphertext.
    tracked = subprocess.run(["git", "-C", str(standard.root), "ls-files"], capture_output=True,
                             text=True, check=True).stdout
    assert ".sidecar" not in tracked
    enc = (standard.root / ".sidecar" / (rid + ".enc")).read_bytes()
    for t in texts():
        assert t.encode() not in enc


def test_7_must_not_change_unrelated_records(standard):
    plain = standard.capture(basic_input())
    before = (standard.root / "records" / (plain.id + ".md")).read_bytes()
    standard.capture(sensitive_input())
    assert (standard.root / "records" / (plain.id + ".md")).read_bytes() == before
    assert standard.get(plain.id).record["claim"] == basic_input().claim


def test_get_shows_the_text_where_the_entry_and_key_are(standard):
    rid = standard.capture(sensitive_input()).id
    got = standard.get(rid)
    assert got.record["claim"] == CLAIM and got.record["subject"] == SUBJECT
    assert got.record["sources"][0]["quote"] == QUOTE and got.body == BODY
    assert "sensitive" in got.labels


def test_without_the_key_the_stub_renders_not_available(standard, monkeypatch, tmp_path):
    rid = standard.capture(sensitive_input()).id
    monkeypatch.setenv("TENDMEM_KEY_DIR", str(tmp_path / "other-machine-keys"))
    got = standard.get(rid)
    assert got.record is None
    assert any(sidecar.UNAVAILABLE in r for r in got.reasons)


def test_a_copied_entry_without_the_key_is_ciphertext(standard, tmp_path):
    rid = standard.capture(sensitive_input()).id
    copy = (standard.root / ".sidecar" / (rid + ".enc")).read_bytes()
    with pytest.raises(sidecar.SidecarError):
        sidecar.decrypt(bytes(32), rid, copy)


def test_an_entry_swapped_onto_another_stub_is_refused(standard):
    a = standard.capture(sensitive_input()).id
    b = standard.capture(sensitive_input(claim="Second number 555-0199.", subject="owner/contact/second",
                                         sources=[SourceInput(ref="session:b")])).id
    (standard.root / ".sidecar" / (a + ".enc")).write_bytes(
        (standard.root / ".sidecar" / (b + ".enc")).read_bytes())
    assert standard.get(a).record is None
    assert standard.get(b).record["claim"] == "Second number 555-0199."


def test_sensitive_is_refused_with_the_module_off(tmp_path, clock):
    store = make_store(tmp_path, clock, "minimal")
    assert not store.config["modules"].get("sensitive-sidecar")
    with pytest.raises(CaptureRejected, match="sensitive-sidecar"):
        store.capture(sensitive_input())
    assert not (store.root / ".sidecar").exists()


def test_a_chosen_id_is_refused_for_a_sensitive_record(standard):
    with pytest.raises(CaptureRejected, match="opaque id"):
        standard.capture(sensitive_input(id="owner-phone"))


def test_personal_data_defaults_to_sensitive_and_says_so(standard):
    result = standard.capture(basic_input(claim="Reach Dana at dana@example.com for access.",
                                          subject="team/contacts/dana"))
    assert result.id.startswith("s-")
    assert any("personal-data shape (email address)" in w for w in result.warnings)


def test_not_sensitive_keeps_it_in_git_with_a_warning(standard):
    result = standard.capture(basic_input(claim="Reach Dana at dana@example.com for access.",
                                          subject="team/contacts/dana", sensitive=False))
    assert not result.id.startswith("s-")
    assert any("only `tendmem scrub`" in w for w in result.warnings)


def test_one_active_record_per_subject_across_sensitive_records(standard):
    rid = standard.capture(sensitive_input()).id
    with pytest.raises(SubjectHeld) as held:
        standard.capture(basic_input(subject=SUBJECT, claim="A plain claim on the same subject."))
    assert held.value.existing_id == rid
    with pytest.raises(SubjectHeld):
        standard.capture(sensitive_input(claim="Another number 555-0111."))


def test_several_writers_put_only_the_stub_in_the_inbox(tmp_path, clock):
    store = make_store(tmp_path, clock, "standard", writers="several")
    result = store.capture(sensitive_input())
    assert result.inbox
    payload = result.path.read_text(encoding="utf-8")
    for t in texts():
        assert t not in payload, t
    assert json.loads(payload)["body"] == ""
    blob = git_objects(store)
    for t in texts():
        assert t.encode() not in blob, t


def test_a_refused_capture_leaves_no_key_and_no_entry(standard, monkeypatch):
    import tendmemory.store as st

    def boom(*a, **k):
        raise st.StoreError("commit failed")

    monkeypatch.setattr(st.Store, "_commit", boom)
    with pytest.raises(st.StoreError):
        standard.capture(sensitive_input())
    assert not list((standard.root / ".sidecar").glob("*.enc"))
    keydir = sidecar.key_store(standard.root).primary.path
    assert not list(keydir.glob("*.key")) if keydir.exists() else True


def test_lint_flags_a_plain_record_derived_from_a_sensitive_one(standard):
    rid = standard.capture(sensitive_input()).id
    plain = standard.capture(basic_input())
    path = standard.root / "records" / (plain.id + ".md")
    text = path.read_text(encoding="utf-8").replace("type: semantic", "type: semantic\nderived_from:\n- %s" % rid, 1)
    path.write_text(text, encoding="utf-8", newline="\n")
    report = standard.lint()
    assert any("derives from the sensitive record %s" % rid in e for e in report.errors)


def test_doctor_fails_when_git_cannot_say_if_the_sidecar_is_tracked(standard, monkeypatch):
    import tendmemory.store as st

    real = st._git

    def broken(root, *args, **kw):
        if args[0] == "ls-files" and ".sidecar" in args:
            return subprocess.CompletedProcess(args, 128, "", "fatal: index file corrupt")
        return real(root, *args, **kw)

    monkeypatch.setattr(st, "_git", broken)
    assert any("cannot say whether it tracks .sidecar/" in e for e in standard.doctor().errors)


def test_doctor_fails_when_the_sidecar_is_tracked(standard):
    rid = standard.capture(sensitive_input()).id
    subprocess.run(["git", "-C", str(standard.root), "add", "-f", ".sidecar/%s.enc" % rid], check=True)
    report = standard.doctor()
    assert any(".sidecar/ is tracked" in e for e in report.errors)


def test_lint_and_doctor_no_longer_call_the_module_unprovided(standard):
    report = standard.doctor()
    line = [i for i in report.info if i.startswith("modules on but not provided")][0]
    assert "sensitive-sidecar" not in line


def test_cli_capture_sensitive_and_get(standard, capsys):
    code = main(["--store", str(standard.root), "capture", "--claim", CLAIM, "--subject", SUBJECT,
                 "--source", LOCATOR, "--quote", QUOTE, "--invalidated-if", "event:" + DETAIL, "--sensitive"])
    assert code == 0
    rid = capsys.readouterr().out.split()[-1]
    assert rid.startswith("s-")
    assert main(["--store", str(standard.root), "get", rid]) == 0
    assert CLAIM in capsys.readouterr().out


def test_an_entry_that_does_not_match_its_stub_digest_is_refused(standard):
    rid = standard.capture(sensitive_input()).id
    keys = sidecar.key_store(standard.root)
    key = keys.get("rec-" + rid)
    path = standard.root / ".sidecar" / (rid + ".enc")
    entry = sidecar.decrypt(key, rid, path.read_bytes())
    entry["claim"] = "The owner's on-call phone number is 555-0999."
    path.write_bytes(sidecar.encrypt(key, rid, entry))  # right key and id, other claim
    got = standard.get(rid)
    assert got.record is None


def test_recall_finds_a_sensitive_record_where_its_entry_is(standard, capsys):
    rid = standard.capture(sensitive_input()).id
    capsys.readouterr()
    assert main(["--store", str(standard.root), "recall", "on-call", "phone"]) == 0
    out = capsys.readouterr().out
    assert rid in out and "555-0100" in out
