"""Store test 6 (DESIGN section 9): erase. Runs with no keyring (conftest)."""
import hashlib
import json
import shutil
import subprocess

import pytest

from tendmemory import sidecar
from tendmemory.cli import main
from tendmemory.erase import RESIDUE, clean
from tendmemory.person import PersonRequired
from tendmemory.recordfile import read_text, render_record_file, split_record_file
from tendmemory.store import CaptureRejected, SourceInput, StoreError

from conftest import basic_input, git
from test_store_sensitive import CLAIM, QUOTE, git_objects, sensitive_input, texts


@pytest.fixture
def person(monkeypatch):
    from tendmemory import person

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.rsplit("Type ", 1)[1].split(" ", 1)[0])
    shown = []
    monkeypatch.setattr(person, "show", shown.append)
    return shown


CHILD_CLAIM = "Page the owner at 555-0100 only during incidents."


def add_derived_child(store, parent):
    """A sensitive record derived from parent, as an apply would write it."""
    cid = store.capture(sensitive_input(claim=CHILD_CLAIM, subject="owner/contact/paging",
                                        sources=[SourceInput(ref="session:child")])).id
    path = store.root / "records" / (cid + ".md")
    stub, _ = split_record_file(read_text(path))
    stub["derived_from"] = [parent]
    path.write_text(render_record_file(stub, ""), encoding="utf-8", newline="\n")
    git(store.root, "add", "-A")
    git(store.root, "commit", "-q", "-m", "test: derive")
    return cid


def plant_references(store, rid):
    """Proposal, rejection, inbox, read-receipt and derived entries naming rid,
    in the shapes the curators and read-receipts modules write. The inbox
    draft is committed. The proposal and rejection entries carry a quote and
    plain digests, which a writer must never commit for a sensitive record
    (MODULES section 7, one rule outside the sidecar), so they stay in the
    working tree here: erase must clean them before its own commit."""
    (store.root / "inbox" / "20261207T120000Z-abcdef-cli.json").write_text(json.dumps(
        {"kind": "capture", "record": {"id": "draft-one", "derived_from": [rid]}, "body": ""}), encoding="utf-8")
    git(store.root, "add", "-A")
    git(store.root, "commit", "-q", "-m", "test: inbox draft")
    run = store.root / "proposals" / "20261207T120000Z-rot-abc123"
    run.mkdir(parents=True)
    (run / "proposals.json").write_text(json.dumps({
        "run": run.name, "items": [
            {"id": "rot-001", "action": "retract", "target": rid, "reason": "Quote: " + QUOTE,
             "evidence": [{"ref": "session:x", "sha256": hashlib.sha256(QUOTE.encode()).hexdigest()}]},
            {"id": "rot-002", "action": "down_weight", "target": "unrelated-record", "reason": "keep me"},
        ]}, indent=2), encoding="utf-8")
    with open(store.root / "rejections.jsonl", "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"run": run.name, "item": "rot-001", "action": "retract", "target": rid,
                             "evidence": [hashlib.sha256(CLAIM.encode()).hexdigest()],
                             "at": "2026-12-07T12:00:00Z"}) + "\n")
        fh.write(json.dumps({"run": run.name, "item": "rot-002", "action": "down_weight",
                             "target": "unrelated-record", "evidence": ["a" * 64], "at": "2026-12-07T12:00:00Z"}) + "\n")
    reads = store.root / ".local" / "reads"
    reads.mkdir(parents=True)
    (reads / "session-1.jsonl").write_text(json.dumps({"id": rid, "digest": span_like()}) + "\n", encoding="utf-8")
    derived = store.root / ".derived"
    derived.mkdir(exist_ok=True)
    (derived / "checks.json").write_text(json.dumps({"version": 3, "records": {
        rid: {"key": {"sources": [["session:x", "{}", hashlib.sha256(QUOTE.encode()).hexdigest()]]},
              "outcome": "verified", "at": "2026-12-07T12:00:00Z"},
        "unrelated-record": {"key": {}, "outcome": "verified", "at": "2026-12-07T12:00:00Z"}}}), encoding="utf-8")
    (derived / "INDEX.md").write_text("hot set naming " + rid, encoding="utf-8")


def span_like():
    return hashlib.sha256(CLAIM.encode()).hexdigest()


def all_text_files(store):
    out = []
    for p in store.root.rglob("*"):
        if p.is_file() and ".git" not in p.relative_to(store.root).parts:
            out.append((p, p.read_bytes()))
    return out


# ------------------------------------------------------------------ test 6


def test_6_erase_destroys_the_text_everywhere_the_store_reaches(standard, person):
    rid = standard.capture(sensitive_input()).id
    child = add_derived_child(standard, rid)
    other = standard.capture(sensitive_input(claim="Backup contact is 555-0123.",
                                             subject="owner/contact/backup", sources=[SourceInput(ref="session:o")])).id
    plain = standard.capture(basic_input())
    plain_bytes = (standard.root / "records" / (plain.id + ".md")).read_bytes()
    other_bytes = (standard.root / "records" / (other + ".md")).read_bytes()
    plant_references(standard, rid)
    keydir = sidecar.key_store(standard.root).primary.path
    key_hex = (keydir / ("rec-%s.key" % rid)).read_text().strip()
    sidecar_copy = standard.root.parent / "sidecar-backup"
    shutil.copytree(standard.root / ".sidecar", sidecar_copy)

    result = standard.erase(rid, confirm_as_person=True)

    assert result.cascade == [child]
    # The stubs remain, erased, in history/.
    for x in (rid, child):
        assert not (standard.root / "records" / (x + ".md")).exists()
        stub, body = split_record_file(read_text(standard.root / "history" / (x + ".md")))
        assert stub["status"] == "erased" and stub["erasure"]["by"] == "owner" and body == ""
        assert "sidecar" not in stub and "recapture_digest" not in stub["erasure"]
        assert not sidecar.entry_path(standard.root, x).exists()
        assert sidecar.key_store(standard.root).get("rec-" + x) is None
    # No interface returns it.
    assert standard.get(rid).record is None and standard.get(child).record is None
    assert main(["--store", str(standard.root), "history", rid]) == 0
    # A copy of the sidecar made before the erase cannot be opened without the key.
    stub, _ = split_record_file(read_text(standard.root / "history" / (rid + ".md")))
    copied = (sidecar_copy / (rid + ".enc")).read_bytes()
    assert sidecar.key_store(standard.root).get("rec-" + rid) is None
    for t in texts() + [CHILD_CLAIM]:
        assert t.encode() not in copied
    # Nothing in git, the working tree, receipts, proposals, rejections, read
    # receipts or derived data discloses a quote or can test a guess.
    blob = git_objects(standard)
    tree = all_text_files(standard)
    export = standard.export()
    for t in texts() + [CHILD_CLAIM, hashlib.sha256(QUOTE.encode()).hexdigest()]:
        assert t.encode() not in blob, t
        assert t.encode() not in export, t
        for p, data in tree:
            if ".sidecar" not in p.parts and p.parent != sidecar_copy:
                assert t.encode() not in data, (t, p)
    assert key_hex.encode() not in blob
    receipt = json.loads(read_text(result.receipt))
    assert receipt["kind"] == "erase" and receipt["cascade"] == [child]
    assert receipt["residue"] == list(RESIDUE)
    assert any("transcripts" in r for r in receipt["residue"])
    assert any("backups" in r for r in receipt["residue"])
    assert any("running agent session" in r for r in receipt["residue"])
    assert any("exports" in r for r in receipt["residue"])
    assert key_hex not in result.receipt.read_text()
    # The proposal and rejection entries keep ids and actions, nothing else.
    proposals = json.loads(read_text(standard.root / "proposals" / "20261207T120000Z-rot-abc123" / "proposals.json"))
    erased_item, kept_item = proposals["items"]
    assert erased_item["target"] == rid and erased_item["action"] == "retract"
    assert erased_item["reason"] == "[erased]" and erased_item["evidence"][0]["sha256"] == "[erased]"
    assert kept_item["reason"] == "keep me"
    lines = read_text(standard.root / "rejections.jsonl").splitlines()
    assert json.loads(lines[0])["evidence"] == ["[erased]"] and json.loads(lines[1])["evidence"] == ["a" * 64]
    assert not (standard.root / "inbox" / "20261207T120000Z-abcdef-cli.json").exists()
    checks = json.loads(read_text(standard.root / ".derived" / "checks.json"))
    assert rid not in checks["records"] and "unrelated-record" in checks["records"]
    assert not (standard.root / ".derived" / "INDEX.md").exists()
    # Must not change: unrelated records, plain and sensitive.
    assert (standard.root / "records" / (plain.id + ".md")).read_bytes() == plain_bytes
    assert (standard.root / "records" / (other + ".md")).read_bytes() == other_bytes
    assert standard.get(other).record["claim"] == "Backup contact is 555-0123."
    # The proposal and rejection files were never committed: cleaned in
    # place, they stay out of the erase commit (choice N+10).
    status = git(standard.root, "status", "--porcelain", "--untracked-files=all").splitlines()
    assert sorted(line for line in status if line.strip()) == [
        "?? proposals/20261207T120000Z-rot-abc123/proposals.json", "?? rejections.jsonl"]
    assert standard.lint().errors == []


def test_6_without_block_recapture_the_claim_can_be_captured_again(standard, person):
    rid = standard.capture(sensitive_input()).id
    standard.erase(rid, confirm_as_person=True)
    again = standard.capture(sensitive_input())
    assert again.id != rid


def test_6_block_recapture_refuses_the_same_claim_and_states_the_cost(standard, person):
    rid = standard.capture(sensitive_input()).id
    result = standard.erase(rid, confirm_as_person=True, block_recapture=True)
    receipt = json.loads(read_text(result.receipt))
    assert receipt["block_recapture"] is True and "confirm a guess" in receipt["recapture_cost"]
    assert any("confirm a guess" in s for s in person)
    stub, _ = split_record_file(read_text(standard.root / "history" / (rid + ".md")))
    assert stub["erasure"]["recapture_digest"].startswith("hmac-sha256:")
    with pytest.raises(CaptureRejected, match="blocked recapture"):
        standard.capture(sensitive_input())
    with pytest.raises(CaptureRejected, match="blocked recapture"):
        standard.capture(basic_input(claim="  the OWNER'S on-call phone number is   555-0100. ",
                                     subject="other/subject"))
    assert standard.capture(sensitive_input(claim="The owner's on-call phone number is 555-0199.")).id


def test_erase_refuses_a_record_that_is_not_sensitive(standard, person):
    plain = standard.capture(basic_input()).id
    with pytest.raises(StoreError, match="not sensitive"):
        standard.erase(plain, confirm_as_person=True)


def test_erase_needs_a_person(standard, monkeypatch):
    from tendmemory import person

    rid = standard.capture(sensitive_input()).id
    monkeypatch.setattr(person, "is_interactive", lambda: False)
    with pytest.raises(PersonRequired):
        standard.erase(rid, confirm_as_person=True)
    with pytest.raises(PersonRequired):
        standard.erase(rid, confirm_as_person=False)
    assert standard.get(rid).record["claim"] == CLAIM  # nothing destroyed


def test_erase_refuses_when_a_plain_record_derives_from_it(standard, person):
    rid = standard.capture(sensitive_input()).id
    plain = standard.capture(basic_input())
    path = standard.root / "records" / (plain.id + ".md")
    record, body = split_record_file(read_text(path))
    record["derived_from"] = [rid]
    path.write_text(render_record_file(record, body), encoding="utf-8", newline="\n")
    with pytest.raises(StoreError, match="tendmem scrub"):
        standard.erase(rid, confirm_as_person=True)
    assert standard.get(rid).record["claim"] == CLAIM


def test_erase_twice_is_refused(standard, person):
    rid = standard.capture(sensitive_input()).id
    standard.erase(rid, confirm_as_person=True)
    with pytest.raises(StoreError, match="already erased"):
        standard.erase(rid, confirm_as_person=True)


def test_an_erase_whose_commit_failed_finishes_when_run_again(standard, person, monkeypatch):
    import tendmemory.store as st

    rid = standard.capture(sensitive_input()).id
    real = st.Store._commit

    def boom(self, paths, message, dates=None, expect=None):
        raise st.StoreError("disk full")

    monkeypatch.setattr(st.Store, "_commit", boom)
    with pytest.raises(StoreError, match="run `tendmem erase"):
        standard.erase(rid, confirm_as_person=True)
    assert sidecar.key_store(standard.root).get("rec-" + rid) is None
    monkeypatch.setattr(st.Store, "_commit", real)
    head = git(standard.root, "rev-parse", "HEAD").strip()
    # The working tree is left as the failed erase left it: no cleanup.
    result = standard.erase(rid, confirm_as_person=True)
    assert git(standard.root, "rev-list", "--count", head + "..HEAD").strip() == "1"
    assert git(standard.root, "status", "--porcelain").strip() == ""
    stub, _ = split_record_file(git(standard.root, "show", "HEAD:history/%s.md" % rid))
    assert stub["status"] == "erased" and "sidecar" not in stub
    assert git(standard.root, "ls-files", "--", "records/%s.md" % rid).strip() == ""
    assert json.loads(read_text(result.receipt))["kind"] == "erase"
    with pytest.raises(StoreError, match="already erased"):
        standard.erase(rid, confirm_as_person=True)


def test_cli_erase(standard, person, capsys):
    rid = standard.capture(sensitive_input()).id
    capsys.readouterr()
    assert main(["--store", str(standard.root), "erase", rid, "--confirm-as-person"]) == 0
    out = capsys.readouterr().out
    assert "erased %s" % rid in out and "not reached" in out


def test_clean_strips_only_objects_that_name_the_record():
    data = {"items": [{"id": "a-001", "target": "s-abcdefghij12", "quote": "x y", "n": 3},
                      {"id": "a-002", "target": "other", "quote": "keep"}]}
    out = clean(data, {"s-abcdefghij12"})
    assert out["items"][0] == {"id": "a-001", "target": "s-abcdefghij12", "quote": "[erased]", "n": 3}
    assert out["items"][1] == data["items"][1]
    # A longer id that merely starts with the erased one is not a match.
    assert clean({"target": "s-abcdefghij12-x", "q": "keep"}, {"s-abcdefghij12"})["q"] == "keep"


def test_a_default_export_round_trips_active_and_erased_stubs_with_no_text(standard, person, tmp_path, clock):
    from conftest import make_store

    erased = standard.capture(sensitive_input()).id
    active = standard.capture(sensitive_input(claim="Backup contact is 555-0123.", subject="owner/contact/backup",
                                              sources=[SourceInput(ref="session:o")])).id
    standard.erase(erased, confirm_as_person=True)
    bundle = standard.export()
    for t in texts() + ["555-0123", "owner/contact/backup", "session:o"]:
        assert t.encode() not in bundle, t
    target = make_store(tmp_path / "restored", clock)
    result = target.restore(bundle, confirm_as_person=True)
    assert sorted(result.sensitive_unchecked) == sorted([erased, active])
    stub, _ = split_record_file(read_text(target.root / "history" / (erased + ".md")))
    assert stub["status"] == "erased"
    restored, _ = split_record_file(read_text(target.root / "records" / (active + ".md")))
    assert restored["review"]["last_verified"] == {"basis": "unchecked"}
    # No entry travelled with the bundle: content is not available here.
    assert target.get(active).record is None
    assert standard.get(active).record["claim"] == "Backup contact is 555-0123."


# ------------------------------------------------- issue 40: preflight parse


def _nested(depth):
    return "[" * depth + "]" * depth


@pytest.mark.parametrize("where,depth", [
    ("proposals/20261207T120000Z-rot-abc123/proposals.json", 50000),  # the parse itself overflows
    ("proposals/20261207T120000Z-rot-abc123/proposals.json", 2000),   # parses; the walk overflows
    ("inbox/20261207T120000Z-abcdef-cli.json", 50000),
    ("rejections.jsonl", 50000),
])
def test_deeply_nested_json_stops_erase_before_anything_is_destroyed(standard, person, where, depth):
    rid = standard.capture(sensitive_input()).id
    bad = standard.root / where
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text(_nested(depth) + "\n", encoding="utf-8")
    git(standard.root, "add", "-A")
    git(standard.root, "commit", "-q", "-m", "test: nested json")
    head = git(standard.root, "rev-parse", "HEAD")
    receipts = sorted(p.name for p in (standard.root / "receipts").glob("*"))
    with pytest.raises(StoreError, match="nested too deeply") as exc:
        standard.erase(rid, confirm_as_person=True)
    assert where in str(exc.value) and str(standard.root) not in str(exc.value)
    assert "[[" not in str(exc.value)
    assert person == []  # the person was never shown the erase
    assert git(standard.root, "rev-parse", "HEAD") == head
    assert sorted(p.name for p in (standard.root / "receipts").glob("*")) == receipts
    stub, _ = split_record_file(read_text(standard.root / "records" / (rid + ".md")))
    assert stub["status"] != "erased"
    assert sidecar.entry_path(standard.root, rid).exists()
    assert sidecar.key_store(standard.root).get("rec-" + rid) is not None
    # With the file gone, the same erase goes through.
    git(standard.root, "rm", "-q", "--", where)
    git(standard.root, "commit", "-q", "-m", "test: drop nested json")
    standard.erase(rid, confirm_as_person=True)
    assert not sidecar.entry_path(standard.root, rid).exists()


@pytest.mark.parametrize("where", [
    ".local/reads/session.jsonl", ".derived/checks.json", ".derived/queue/recheck.json",
])
def test_erase_names_the_local_file_that_cannot_be_walked(standard, person, where):
    rid = standard.capture(sensitive_input()).id
    bad = standard.root / where
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text(_nested(50000), encoding="utf-8")
    with pytest.raises(StoreError, match="nested too deeply") as exc:
        standard.erase(rid, confirm_as_person=True)
    assert where in str(exc.value) and not person
    assert sidecar.entry_path(standard.root, rid).exists()


def test_erase_escapes_controls_in_the_problem_filename(standard, person):
    rid = standard.capture(sensitive_input()).id
    bad = standard.root / "inbox" / "bad\nname\u202e.json"
    try:
        bad.write_text(_nested(50000), encoding="utf-8")
    except OSError:
        pytest.skip("filesystem does not accept this filename")
    with pytest.raises(StoreError, match="nested too deeply") as exc:
        standard.erase(rid, confirm_as_person=True)
    message = str(exc.value)
    assert len(message.splitlines()) == 1
    assert r"inbox/bad\u000aname\u202e.json" in message and not person


def test_erase_keeps_existing_invalid_json_policy(standard, person):
    rid = standard.capture(sensitive_input()).id
    proposal = standard.root / "proposals" / "invalid.json"
    draft = standard.root / "inbox" / "invalid.json"
    proposal.write_text("not valid JSON", encoding="utf-8")
    draft.write_text("not JSON but names " + rid, encoding="utf-8")
    standard.erase(rid, confirm_as_person=True)
    assert proposal.read_text(encoding="utf-8") == "not valid JSON"
    assert not draft.exists()


@pytest.mark.parametrize("where", [
    "proposals/run/proposals.json", "inbox/input.json", "rejections.jsonl",
    ".local/reads/session.jsonl", ".derived/checks.json", ".derived/queue/recheck.json",
])
def test_erase_never_opens_a_linked_cleanup_input(standard, person, monkeypatch, where):
    from tendmemory import erase
    from test_receipt_readers import _as_link

    rid = standard.capture(sensitive_input()).id
    path = standard.root / where
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")
    _as_link(monkeypatch, path)
    original = erase.read_text

    def checked(candidate):
        assert candidate != path
        return original(candidate)

    monkeypatch.setattr(erase, "read_text", checked)
    with pytest.raises(StoreError, match="link"):
        standard.erase(rid, confirm_as_person=True)
    assert not person and sidecar.entry_path(standard.root, rid).exists()


@pytest.mark.parametrize("script, erased", [
    ('if [ $n -le 1 ]; then cat; else sed "s/erased/active/"; fi', True),  # right when staged, wrong if read again
    ('sed "s/erased/active/"', False),
])
def test_a_filter_cannot_change_what_an_erase_commits(standard, person, script, erased):
    rid = standard.capture(sensitive_input()).id
    folder = standard.root / ".git" / "info"
    folder.mkdir(exist_ok=True)
    count, path = folder / "calls", folder / "clean.sh"
    count.write_text("0\n", encoding="utf-8", newline="\n")
    path.write_text('n=$(($(cat "%s") + 1)); echo $n > "%s"\n%s\n' % (count.as_posix(), count.as_posix(), script),
                    encoding="utf-8", newline="\n")
    (folder / "attributes").write_text("history/*.md filter=test\n", encoding="utf-8")
    git(standard.root, "config", "filter.test.clean", 'sh "%s"' % path.as_posix())
    head = git(standard.root, "rev-parse", "HEAD")
    if not erased:
        with pytest.raises(StoreError, match="is not the bytes erase recorded"):
            standard.erase(rid, confirm_as_person=True)
        assert git(standard.root, "rev-parse", "HEAD") == head
        git(standard.root, "config", "--remove-section", "filter.test")
        (folder / "attributes").unlink()
    standard.erase(rid, confirm_as_person=True)
    stub, _ = split_record_file(git(standard.root, "show", "HEAD:history/%s.md" % rid))
    assert stub["status"] == "erased"
    assert git(standard.root, "rev-parse", "HEAD^") == head
    assert git(standard.root, "ls-files", "--", "records/%s.md" % rid).strip() == ""


def test_an_erase_leaves_other_staged_files_staged(standard, person):
    rid = standard.capture(sensitive_input()).id
    (standard.root / "other.txt").write_text("other\n", encoding="utf-8")
    git(standard.root, "add", "other.txt")
    standard.erase(rid, confirm_as_person=True)
    assert git(standard.root, "diff", "--cached", "--name-only").split() == ["other.txt"]
    assert "other.txt" not in git(standard.root, "ls-tree", "-r", "--name-only", "HEAD")
