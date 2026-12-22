"""Store test 21 (DESIGN section 9): break-glass scrub on a git store, and
the remotes.jsonl ledger. scrub never pushes."""
import json
import subprocess

import pytest

from tendmemory import remotes
from tendmemory.cli import main
from tendmemory.person import PersonRequired
from tendmemory.recordfile import read_text
from tendmemory.store import Store, StoreError

from conftest import basic_input, git
from test_erase import person  # noqa: F401 - fixture

PHONE_CLAIM = "Dana's mobile number is 360-555-0142."


def objects(repo) -> bytes:
    return subprocess.run(["git", "-C", str(repo), "cat-file", "--batch-all-objects", "--batch"],
                          capture_output=True, check=True).stdout


def blobs_at(repo, path):
    out = set()
    for sha in git(repo, "rev-list", "--all").split():
        line = git(repo, "ls-tree", sha, "--", path).strip()
        if line:
            out.add(line.split()[2])
    return out


@pytest.fixture
def leaked(standard, tmp_path):
    """A store where a phone number reached git in an ordinary record, a
    proposal run and an inbox draft name it, and it has been pushed."""
    x = standard.capture(basic_input(claim=PHONE_CLAIM, subject="team/contacts/dana-phone", sensitive=False)).id
    y = standard.capture(basic_input(subject="project/infra/tests/other")).id
    z = standard.capture(basic_input(subject="team/contacts/dana-note",
                                     claim="Dana prefers email; see record %s." % x)).id
    run = standard.root / "proposals" / "20261207T120000Z-rot-abc123"
    run.mkdir()
    (run / "proposals.json").write_text(json.dumps({"run": run.name, "items": [
        {"id": "rot-001", "action": "retract", "target": x, "reason": PHONE_CLAIM}]}), encoding="utf-8")
    (standard.root / "inbox" / "20261207T120000Z-abcdef-cli.json").write_text(
        json.dumps({"kind": "capture", "record": {"id": "draft", "claim": PHONE_CLAIM, "derived_from": [x]}}),
        encoding="utf-8")
    git(standard.root, "add", "-A")
    git(standard.root, "commit", "-q", "-m", "test: curator output")
    git(standard.root, "tag", "-a", "v1", "-m", "a tag")
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    remotes.add(standard, "origin", str(origin))
    git(standard.root, "push", "-q", "origin", "HEAD:refs/heads/main", "--tags")
    git(standard.root, "fetch", "-q", "origin")
    old = tmp_path / "old.git"
    git(tmp_path, "init", "-q", "--bare", str(old))
    remotes.add(standard, "old", str(old))
    remotes.remove(standard, "old")
    side = tmp_path / "side.git"
    git(tmp_path, "init", "-q", "--bare", str(side))
    git(standard.root, "remote", "add", "side", str(side))  # added outside the tool
    return {"x": x, "y": y, "z": z, "origin": origin, "run": run.name}


def test_21_scrub_removes_the_paths_from_every_commit_and_lists_every_remote(standard, leaked, person):
    x, y = leaked["x"], leaked["y"]
    old_blobs = blobs_at(standard.root, "records/%s.md" % x)
    y_bytes = (standard.root / "records" / (y + ".md")).read_bytes()
    count = int(git(standard.root, "rev-list", "--count", "HEAD"))
    assert PHONE_CLAIM.encode() in objects(standard.root)

    result = standard.scrub([x], confirm_as_person=True, rewrite_history=True)

    assert result.paths == sorted(["records/%s.md" % x, "proposals/%s" % leaked["run"],
                                   "inbox/20261207T120000Z-abcdef-cli.json"])
    assert leaked["z"] in result.related  # mentions the id: listed, not scrubbed
    for path in result.paths:
        assert git(standard.root, "log", "--all", "--format=%H", "--", path).strip() == ""
        assert not (standard.root / path).exists()
    for sha in old_blobs:
        assert subprocess.run(["git", "-C", str(standard.root), "cat-file", "-e", sha]).returncode != 0
    assert PHONE_CLAIM.encode() not in objects(standard.root)
    assert "360-555-0142" not in "".join(read_text(p) for p in (standard.root / "receipts").glob("*.json"))
    # One commit for one: the rewrite keeps every commit, then adds the receipt's.
    assert int(git(standard.root, "rev-list", "--count", "HEAD")) == count + 1
    assert git(standard.root, "log", "-1", "--format=%s").startswith("tendmem scrub:")
    # The tag follows its rewritten commit; remote-tracking refs are gone.
    assert git(standard.root, "rev-parse", "v1^{commit}").strip() != ""
    assert "refs/remotes/origin/main" in result.refs_deleted
    assert git(standard.root, "for-each-ref", "refs/remotes").strip() == ""
    # Every remote in the ledger, removed ones included, with its outcome.
    receipt = json.loads(read_text(result.receipt))
    by_name = {r["name"]: r for r in receipt["remotes"]}
    assert set(by_name) == {"origin", "old", "side"}
    assert by_name["origin"]["outcome"] == "not_updated" and "git push --force" in by_name["origin"]["needs"]
    assert by_name["side"]["outcome"] == "not_updated"
    assert by_name["old"]["outcome"] == "removed_before_scrub" and by_name["old"]["removed_at"]
    assert receipt["pushed"] is False and "never pushes" in receipt["push_note"]
    assert receipt["residue"] and any("other clones" in r for r in receipt["residue"])
    # Nothing was pushed: the remote still holds the old history.
    assert PHONE_CLAIM.encode() in objects(leaked["origin"])
    # Must not change: the other records, and the store still runs on its receipted config.
    assert (standard.root / "records" / (y + ".md")).read_bytes() == y_bytes
    reopened = Store(standard.root)
    assert reopened.config_warning is None
    assert reopened.get(y).record is not None
    assert git(standard.root, "status", "--porcelain").strip() == ""
    # The remote added outside the tool is now in the committed ledger.
    assert "side" in {e["name"] for e in remotes.ledger_state(reopened)}
    assert '"side"' in git(standard.root, "show", "HEAD:remotes.jsonl")
    assert reopened.doctor().errors == []


def test_scrub_needs_the_rewrite_history_flag(standard, leaked, person):
    with pytest.raises(StoreError, match="--rewrite-history"):
        standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=False)
    assert PHONE_CLAIM.encode() in objects(standard.root)


def test_scrub_needs_a_person(standard, leaked, monkeypatch):
    from tendmemory import person as p

    monkeypatch.setattr(p, "is_interactive", lambda: False)
    head = git(standard.root, "rev-parse", "HEAD")
    with pytest.raises(PersonRequired):
        standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert git(standard.root, "rev-parse", "HEAD") == head
    # A declined scrub leaves the store as it was, ledger included, so the
    # next attempt is not refused for uncommitted changes.
    assert git(standard.root, "status", "--porcelain").strip() == ""
    monkeypatch.setattr(p, "is_interactive", lambda: True)
    monkeypatch.setattr(p, "ask", lambda prompt: "rewrite-history")
    monkeypatch.setattr(p, "show", lambda text: None)
    result = standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert {r["name"] for r in result.remotes} == {"origin", "old", "side"}


def test_scrub_refuses_with_uncommitted_changes(standard, leaked, person):
    path = standard.root / "records" / (leaked["y"] + ".md")
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(StoreError, match="uncommitted"):
        standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)


def test_scrub_of_an_id_with_no_path_is_refused(standard, person):
    with pytest.raises(StoreError, match="nothing to scrub"):
        standard.scrub(["no-such-record"], confirm_as_person=True, rewrite_history=True)


def test_cli_scrub_without_the_flag_is_refused(standard, leaked):
    assert main(["--store", str(standard.root), "scrub", leaked["x"], "--confirm-as-person"]) != 0


def test_cli_scrub_prints_what_remotes_need(standard, leaked, person, capsys):
    capsys.readouterr()
    assert main(["--store", str(standard.root), "scrub", leaked["x"], "--rewrite-history",
                 "--confirm-as-person"]) == 0
    out = capsys.readouterr().out
    assert "nothing was pushed" in out and "origin (not_updated)" in out


# ------------------------------------------------------------------ ledger


def test_ledger_strips_userinfo_and_is_append_only(standard, tmp_path):
    assert remotes.sanitize_url("https://user:pw@example.com/a.git?x=1#f") == "https://example.com/a.git"
    with pytest.raises(StoreError, match="credential"):
        remotes.add(standard, "bad", "https://user:secretpass@example.com/a.git")
    repo = tmp_path / "r.git"
    git(tmp_path, "init", "-q", "--bare", str(repo))
    remotes.add(standard, "origin", str(repo))
    first = read_text(standard.root / "remotes.jsonl")
    remotes.remove(standard, "origin")
    second = read_text(standard.root / "remotes.jsonl")
    assert second.startswith(first) and len(second.splitlines()) == 2
    state = remotes.ledger_state(standard)
    assert state[0]["name"] == "origin" and state[0]["removed_at"]


@pytest.mark.parametrize("recorded", [False, True])
@pytest.mark.parametrize("fault", ["write", "commit"])
def test_a_remote_is_removed_only_once_the_ledger_says_so(standard, monkeypatch, recorded, fault):
    git(standard.root, "remote", "add", "byhand", "https://example.com/r.git")
    if recorded:
        standard.doctor()

    def fail(*args, **kw):
        raise StoreError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(*((remotes, "append", fail) if fault == "write" else (standard, "_commit", fail)))
        with pytest.raises(StoreError, match="disk full"):
            remotes.remove(standard, "byhand")
    assert git(standard.root, "remote").split() == ["byhand"]  # git still knows it
    # A retry removes it, and the committed ledger says so.
    remotes.remove(standard, "byhand")
    assert not git(standard.root, "remote").strip() and not git(standard.root, "status", "--porcelain").strip()
    entry = remotes.ledger_state(standard)[-1]
    assert (entry["name"], entry["url"]) == ("byhand", "https://example.com/r.git")
    assert entry["added_at"] and entry["removed_at"]
    assert not remotes.differences(standard, "doctor")


@pytest.mark.parametrize("raises", [True, False])
@pytest.mark.parametrize("recorded", [False, True])
def test_a_ledger_write_cut_off_anywhere_loses_no_remote(standard, monkeypatch, recorded, raises):
    real, ledger = remotes.append, standard.root / "remotes.jsonl"
    lines = 1 if recorded else 2
    for n, point in enumerate(("start", "middle", "no newline", "last line", "last newline")):
        name, url = "r%d" % n, "https://example.com/%d.git" % n
        git(standard.root, "remote", "add", name, url)
        if recorded:
            standard.doctor()

        def cut(store, new):
            before = ledger.read_bytes() if ledger.exists() else b""
            real(store, new)
            written = ledger.read_bytes()[len(before):]
            first = written.index(b"\n")
            assert len(new) == lines
            keep = {"start": 1, "middle": first // 2, "no newline": first, "last line": len(written) - 20,
                    "last newline": len(written) - 1}[point]
            ledger.write_bytes(before + written[:keep])
            if raises:
                raise OSError("disk full")
            return True

        whole = point == "last newline" or (recorded and point == "no newline")
        with monkeypatch.context() as patch:
            patch.setattr(remotes, "append", cut)
            if raises or not whole:
                with pytest.raises(OSError if raises else StoreError):
                    remotes.remove(standard, name)
                assert git(standard.root, "remote").split() == [name]
            else:
                remotes.remove(standard, name)  # every event reads back, so nothing is lost
        if git(standard.root, "remote").strip():
            remotes.remove(standard, name)
        assert not git(standard.root, "remote").strip()
        assert not git(standard.root, "status", "--porcelain").strip()
        entry = remotes.ledger_state(standard)[-1]
        assert (entry["name"], entry["url"]) == (name, url) and entry["added_at"] and entry["removed_at"], point
        assert not remotes.differences(standard, "doctor")


def test_a_remote_with_an_empty_url_is_recorded_as_removed(standard):
    git(standard.root, "config", "remote.e.url", "")
    remotes.remove(standard, "e")
    entry, = remotes.ledger_state(standard)
    assert (entry["name"], entry["url"]) == ("e", "") and entry["removed_at"]
    assert not git(standard.root, "remote").strip() and not remotes.differences(standard, "doctor")


def test_removing_a_remote_records_nothing_about_another(standard):
    remotes.add(standard, "one", "https://example.com/1.git")
    git(standard.root, "remote", "set-url", "one", "https://example.com/new.git")
    git(standard.root, "remote", "add", "two", "https://example.com/2.git")
    remotes.remove(standard, "one")
    assert [(e["url"], bool(e["removed_at"])) for e in remotes.ledger_state(standard)] == [
        ("https://example.com/1.git", True), ("https://example.com/new.git", True)]
    assert git(standard.root, "remote").split() == ["two"]
    assert [(e["event"], e["name"]) for e in remotes.differences(standard, "doctor")] == [("added", "two")]
    head = git(standard.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError, match="no remote named absent"):
        remotes.remove(standard, "absent")
    assert git(standard.root, "rev-parse", "HEAD") == head


def test_a_remote_git_would_not_remove_is_still_recorded_as_configured(standard, monkeypatch):
    from tendmemory import store as store_module
    real = store_module._git
    remotes.add(standard, "one", "https://example.com/1.git")

    def refuse(root, *args, **kw):
        if args[:2] == ("remote", "remove"):
            raise StoreError("git refused")
        return real(root, *args, **kw)

    monkeypatch.setattr(store_module, "_git", refuse)
    with pytest.raises(StoreError, match="git refused"):
        remotes.remove(standard, "one")
    assert remotes.ledger_state(standard)[-1]["removed_at"] is None
    assert not remotes.differences(standard, "doctor")
    assert not git(standard.root, "status", "--porcelain").strip()


def test_doctor_adds_a_remote_added_outside_the_tool(standard, tmp_path):
    repo = tmp_path / "r.git"
    git(tmp_path, "init", "-q", "--bare", str(repo))
    git(standard.root, "remote", "add", "elsewhere", str(repo))
    report = standard.doctor()
    assert any("recorded added elsewhere" in i for i in report.info)
    assert [e["name"] for e in remotes.ledger_state(standard)] == ["elsewhere"]
    assert git(standard.root, "status", "--porcelain").strip() == ""


def test_scrub_with_a_symbolic_remote_head_deletes_both_refs(standard, leaked, person):
    # git clone and git remote set-head create refs/remotes/origin/HEAD as a
    # symbolic ref. Deleting it must not delete origin/main under it, or the
    # next ref's deletion fails partway through the rewrite.
    git(standard.root, "remote", "set-head", "origin", "main")
    assert git(standard.root, "symbolic-ref", "refs/remotes/origin/HEAD").strip() == "refs/remotes/origin/main"
    result = standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert {"refs/remotes/origin/HEAD", "refs/remotes/origin/main"} <= set(result.refs_deleted)
    assert git(standard.root, "for-each-ref", "refs/remotes").strip() == ""
    assert PHONE_CLAIM.encode() not in objects(standard.root)
    assert git(standard.root, "status", "--porcelain").strip() == ""


def test_ledger_strips_userinfo_whose_password_contains_an_at_sign():
    assert remotes.sanitize_url("https://deploy:s3cr3tP@ssw0rd@example.com/r.git") == "https://example.com/r.git"
