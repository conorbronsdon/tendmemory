"""Store test 21 (DESIGN section 9): break-glass scrub on a git store, and
the remotes.jsonl ledger. scrub never pushes."""
import hashlib
import json
import os
import subprocess

import pytest

from tendmemory import remotes
from tendmemory import store as store_module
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
    # One commit for one: the rewrite keeps every commit, the ledger's new entry
    # ("side", added by hand) included, then adds the receipt's.
    assert int(git(standard.root, "rev-list", "--count", "HEAD")) == count + 2
    assert git(standard.root, "log", "-1", "--skip=1", "--format=%s").strip() == "tendmem remote: ledger"
    assert "remotes.jsonl" not in git(standard.root, "show", "--name-only", "--format=", "HEAD")
    assert git(standard.root, "log", "-1", "--format=%s").startswith("tendmem scrub:")
    # The tag follows its rewritten commit; remote-tracking refs are gone.
    assert git(standard.root, "rev-parse", "v1^{commit}").strip() != ""
    assert "refs/remotes/origin/main" in result.refs_deleted
    assert git(standard.root, "for-each-ref", "refs/remotes").strip() == ""
    # Every remote in the ledger, removed ones included, with its outcome.
    receipt = json.loads(read_text(result.receipt))
    by_name = {r["name"]: r for r in receipt["remotes"]}
    assert set(by_name) == {"origin", "old", "side"}
    assert by_name["origin"]["outcome"] == "not_updated"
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
        patch.setattr(*((remotes, "append", fail) if fault == "write" else (remotes, "_commit_staged", fail)))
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

        with monkeypatch.context() as patch:
            patch.setattr(remotes, "append", cut)
            with pytest.raises(StoreError, match="disk full" if raises else "does not read back"):
                remotes.remove(standard, name)
            assert git(standard.root, "remote").split() == [name]
        remotes.remove(standard, name)
        assert not git(standard.root, "remote").strip()
        assert not git(standard.root, "status", "--porcelain").strip()
        entry = remotes.ledger_state(standard)[-1]
        assert (entry["name"], entry["url"]) == (name, url) and entry["added_at"] and entry["removed_at"], point
        assert not remotes.differences(standard, "doctor")


@pytest.mark.parametrize("clean", ["sed s/removed/changed/", "sed /removed/d", "cat"])
@pytest.mark.parametrize("recorded", [False, True])
def test_a_filter_that_changes_the_ledger_stops_the_removal(standard, capsys, recorded, clean):
    git(standard.root, "remote", "add", "byhand", "https://example.com/r.git")
    if recorded:
        standard.doctor()
    ledger = standard.root / "remotes.jsonl"
    before, head = ledger.read_bytes() if recorded else None, git(standard.root, "rev-parse", "HEAD")
    (standard.root / ".git" / "info").mkdir(exist_ok=True)
    (standard.root / ".git" / "info" / "attributes").write_text("remotes.jsonl filter=drop\n", encoding="utf-8")
    git(standard.root, "config", "filter.drop.clean", clean)
    run = ["--store", str(standard.root), "remote", "remove", "byhand"]
    if clean != "cat":  # which changes nothing, so it is no reason to refuse
        capsys.readouterr()
        assert main(run) != 0
        said = capsys.readouterr().err
        assert "what Git staged for remotes.jsonl" in said and "The remote is still in git" in said
        assert git(standard.root, "remote").split() == ["byhand"]
        assert git(standard.root, "rev-parse", "HEAD") == head
        # The file and the index are as they were, so nothing blocks the next command.
        assert (ledger.read_bytes() if ledger.exists() else None) == before
        assert not git(standard.root, "diff", "--cached", "--name-only").strip()
        git(standard.root, "config", "--remove-section", "filter.drop")
        assert not git(standard.root, "status", "--porcelain").strip()
    assert main(run) == 0
    assert not git(standard.root, "remote").strip() and not git(standard.root, "status", "--porcelain").strip()
    committed = [json.loads(row) for row in git(standard.root, "show", "HEAD:remotes.jsonl").splitlines()]
    assert [e["event"] for e in committed] == ["added", "removed"]


def lost_its_url(store):
    remotes.add(store, "zbackup", "https://example.com/r.git")
    git(store.root, "config", "remote.zbackup.pushurl", "https://example.com/p.git")
    git(store.root, "config", "--unset", "remote.zbackup.url")
    return ["--store", str(store.root), "remote", "remove", "zbackup"]


def committed_events(store):
    return [json.loads(row)["event"] for row in git(store.root, "show", "HEAD:remotes.jsonl").splitlines()]


def test_a_retry_after_a_failed_commit_still_commits_the_removal(standard, capsys):
    run, ledger = lost_its_url(standard), standard.root / "remotes.jsonl"
    before, lock = ledger.read_bytes(), standard.root / ".git" / "index.lock"
    lock.write_text("", encoding="utf-8")
    assert main(run) != 0
    said, after = capsys.readouterr().err, ledger.read_bytes()
    assert git(standard.root, "remote").split() == ["zbackup"]
    lock.unlink()
    status = git(standard.root, "status", "--porcelain").strip()
    assert main(run) == 0
    assert committed_events(standard) == ["added", "removed"]
    assert not git(standard.root, "remote").strip() and not git(standard.root, "status", "--porcelain").strip()
    assert "The remote is still in git" in said and after == before and not status  # and the failure left no trace


@pytest.mark.parametrize("staged", [False, True])
def test_a_removal_an_interrupted_run_left_uncommitted_is_committed(standard, staged):
    run = lost_its_url(standard)
    remotes.append(standard, remotes.differences(standard, "tendmem"))  # then the process was killed
    if staged:
        git(standard.root, "add", "remotes.jsonl")
    assert committed_events(standard) == ["added"] and not remotes.differences(standard, "tendmem")
    lock = standard.root / ".git" / "index.lock"
    lock.write_text("", encoding="utf-8")
    assert main(run) != 0 and git(standard.root, "remote").split() == ["zbackup"]
    lock.unlink()
    assert main(run) == 0
    assert committed_events(standard) == ["added", "removed"]
    assert not git(standard.root, "remote").strip() and not git(standard.root, "status", "--porcelain").strip()


def use_filter(store, script):
    """A real clean filter for the ledger. It counts its calls in $n."""
    folder = store.root / ".git" / "info"
    folder.mkdir(exist_ok=True)
    count, path = folder / "calls", folder / "clean.sh"
    count.write_text("0\n", encoding="utf-8", newline="\n")
    path.write_text('n=$(($(cat "%s") + 1)); echo $n > "%s"\n%s\n' % (count.as_posix(), count.as_posix(), script),
                    encoding="utf-8", newline="\n")
    (folder / "attributes").write_text("remotes.jsonl filter=test\n", encoding="utf-8")
    git(store.root, "config", "filter.test.clean", 'sh "%s"' % path.as_posix())


def three_remotes(store):
    for name in ("one", "two", "three"):
        remotes.add(store, name, "https://example.com/%s.git" % name)
    return ["--store", str(store.root), "remote", "remove", "two"]


def committed_names(store):
    return [(e["event"], e["name"]) for e in map(json.loads, git(
        store.root, "show", "HEAD:remotes.jsonl").splitlines())]


THREE = [("added", "one"), ("added", "two"), ("added", "three")]


def test_a_filter_that_changes_its_answer_cannot_change_the_commit(standard, capsys):
    run, ledger = three_remotes(standard), standard.root / "remotes.jsonl"
    use_filter(standard, "if [ $n = 1 ]; then cat; else tail -n 1; fi")
    code = main(run)
    assert committed_names(standard) == THREE + [("removed", "two")] and code == 0
    assert "removed remote two" in capsys.readouterr().out
    assert git(standard.root, "show", "HEAD:remotes.jsonl").encode() == ledger.read_bytes()
    assert git(standard.root, "ls-files", "-s", "remotes.jsonl").split()[:2] == [
        git(standard.root, "ls-tree", "HEAD", "remotes.jsonl").split()[i] for i in (0, 2)]
    assert sorted(git(standard.root, "remote").split()) == ["one", "three"]
    after = ledger_place(standard)
    assert main(run) != 0 and ledger_place(standard) == after
    assert "git has no remote named two" in capsys.readouterr().err


def test_a_failed_listing_is_not_reported_as_a_missing_remote(standard, monkeypatch, capsys):
    run = three_remotes(standard)
    before, real = ledger_place(standard), store_module._git

    def failing(root, *args, **kwargs):
        done = real(root, *args, **kwargs)
        if args == ("remote",):
            done.returncode, done.stdout = 128, ""
        return done

    capsys.readouterr()
    with monkeypatch.context() as patched:
        patched.setattr(store_module, "_git", failing)
        assert main(run) == 1
    assert "refused: git cannot list the store's remotes, so nothing was removed" in capsys.readouterr().err
    assert ledger_place(standard) == before
    assert sorted(git(standard.root, "remote").split()) == ["one", "three", "two"]


def test_a_filter_that_is_wrong_at_first_is_refused_and_a_retry_works(standard, capsys):
    run = three_remotes(standard)
    use_filter(standard, "if [ $n = 1 ]; then tail -n 1; else cat; fi")
    before = ledger_place(standard)
    assert main(run) != 0 and ledger_place(standard) == before
    assert "what Git staged for remotes.jsonl" in capsys.readouterr().err
    assert main(run) == 0 and committed_names(standard) == THREE + [("removed", "two")]


def test_a_committed_ledger_that_lost_history_is_never_the_one_to_restore(standard, capsys):
    run, ledger = three_remotes(standard), standard.root / "remotes.jsonl"
    whole = ledger.read_bytes()
    ledger.write_bytes(ledger_line("two", "removed"))
    git(standard.root, "commit", "-q", "-m", "test: history lost", "--", "remotes.jsonl")
    ledger.write_bytes(whole + ledger_line("two", "removed"))
    git(standard.root, "add", "remotes.jsonl")
    for text in (whole, None):  # the file as it was, and missing
        ledger.unlink()
        if text is not None:
            ledger.write_bytes(text)
        before = ledger_place(standard)
        assert main(run) != 0 and ledger_place(standard) == before
        said = capsys.readouterr().err
        assert "do not restore the file or the index from HEAD" in said and "git log -p -- remotes.jsonl" in said
        assert "git checkout" not in said and "git reset" not in said


def test_a_removal_commits_nothing_else_and_keeps_the_identity(standard):
    run, root = three_remotes(standard), standard.root
    (root / "extra.txt").write_text("staged\n", encoding="utf-8")
    git(root, "add", "extra.txt")
    git(root, "rm", "-q", "--cached", ".gitattributes")
    form = "--format=%an|%ae|%cn|%ce|%at|%ct|%s"
    before, head = git(root, "log", "-1", form).strip(), git(root, "rev-parse", "HEAD").strip()
    staged = git(root, "diff", "--cached", "--name-status")
    assert "extra.txt" in staged and ".gitattributes" in staged
    assert main(run) == 0
    assert git(root, "rev-parse", "HEAD^").strip() == head
    assert git(root, "diff", "--name-only", "HEAD^", "HEAD").split() == ["remotes.jsonl"]
    assert git(root, "diff", "--cached", "--name-status") == staged
    after = git(root, "log", "-1", form).strip()
    assert after.split("|")[:4] == before.split("|")[:4] and after.endswith("|tendmem remote: remove two")
    # Dated by the store's clock, as every store commit is.
    assert after.split("|")[4:6] == [str(int(standard.clock().timestamp()))] * 2


def test_a_commit_made_during_a_removal_is_not_lost(standard, capsys):
    run, root = three_remotes(standard), standard.root
    head = git(root, "rev-parse", "HEAD").strip()
    (root / "other.txt").write_text("other\n", encoding="utf-8")
    git(root, "add", "other.txt")
    git(root, "commit", "-q", "-m", "test: other")
    other = git(root, "rev-parse", "HEAD").strip()
    git(root, "update-ref", "HEAD", head)
    use_filter(standard, "cat; if [ $n = 1 ]; then git update-ref HEAD %s; fi" % other)
    place = ledger_place(standard)
    assert main(run) != 0
    assert ledger_place(standard) == (other + "\n", *place[1:])
    assert "Another commit may have been made" in capsys.readouterr().err
    assert main(run) == 0
    assert git(root, "rev-parse", "HEAD^").strip() == other and git(root, "show", "HEAD:other.txt") == "other\n"
    assert committed_names(standard) == THREE + [("removed", "two")]


@pytest.mark.parametrize("moment", ["commit-tree", "update-ref"])
def test_a_branch_switched_to_during_a_removal_does_not_get_it(standard, monkeypatch, capsys, moment):
    """At the same commit, so only the branch's name can tell."""
    from tendmemory import store as st

    run, root = three_remotes(standard), standard.root
    first = git(root, "symbolic-ref", "HEAD").strip()
    head = git(root, "rev-parse", "HEAD").strip()
    git(root, "branch", "other")
    ledger, real, done = (root / "remotes.jsonl").read_bytes(), st._git, []

    def switch(at, *args, **kw):
        if args[0] == moment and not done:
            done.append(1)
            git(root, "symbolic-ref", "HEAD", "refs/heads/other")
        return real(at, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(st, "_git", switch)
        assert main(run) != 0
    assert "switched the store to another branch" in capsys.readouterr().err
    assert git(root, "rev-parse", "refs/heads/other").strip() == head
    assert "two" in git(root, "remote").split() and (root / "remotes.jsonl").read_bytes() == ledger
    if moment == "commit-tree":
        assert git(root, "rev-parse", first).strip() == head


@pytest.mark.parametrize("moment", ["update-ref", "merge-base"])
def test_a_branch_switched_to_from_no_branch_is_not_replaced(standard, monkeypatch, capsys, moment):
    from tendmemory import store as st

    run, root = three_remotes(standard), standard.root
    head = git(root, "rev-parse", "HEAD").strip()
    git(root, "branch", "other")
    git(root, "checkout", "-q", "--detach")
    real, done = st._git, []

    def switch(at, *args, **kw):
        if args[0] == moment and not done:
            done.append(1)
            git(root, "symbolic-ref", "HEAD", "refs/heads/other")
        return real(at, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(st, "_git", switch)
        code = main(run)
    assert done and git(root, "symbolic-ref", "HEAD").strip() == "refs/heads/other"
    if moment == "update-ref":  # it was at the same commit, so it has the removal
        assert code == 0 and git(root, "rev-parse", "other^").strip() == head
        assert committed_names(standard) == THREE + [("removed", "two")]
    else:
        assert code != 0 and git(root, "rev-parse", "other").strip() == head
        assert "switched the store to another branch" in capsys.readouterr().err


def test_an_address_changed_during_a_removal_is_kept(standard, monkeypatch, capsys):
    run, root, real = three_remotes(standard), standard.root, remotes._record

    def then_changed(store, name, removing=None):
        out = real(store, name, removing)
        if removing is not None:
            git(root, "remote", "set-url", "two", "https://example.com/moved.git")
        return out

    with monkeypatch.context() as patch:
        patch.setattr(remotes, "_record", then_changed)
        assert main(run) != 0
    assert "changed the URL of the remote two" in capsys.readouterr().err
    state = [(e["url"], e["removed_at"] is None) for e in remotes.ledger_state(standard) if e["name"] == "two"]
    assert state == [("https://example.com/two.git", False), ("https://example.com/moved.git", True)]
    assert "two" in git(root, "remote").split()
    assert main(run) == 0 and "two" not in git(root, "remote").split()


def test_an_address_changed_before_it_was_ever_recorded_is_kept(standard, monkeypatch, capsys):
    git(standard.root, "remote", "add", "two", "https://example.com/two.git")  # by git, so the ledger lacks it
    real, calls = remotes._baseline, []

    def then_changed(store, *args):
        calls.append(1)
        if len(calls) == 1:
            git(store.root, "remote", "set-url", "two", "https://example.com/moved.git")
        return real(store, *args)

    with monkeypatch.context() as patch:
        patch.setattr(remotes, "_baseline", then_changed)
        assert main(["--store", str(standard.root), "remote", "remove", "two"]) != 0
    assert "changed the URL of the remote two" in capsys.readouterr().err
    state = [(e["url"], e["removed_at"] is None) for e in remotes.ledger_state(standard)]
    assert state == [("https://example.com/two.git", False), ("https://example.com/moved.git", True)]


def test_a_staged_mode_change_is_not_lost(standard, capsys):
    run = three_remotes(standard)
    git(standard.root, "update-index", "--chmod=+x", "remotes.jsonl")
    before = ledger_place(standard)
    assert main(run) != 0 and ledger_place(standard) == before
    assert "a change to the mode of remotes.jsonl is staged" in capsys.readouterr().err
    git(standard.root, "commit", "-q", "-m", "test: mode")
    (standard.root / "remotes.jsonl").chmod(0o755)
    assert main(run) == 0
    assert git(standard.root, "ls-tree", "HEAD", "remotes.jsonl").startswith("100755")
    assert git(standard.root, "ls-files", "-s", "remotes.jsonl").startswith("100755")


@pytest.mark.parametrize("works", [True, False])
def test_a_store_that_signs_its_commits_signs_a_removal(standard, works):
    run, root = three_remotes(standard), standard.root
    program = root / ".git" / "sign.sh"
    program.write_text("#!/bin/sh\ncat > /dev/null\n" + (
        "echo '[GNUPG:] SIG_CREATED ' >&2\necho '-----BEGIN PGP SIGNATURE-----'\necho x\n"
        "echo '-----END PGP SIGNATURE-----'\n" if works else "exit 1\n"), encoding="utf-8", newline="\n")
    program.chmod(0o755)
    git(root, "config", "gpg.program", program.as_posix())
    git(root, "config", "commit.gpgsign", "true")
    before = ledger_place(standard)
    if works:
        assert main(run) == 0 and "gpgsig " in git(root, "cat-file", "commit", "HEAD")
    else:
        assert main(run) != 0 and ledger_place(standard) == before


def test_a_merge_in_progress_stops_the_removal(standard, capsys):
    run, root = three_remotes(standard), standard.root
    (root / ".git" / "MERGE_HEAD").write_text(git(root, "rev-parse", "HEAD^"), encoding="utf-8")
    before = ledger_place(standard)
    assert main(run) != 0 and ledger_place(standard) == before
    assert "a merge or cherry-pick is in progress" in capsys.readouterr().err


def test_a_missing_ledger_stops_the_removal(standard, capsys):
    run = lost_its_url(standard)
    (standard.root / "remotes.jsonl").unlink()
    assert main(run) != 0 and "remotes.jsonl is missing" in capsys.readouterr().err
    assert git(standard.root, "remote").split() == ["zbackup"] and committed_events(standard) == ["added"]


def ledger_line(name, event="added"):
    return (json.dumps({"event": event, "name": name, "url": "https://example.com/%s.git" % name}) + "\n").encode()


def ledger_place(store):
    """Everything a refused removal must leave alone."""
    path = store.root / "remotes.jsonl"
    return (git(store.root, "rev-parse", "HEAD"), git(store.root, "ls-files", "-s", "--", "remotes.jsonl"),
            path.read_bytes() if path.exists() else None, (store.root / ".git" / "config").read_bytes())


def test_a_shortened_ledger_is_not_committed_over_its_history(standard, capsys):
    for name in ("one", "two", "three"):
        remotes.add(standard, name, "https://example.com/%s.git" % name)
    ledger = standard.root / "remotes.jsonl"
    ledger.write_bytes(ledger.read_bytes().splitlines(True)[-1])
    before, run = ledger_place(standard), ["--store", str(standard.root), "remote", "remove", "three"]
    assert main(run) != 0 and ledger_place(standard) == before
    assert "does not start with the ledger that is committed" in capsys.readouterr().err
    git(standard.root, "checkout", "HEAD", "--", "remotes.jsonl")  # as the message says
    assert main(run) == 0 and committed_events(standard) == ["added"] * 3 + ["removed"]


def a_former_remote_cut_from_the_file(store, keep=slice(1, 2)):
    """The committed ledger says `one` was a remote. The file has lost that."""
    for name in ("one", "two", "three"):
        remotes.add(store, name, "https://example.com/%s.git" % name)
    remotes.remove(store, "one")
    ledger = store.root / "remotes.jsonl"
    ledger.write_bytes(b"".join(ledger.read_bytes().splitlines(True)[keep]))


def test_adding_a_remote_does_not_commit_a_ledger_that_lost_events(standard, capsys):
    a_former_remote_cut_from_the_file(standard)
    before, run = ledger_place(standard), ["--store", str(standard.root), "remote", "add", "four",
                                           "https://example.com/four.git"]
    assert main(run) != 0 and ledger_place(standard) == before
    said = capsys.readouterr().err
    assert "does not start with the ledger that is committed" in said and said.rstrip().endswith("Nothing was added")
    git(standard.root, "checkout", "HEAD", "--", "remotes.jsonl")  # as the message says
    assert main(run) == 0
    assert committed_events(standard) == ["added"] * 3 + ["removed", "added"]


@pytest.mark.parametrize("keep", [slice(1, 2), slice(1, 3)], ids=["and a current one", "only the former one"])
def test_doctor_does_not_commit_a_ledger_that_lost_events(standard, keep):
    a_former_remote_cut_from_the_file(standard, keep)
    before = ledger_place(standard)
    report = standard.doctor()
    assert ledger_place(standard) == before
    assert any("does not start with the ledger that is committed" in w and w.endswith("Nothing was recorded")
               for w in report.warnings)
    assert not any("remotes.jsonl: recorded" in i for i in report.info)
    git(standard.root, "checkout", "HEAD", "--", "remotes.jsonl")
    assert not any("remotes.jsonl" in w for w in standard.doctor().warnings)


@pytest.mark.parametrize("command", ["add", "doctor"])
def test_a_filter_that_drops_events_does_not_shorten_the_committed_ledger(standard, capsys, command):
    root, https = standard.root, "https://example.com/%s.git"
    for name in ("one", "two"):
        remotes.add(standard, name, https % name)
    remotes.remove(standard, "one")
    (root / ".git" / "info").mkdir(exist_ok=True)
    (root / ".git" / "info" / "attributes").write_text("remotes.jsonl filter=last\n", encoding="utf-8")
    git(root, "config", "filter.last.clean", "tail -n 1")
    before = committed_events(standard), git(root, "rev-parse", "HEAD"), (root / "remotes.jsonl").read_bytes()
    if command == "add":
        assert main(["--store", str(root), "remote", "add", "three", https % "three"]) != 0
        assert "Git has the remote, but" in capsys.readouterr().err
    else:
        git(root, "remote", "add", "three", https % "three")
        assert any("lacks 1 remote changes" in w and "nothing was committed" in w for w in standard.doctor().warnings)
    assert (committed_events(standard), git(root, "rev-parse", "HEAD"),
            (root / "remotes.jsonl").read_bytes()) == before
    git(root, "config", "--unset", "filter.last.clean")
    assert "remotes.jsonl: recorded added three" in standard.doctor().info
    assert committed_events(standard) == ["added", "added", "removed", "added"]


DROPS_ONE = ('f=$(cat); case "$f" in *byhand*) printf "%s\\n" "$f" | grep -v example.com/one.git;; '
             '*) printf "%s\\n" "$f";; esac')


def test_scrub_refuses_a_filter_that_drops_a_former_remote(standard, leaked, person):
    remotes.add(standard, "one", "https://example.com/one.git")
    remotes.remove(standard, "one")
    git(standard.root, "remote", "add", "byhand", "https://example.com/byhand.git")
    # It changes nothing until scrub adds a line, so git status is clean.
    use_filter(standard, DROPS_ONE)
    assert not git(standard.root, "status", "--porcelain").strip()
    before = ledger_place(standard)
    with pytest.raises(StoreError, match="Nothing was scrubbed.*what Git staged for remotes.jsonl"):
        standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert ledger_place(standard) == before
    assert PHONE_CLAIM.encode() in objects(standard.root)
    assert not git(standard.root, "status", "--porcelain").strip()
    # Nothing is left behind that stops the next try.
    git(standard.root, "config", "--remove-section", "filter.test")
    result = standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert {"one", "byhand"} <= {r["name"] for r in result.remotes}
    names = committed_names(standard)
    assert ("removed", "one") in names and names[-1] == ("added", "byhand")
    assert PHONE_CLAIM.encode() not in objects(standard.root)
    assert not git(standard.root, "status", "--porcelain").strip()


def test_scrub_stops_when_the_ledger_changes_while_the_person_is_asked(standard, leaked, person, monkeypatch):
    from tendmemory import person as p

    ledger, head = standard.root / "remotes.jsonl", git(standard.root, "rev-parse", "HEAD")

    def answer(prompt):
        ledger.write_bytes(ledger.read_bytes() + ledger_line("meanwhile"))
        return "rewrite-history"

    monkeypatch.setattr(p, "ask", answer)
    with pytest.raises(StoreError, match="changed while the person was asked"):
        standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert git(standard.root, "rev-parse", "HEAD") == head


def test_staged_events_are_not_lost_by_following_the_advice(standard):
    remotes.add(standard, "one", "https://example.com/one.git")
    ledger = standard.root / "remotes.jsonl"
    ledger.write_bytes(ledger.read_bytes() + ledger_line("staged"))
    git(standard.root, "add", "remotes.jsonl")
    ledger.write_bytes(b"")
    said = next(w for w in standard.doctor().warnings if w.startswith("remotes ledger"))
    assert "does not start with the ledger that is committed" in said and "Another version is staged" in said
    assert "git checkout" not in said


@pytest.mark.skipif(os.name == "nt", reason="Git tracks no file modes on Windows")
@pytest.mark.parametrize("command", ["add", "remove", "doctor"])
def test_a_changed_mode_is_not_committed_with_the_ledger(standard, capsys, command):
    root = standard.root
    remotes.add(standard, "one", "https://example.com/one.git")
    (root / "remotes.jsonl").chmod(0o755)
    before = ledger_place(standard)[:3]
    if command == "doctor":
        git(root, "remote", "add", "two", "https://example.com/two.git")
        assert any("a changed file mode" in w for w in standard.doctor().warnings)
    else:
        args = ["two", "https://example.com/two.git"] if command == "add" else ["one"]
        assert main(["--store", str(root), "remote", command, *args]) != 0
        assert "a changed file mode" in capsys.readouterr().err
    assert ledger_place(standard)[:3] == before and (root / "remotes.jsonl").stat().st_mode & 0o111


def test_a_config_unreadable_after_the_remote_is_added_says_the_remote_is_there(standard, monkeypatch, capsys):
    real, calls = remotes.differences, []

    def second_fails(*args, **kw):
        calls.append(args)
        if len(calls) == 2:
            raise StoreError("git cannot read the store's config")
        return real(*args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(remotes, "differences", second_fails)
        assert main(["--store", str(standard.root), "remote", "add", "one", "https://example.com/one.git"]) != 0
    said = capsys.readouterr().err
    assert "Git has the remote, but" in said and "git cannot read the store's config" in said
    assert git(standard.root, "remote").split() == ["one"]
    assert "remotes.jsonl: recorded added one" in standard.doctor().info
    assert committed_events(standard) == ["added"]


def test_a_ledger_that_cannot_be_read_is_not_an_empty_one(standard, monkeypatch, capsys):
    run, real, reads = lost_its_url(standard), remotes.read_text, []

    def once(path):
        reads.append(path)
        if len(reads) == 1:
            raise PermissionError("held by another program")
        return real(path)

    before = ledger_place(standard)
    monkeypatch.setattr(remotes, "read_text", once)
    assert main(run) != 0 and ledger_place(standard) == before
    assert "remotes.jsonl cannot be read" in capsys.readouterr().err
    assert main(run) == 0 and committed_events(standard) == ["added", "removed"]


def test_doctor_and_scrub_do_not_read_an_unreadable_ledger_as_empty(standard, leaked, person, monkeypatch):
    def fail(path):
        raise PermissionError("held by another program")

    before = ledger_place(standard)
    monkeypatch.setattr(remotes, "read_text", fail)
    assert any("remotes.jsonl cannot be read" in w for w in standard.doctor().warnings)
    with pytest.raises(StoreError, match="remotes.jsonl cannot be read"):
        standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert ledger_place(standard) == before


def test_a_staged_ledger_that_differs_from_the_file_is_not_lost(standard, capsys):
    run, ledger = lost_its_url(standard), standard.root / "remotes.jsonl"
    original = ledger.read_bytes()
    ledger.write_bytes(original + ledger_line("staged"))
    git(standard.root, "add", "remotes.jsonl")
    ledger.write_bytes(original + ledger_line("unstaged"))
    before = ledger_place(standard)
    assert main(run) != 0 and ledger_place(standard) == before
    assert "the staged remotes.jsonl is neither the committed one nor the file" in capsys.readouterr().err


A, B, C, X = (ledger_line(n) for n in "abcx")
# HEAD's ledger and the file: one state for each way they can relate.
RELATIONS = {"neither": (None, None), "only the file": (None, A), "only HEAD": (A + B, None), "same": (A + B, A + B),
             "extended": (A + B, A + B + C), "cut": (A + B, A), "different": (A + B, X + B),
             "unreadable": (A + B, OSError)}


def test_a_removal_is_refused_or_loses_nothing_in_every_ledger_state(standard):
    """Every relation above, with the index absent, as HEAD, as the file, and
    another ledger."""
    root, ledger, other = standard.root, standard.root / "remotes.jsonl", X
    git(root, "remote", "add", "out", "https://example.com/out.git")
    base, commits, index = git(root, "rev-parse", "HEAD").strip(), {}, {}
    for text in (None, A, A + B, A + B + C, X + B, other):
        if text is not None:
            ledger.write_bytes(text)
            git(root, "add", "remotes.jsonl")
            git(root, "commit", "-q", "-m", "test: a ledger")
        commits[text] = git(root, "rev-parse", "HEAD").strip()
        index[text] = (root / ".git" / "index").read_bytes()
        git(root, "reset", "-q", "--hard", base)
    config, removed = (root / ".git" / "config").read_bytes(), []
    branch = root / ".git" / git(root, "symbolic-ref", "HEAD").strip()
    for relation, (head, file) in RELATIONS.items():
        for staged in dict.fromkeys([None, head, None if file is OSError else file, other]):
            branch.write_text(commits[head] + "\n", encoding="utf-8")
            (root / ".git" / "index").write_bytes(index[staged])
            (root / ".git" / "config").write_bytes(config)
            ledger.unlink(missing_ok=True)
            if file is OSError:
                ledger.mkdir()
            elif file is not None:
                ledger.write_bytes(file)
            state = (relation, staged)
            try:
                remotes.remove(standard, "out")
            except StoreError:
                assert branch.read_text(encoding="utf-8").strip() == commits[head], state
                assert (root / ".git" / "index").read_bytes() == index[staged], state
                assert (root / ".git" / "config").read_bytes() == config, state
                assert ledger.is_dir() if file is OSError else (
                    ledger.read_bytes() if ledger.exists() else None) == file, state
            else:
                now, had = git(root, "show", "HEAD:remotes.jsonl").encode(), file or b""
                # Nothing HEAD, the index or the file held is lost.
                assert now.startswith(head or b"") and now.startswith(had) and now.startswith(staged or b""), state
                assert ledger.read_bytes() == now and staged in (head, file), state
                assert [(e["event"], e["name"]) for e in map(json.loads, now[len(had):].splitlines())] == [
                    ("added", "out"), ("removed", "out")], state
                assert not git(root, "status", "--porcelain").strip(), state
                assert b'"out"' not in (root / ".git" / "config").read_bytes(), state
                removed.append(state)
            if ledger.is_dir():
                ledger.rmdir()
    assert removed == [("neither", None), ("only the file", None), ("only the file", A), ("same", A + B),
                       ("extended", A + B), ("extended", A + B + C)]


def test_a_half_written_last_line_is_neither_joined_nor_dropped(standard, capsys):
    run, ledger = lost_its_url(standard), standard.root / "remotes.jsonl"
    original = ledger.read_bytes()
    ledger.write_bytes(original + ledger_line("half")[:30])
    before = ledger_place(standard)
    assert main(run) != 0 and ledger_place(standard) == before
    assert "an uncommitted line that is not a whole event" in capsys.readouterr().err
    # A whole event that lacks only its line ending stays an event of its own.
    ledger.write_bytes(original + ledger_line("whole").rstrip())
    assert main(run) == 0
    now = git(standard.root, "show", "HEAD:remotes.jsonl").encode()
    assert now.startswith(original + ledger_line("whole")) and ledger.read_bytes() == now
    assert json.loads(now.splitlines()[-1])["event"] == "removed"


@pytest.mark.parametrize("recorded", [True, False])
def test_a_line_another_program_adds_meanwhile_is_kept(standard, monkeypatch, capsys, recorded):
    git(standard.root, "remote", "add", "out", "https://example.com/out.git")
    if recorded:
        standard.doctor()
    real, ledger = remotes.append, standard.root / "remotes.jsonl"

    def append(store, new):
        with open(ledger, "ab") as fh:
            fh.write(ledger_line("other"))
        real(store, new)

    monkeypatch.setattr(remotes, "append", append)
    assert main(["--store", str(standard.root), "remote", "remove", "out"]) != 0
    assert ledger_line("other") in ledger.read_bytes() and git(standard.root, "remote").split() == ["out"]
    assert "could not be put back as it was (the file)" in capsys.readouterr().err


def test_a_committed_half_line_stays_and_does_not_stop_a_removal(standard):
    run, ledger = lost_its_url(standard), standard.root / "remotes.jsonl"
    text = ledger.read_bytes() + ledger_line("half")[:30]
    ledger.write_bytes(text)  # as an earlier version could commit it
    git(standard.root, "commit", "-q", "-m", "test: half a line", "--", "remotes.jsonl")
    assert main(run) == 0
    now = git(standard.root, "show", "HEAD:remotes.jsonl").encode()
    assert now.startswith(text + b"\n") and json.loads(now.splitlines()[-1])["event"] == "removed"


@pytest.mark.parametrize("part", ["index", "file"])
def test_an_incomplete_rollback_is_reported(standard, monkeypatch, capsys, part):
    run, lock = lost_its_url(standard), standard.root / ".git" / "index.lock"

    def commit(store, *args):
        git(store.root, "add", "remotes.jsonl")
        if part == "index":
            lock.write_text("", encoding="utf-8")
        raise StoreError("commit failed")

    def fail(*args):
        raise PermissionError("held by another program")

    with monkeypatch.context() as patch:
        patch.setattr(remotes, "_commit_staged", commit)
        if part == "file":
            patch.setattr(remotes.os, "truncate", fail)
        assert main(run) != 0
    said = capsys.readouterr().err
    assert "commit failed" in said and "could not be put back" in said
    assert ("its entry in the index" in said) == (part == "index") and ("(the file)" in said) == (part == "file")
    assert git(standard.root, "remote").split() == ["zbackup"]
    if part == "index":  # the next run says what to do, and then it works
        lock.unlink()
        assert main(run) != 0 and "`git reset -- remotes.jsonl`" in capsys.readouterr().err
        git(standard.root, "reset", "-q", "--", "remotes.jsonl")
    assert main(run) == 0 and committed_events(standard) == ["added", "removed"]


def test_a_remote_whose_name_starts_with_a_dash_can_be_removed(standard):
    git(standard.root, "config", "remote.-backup.url", "https://example.com/r.git")
    assert main(["--store", str(standard.root), "remote", "remove", "--", "-backup"]) == 0
    assert not git(standard.root, "remote").strip() and committed_events(standard) == ["added", "removed"]


def test_remote_add_succeeds_when_git_cannot_list_the_remotes_after_it(tmp_path, capsys, monkeypatch):
    from types import SimpleNamespace

    from tendmemory import store as store_module

    store = str(tmp_path / "mem")
    assert main(["init", store, "--scope", "private"]) == 0
    real = store_module._git
    monkeypatch.setattr(store_module, "_git", lambda root, *args, **kw: (
        SimpleNamespace(returncode=128, stdout="", stderr="") if args == ("remote",) else real(root, *args, **kw)))
    assert main(["--store", store, "remote", "add", "origin", "https://example.com/mem.git"]) == 0
    assert "warning: this store's scope is private, but git cannot list" in capsys.readouterr().err


@pytest.mark.parametrize("crlf_file", [False, True])
@pytest.mark.parametrize("setting", ["autocrlf=true", "autocrlf=input", "text=auto", "text eol=crlf", "text eol=lf",
                                     "-text"])
def test_line_endings_git_converts_do_not_stop_a_removal(standard, setting, crlf_file):
    remotes.add(standard, "one", "https://example.com/1.git")
    remotes.add(standard, "two", "https://example.com/2.git")
    ledger = standard.root / "remotes.jsonl"
    if setting.startswith("autocrlf"):  # a store made before it had .gitattributes
        git(standard.root, "rm", "-q", ".gitattributes")
        git(standard.root, "commit", "-q", "-m", "test: no attributes")
        git(standard.root, "config", "core.autocrlf", setting.split("=")[1])
    else:
        (standard.root / ".git" / "info").mkdir(exist_ok=True)
        (standard.root / ".git" / "info" / "attributes").write_text("remotes.jsonl %s\n" % setting, encoding="utf-8")
    if crlf_file:  # as a checkout leaves it, and then tendmem appends a line ending in LF
        ledger.write_bytes(ledger.read_bytes().replace(b"\n", b"\r\n"))
    for name in ("one", "two"):
        remotes.remove(standard, name)
    assert not git(standard.root, "remote").strip()
    committed = subprocess.run(["git", "-C", str(standard.root), "show", "HEAD:remotes.jsonl"],
                               capture_output=True, check=True).stdout
    assert (b"\r\n" in committed) == (crlf_file and setting == "-text")  # Git did convert the others
    assert [json.loads(row)["event"] for row in committed.splitlines()] == ["added", "added", "removed", "removed"]
    assert all(e["removed_at"] for e in remotes.ledger_state(standard))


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
            return subprocess.CompletedProcess(args, 1, "", "refused")
        return real(root, *args, **kw)

    monkeypatch.setattr(store_module, "_git", refuse)
    with pytest.raises(StoreError, match="could not remove the remote one"):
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


def test_doctor_warns_while_a_private_store_has_a_remote(standard):
    def warned():
        return [w for w in standard.doctor().warnings if "scope is private" in w]

    assert not warned()
    git(standard.root, "remote", "add", "backup", "https://example.com/mem.git")
    assert len(warned()) == 1 and "(backup)" in warned()[0] and "example.com" not in warned()[0]
    assert warned()  # still said once the ledger holds the remote
    git(standard.root, "remote", "remove", "backup")
    assert not warned()
    # A remote with only a push URL can still receive the store.
    git(standard.root, "config", "remote.out.pushurl", "https://example.com/mem.git")
    assert "(out)" in warned()[0]


def test_a_remote_name_holding_a_url_is_not_shown(standard):
    git(standard.root, "config", "remote.https://user:hunter2@example.com/r.url", "https://example.com/r.git")
    git(standard.root, "remote", "add", "backup", "https://example.com/mem.git")
    problem = remotes.private_problem(standard)
    assert "(backup, a name not shown here)" in problem and "hunter2" not in problem
    # The whole doctor pass: its report, the ledger it commits, and git history.
    report = standard.doctor()
    assert "hunter2" not in "\n".join(report.errors + report.warnings + report.info)
    ledger = (standard.root / remotes.LEDGER).read_text(encoding="utf-8")
    assert "hunter2" not in ledger and '"name":"(name not shown)"' in ledger and '"name":"backup"' in ledger
    assert "hunter2" not in git(standard.root, "log", "-p", "--all")
    assert not remotes.differences(standard, "doctor")  # recorded once, not at every pass


def test_a_hidden_name_is_not_a_digest_and_its_url_tells_it_apart(standard):
    git(standard.root, "config", "remote.https://example.com/\u2028hunter2.url", "https://example.com/r.git")
    assert "hunter2" not in remotes.private_problem(standard)
    git(standard.root, "config", "--remove-section", "remote.https://example.com/\u2028hunter2")
    names = ("backup copy", "backup.url https://example.com/private")
    for n, name in enumerate(names):
        git(standard.root, "config", "remote.%s.url" % name, "https://example.com/%d.git" % n)
    standard.doctor()
    state = [(e["name"], e["url"], e["removed_at"] is None) for e in remotes.ledger_state(standard)]
    assert state == [(remotes.HIDDEN, "https://example.com/%d.git" % n, True) for n in (0, 1)]
    # Nothing in the store lets a reader test a guess at the name.
    history = git(standard.root, "log", "-p", "--all")
    for name in names:
        assert name not in history and hashlib.sha256(name.encode()).hexdigest() not in history
    # Removing one closes that one only.
    git(standard.root, "remote", "remove", names[0])
    standard.doctor()
    assert [e["removed_at"] is None for e in remotes.ledger_state(standard)] == [False, True]
    assert not remotes.differences(standard, "doctor")


def test_two_hidden_names_with_one_url_are_counted(standard, capsys):
    for name in ("a b", "c d"):
        git(standard.root, "config", "remote.%s.url" % name, "https://example.com/same.git")
        git(standard.root, "config", "remote.%s.pushurl" % name, "https://example.com/%s.git" % name[0])
    git(standard.root, "config", "remote.out.pushurl", "https://example.com/out.git")
    standard.doctor()

    def still_there():
        assert not remotes.differences(standard, "doctor")
        assert not git(standard.root, "status", "--porcelain").strip()
        return [e["removed_at"] is None for e in remotes.ledger_state(standard)]

    assert still_there() == [True, True]
    assert main(["--store", str(standard.root), "remote", "remove", "a b"]) == 0
    assert git(standard.root, "remote").split("\n")[:-1] == ["c d", "out"]
    assert sorted(still_there()) == [False, True]
    # Only a push URL: the ledger never held it, and removing it is no failure.
    capsys.readouterr()
    assert main(["--store", str(standard.root), "remote", "remove", "out"]) == 0
    assert "does not hold it" in capsys.readouterr().out  # and it does not claim a record
    assert main(["--store", str(standard.root), "remote", "remove", "c d"]) == 0
    assert still_there() == [False, False] and not git(standard.root, "remote").strip()


@pytest.mark.parametrize("name, doctor_first, says", [
    ("origin", False, "keeps it as a former remote"),
    ("origin", True, "keeps it as a former remote"),  # doctor already recorded the URL as removed
    ("a b", False, "may not hold it"),  # its entry cannot be told from another hidden remote's
])
def test_a_recorded_remote_that_lost_its_url_is_not_called_unrecorded(standard, capsys, name, doctor_first, says):
    git(standard.root, "config", "remote.%s.url" % name, "https://example.com/r.git")
    git(standard.root, "config", "remote.%s.pushurl" % name, "https://example.com/p.git")
    standard.doctor()
    git(standard.root, "config", "--unset", "remote.%s.url" % name)
    if doctor_first:
        standard.doctor()
    capsys.readouterr()
    assert main(["--store", str(standard.root), "remote", "remove", name]) == 0
    assert says in capsys.readouterr().out
    entry, = remotes.ledger_state(standard)
    assert entry["removed_at"] and not git(standard.root, "remote").strip()


def test_removing_a_hidden_remote_doctor_never_saw_records_it(standard, capsys):
    git(standard.root, "config", "remote.a b.url", "https://example.com/r.git")
    assert main(["--store", str(standard.root), "remote", "remove", "a b"]) == 0
    assert "keeps it as a former remote" in capsys.readouterr().out
    entry, = remotes.ledger_state(standard)
    assert (entry["name"], entry["url"]) == (remotes.HIDDEN, "https://example.com/r.git") and entry["removed_at"]
    assert not git(standard.root, "remote").strip() and not git(standard.root, "status", "--porcelain").strip()


def test_a_hand_set_name_in_an_older_ledger_keeps_its_history(standard):
    # An older version recorded every name as given.
    git(standard.root, "config", "remote.backup copy.url", "https://example.com/r.git")
    remotes.append(standard, [{"event": "added", "name": "backup copy", "url": "https://example.com/r.git",
                               "at": "2026-01-01T00:00:00Z", "via": "doctor"}])
    assert not remotes.differences(standard, "doctor")
    entry, = remotes.ledger_state(standard)
    assert (entry["name"], entry["added_at"], entry["removed_at"]) == (remotes.HIDDEN, "2026-01-01T00:00:00Z", None)
    assert main(["--store", str(standard.root), "remote", "remove", "backup copy"]) == 0
    assert not git(standard.root, "remote").strip()
    assert remotes.ledger_state(standard)[0]["removed_at"]


def test_a_credential_shaped_name_reaches_no_commit_or_output(standard, capsys):
    name = "ghp_" + "a1B2" * 9
    run = ["--store", str(standard.root), "remote"]
    head = git(standard.root, "rev-parse", "HEAD")
    assert main(run + ["add", name, "https://example.com/r.git"]) != 0
    assert git(standard.root, "rev-parse", "HEAD") == head and not git(standard.root, "remote").strip()
    assert main(run + ["remove", name]) != 0  # git's own error would repeat it
    # Set by hand: it can still be removed, and its name is not shown.
    git(standard.root, "remote", "add", name, "https://example.com/r.git")
    standard.doctor()
    assert main(run + ["remove", name]) == 0
    assert not git(standard.root, "remote").strip()
    assert main(run + ["list"]) == 0
    shown = capsys.readouterr()
    assert name not in shown.out + shown.err and remotes.sanitize_name(name) in shown.out
    assert name not in git(standard.root, "log", "-p", "--all")


def test_an_undecodable_remote_name_is_reported(standard, monkeypatch):
    from tendmemory import store as store_module

    def undecodable(root, *args, **kw):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(store_module, "_git", undecodable)
    assert "cannot list its remotes" in remotes.private_problem(standard)
    with pytest.raises(StoreError, match="was not compared"):
        remotes.configured(standard)


def test_add_refuses_before_git_adds_what_it_cannot_record(standard, monkeypatch):
    from tendmemory import store as store_module
    real = store_module._git

    def undecodable(root, *args, **kw):
        if args[0] == "config" and args[-1].startswith("^remote"):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        return real(root, *args, **kw)

    monkeypatch.setattr(store_module, "_git", undecodable)
    with pytest.raises(StoreError, match="was not compared"):
        remotes.add(standard, "backup", "https://example.com/r.git")
    assert not git(standard.root, "remote").strip()


def test_a_store_without_a_repository_is_not_given_another_ones_remotes(tmp_path):
    store, _ = Store.init(tmp_path / "mem")
    (store.root / ".git").rename(tmp_path / "gone")
    git(tmp_path, "init", "-q")
    git(tmp_path, "remote", "add", "elsewhere", "https://example.com/other.git")
    assert remotes.private_problem(store) is None


def test_the_receipt_gives_no_address_and_no_push_command(standard, leaked, person, monkeypatch, capsys):
    git(standard.root, "remote", "add", "scp", "alice@example.com:private/r.git")
    for url in ("https://user:hunter2@example.com/a.git", "https://example.com/b.git"):
        git(standard.root, "remote", "set-url", "--add", "--push", "scp", url)
    git(standard.root, "config", "url.https://elsewhere.example/.pushInsteadOf", "https://example.com/")
    asked = []
    from tendmemory import person as p
    monkeypatch.setattr(p, "show", asked.append)
    capsys.readouterr()
    assert main(["--store", str(standard.root), "scrub", leaked["x"], "--rewrite-history",
                 "--confirm-as-person"]) == 0
    receipt = json.loads(read_text(max((standard.root / "receipts").glob("*scrub*"))))
    assert {r["name"] for r in receipt["remotes"]} == {"origin", "old", "side", "scp"}
    assert asked
    for text in (json.dumps(receipt), "\n".join(asked), capsys.readouterr().out):
        assert "example" not in text.replace("for example", "") and "hunter2" not in text and "alice" not in text
        assert not [r for r in ("origin.git", "old.git", "side.git") if r in text]
        assert "ls-remote" not in text and "--force" not in text
        assert [part for part in text.split("`") if part.startswith("git push")] == ["git push --dry-run NAME"]
        assert "lists for that remote is unaccounted for. Push only if every place already held" in text
        assert "changed only this copy" in text and "Change any password or key" in text


def test_a_dry_run_shows_where_git_would_push_and_changes_nothing(tmp_path):
    """What the receipt tells a person to rely on, for each setting that moves a push."""
    work = tmp_path / "work"
    git(tmp_path, "init", "-q", "-b", "main", str(work))
    git(work, "commit", "-q", "--allow-empty", "-m", "old")
    private, public, other = ((tmp_path / n).as_posix() for n in ("private.git", "public.git", "other.git"))
    for repo in (private, public, other):
        git(tmp_path, "init", "-q", "--bare", repo)
        git(work, "push", "-q", repo, "main")
    git(work, "commit", "-q", "--amend", "--allow-empty", "-m", "rewritten")
    for name in ("fetch", "separate", "several", "explicit"):
        git(work, "remote", "add", name, private)
    git(work, "config", "remote.separate.pushurl", public)
    for repo in (private, public):
        git(work, "config", "--add", "remote.several.pushurl", repo)
    git(work, "config", "remote.explicit.pushurl", private)

    def places(name):
        # git rejects the rewritten history here, and still says where it asked.
        done = subprocess.run(["git", "-C", str(work), "push", "--dry-run", name, "main"],
                              capture_output=True, text=True, encoding="utf-8")
        return [row[3:] for row in done.stderr.splitlines() if row.startswith("To ")]

    before = [git(repo, "show-ref") for repo in (private, public, other)]
    assert (places("fetch"), places("separate"), places("several")) == ([private], [public], [private, public])
    # A place it cannot reach, or one already up to date, has no such line. `git remote -v` lists both.
    gone = (tmp_path / "gone.git").as_posix()
    git(work, "remote", "add", "partial", private)
    for repo in (private, other, gone):
        git(work, "config", "--add", "remote.partial.pushurl", repo)
    git(work, "push", "-q", "--force", other, "main")
    before[2] = git(other, "show-ref")
    assert places("partial") == [private]
    listed = [row.split()[1] for row in git(work, "remote", "-v").splitlines()
              if row.startswith("partial") and row.endswith("(push)")]
    assert listed == [private, other, gone]
    git(work, "config", "url.%s.pushInsteadOf" % other, private)
    git(work, "commit", "-q", "--amend", "--allow-empty", "-m", "rewritten again")
    assert (places("fetch"), places("explicit")) == ([other], [private])  # git skips it for an explicit push URL
    git(work, "config", "url.%s.insteadOf" % other, public)
    assert (places("separate"), places("several")) == ([other], [private, other])
    assert [git(repo, "show-ref") for repo in (private, public, other)] == before


def test_the_receipt_says_what_its_remote_list_does_not_cover(standard, leaked, person):
    receipt = json.loads(read_text(standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True).receipt))
    note, = [r for r in receipt["residue"] if "does not cover" in r]
    assert all(s in note for s in ("a remote with several", "push URLs", ".git/remotes", ".git/branches", "push straight to a URL"))


def test_an_unsafe_name_already_in_the_ledger_is_not_repeated(standard):
    name = "https://user:hunter2@example.com/r"
    git(standard.root, "config", "remote.%s.url" % name, "https://example.com/r.git")
    remotes.append(standard, [{"event": "added", "name": name, "url": "https://example.com/r.git",
                               "at": "2026-01-01T00:00:00Z", "via": "doctor"}])
    assert not remotes.differences(standard, "doctor")
    git(standard.root, "config", "--remove-section", "remote.%s" % name)
    event, = remotes.differences(standard, "doctor")
    assert event["event"] == "removed" and "hunter2" not in json.dumps(event)


def test_a_config_git_cannot_read_never_marks_a_remote_removed(standard, monkeypatch):
    from types import SimpleNamespace

    from tendmemory import store as store_module

    git(standard.root, "remote", "add", "backup", "https://example.com/mem.git")
    standard.doctor()
    before = (standard.root / remotes.LEDGER).read_bytes()
    real = store_module._git
    monkeypatch.setattr(store_module, "_git", lambda root, *args, **kw: (
        SimpleNamespace(returncode=128, stdout="", stderr="") if "--get-regexp" in args
        else real(root, *args, **kw)))
    assert any("cannot read the store's remotes" in w for w in standard.doctor().warnings)
    assert (standard.root / remotes.LEDGER).read_bytes() == before


@pytest.mark.parametrize("recorded", [False, True])
def test_a_remote_whose_address_cannot_be_read_is_not_removed(standard, monkeypatch, recorded):
    from types import SimpleNamespace

    from tendmemory import store as store_module

    git(standard.root, "remote", "add", "backup", "https://example.com/mem.git")
    if recorded:
        standard.doctor()
    ledger, head = remotes.events(standard), git(standard.root, "rev-parse", "HEAD")
    real = store_module._git
    for failing in (1, 2):  # it reads the address twice, and either read can fail
        seen = 0

        def flaky(root, *args, **kw):
            nonlocal seen
            if args[0] == "config" and "url" in args[-1]:
                seen += 1
                if seen == failing:
                    return SimpleNamespace(returncode=128, stdout="", stderr="")
            return real(root, *args, **kw)

        with monkeypatch.context() as patch:
            patch.setattr(store_module, "_git", flaky)
            with pytest.raises(StoreError, match="cannot read the store's remotes"):
                remotes.remove(standard, "backup")
        assert git(standard.root, "remote").split() == ["backup"]
        assert remotes.events(standard) == ledger and git(standard.root, "rev-parse", "HEAD") == head
    remotes.remove(standard, "backup")
    assert remotes.ledger_state(standard)[-1]["removed_at"]


def test_remotes_git_cannot_list_are_reported_not_assumed_absent(standard, monkeypatch):
    from types import SimpleNamespace

    from tendmemory import store as store_module

    real = store_module._git
    monkeypatch.setattr(store_module, "_git", lambda root, *args, **kw: (
        SimpleNamespace(returncode=128, stdout="", stderr="") if args == ("remote",) else real(root, *args, **kw)))
    assert "cannot list its remotes" in remotes.private_problem(standard)


@pytest.mark.parametrize("scope", ["private", "project"])
def test_remote_add_warns_only_on_a_private_store(tmp_path, capsys, scope):
    store = str(tmp_path / "mem")
    assert main(["init", store, "--scope", scope]) == 0
    capsys.readouterr()
    assert main(["--store", store, "remote", "add", "origin", "https://example.com/mem.git"]) == 0
    assert ("scope is private" in capsys.readouterr().err) == (scope == "private")
    assert main(["--store", store, "doctor"]) == 0
    assert ("scope is private" in capsys.readouterr().out) == (scope == "private")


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
