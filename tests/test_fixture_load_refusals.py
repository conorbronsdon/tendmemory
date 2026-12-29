"""Refusals on the eval-only fixture load path (issue #50 follow-ups).

restore_fixture writes committed fixture blobs verbatim and points the store
at the fixture's sources/ in this checkout. These tests pin the refusals that
keep that path to committed content: a record with no scope of its own, a
sources/ entry that is not a regular file, a file in sources/ that is not in
the commit, and a verbatim restore that would have to drop a confirmation.
"""
import re
import subprocess

import pytest

from conftest import git, make_repo
from tendmemory import evalsupport, restore
from tendmemory.export import bundle_from_texts
from tendmemory.store import Store, StoreError

FIXTURE = "vendor-approval/value"


def _without_scope(text: str) -> str:
    # Drop the top-level `scope:` mapping from the frontmatter.
    out = re.sub(r"(?m)^scope:\n(?:[ ]+.*\n)+", "", text, count=1)
    assert out != text, "the fixture record no longer carries a scope block"
    return out


def test_a_verbatim_plan_refuses_a_record_without_its_own_scope(tmp_path):
    pinned = evalsupport.pinned_fixture(FIXTURE)
    rel = sorted(pinned)[0]
    pinned[rel] = _without_scope(pinned[rel])
    bundle = restore.read_bundle(bundle_from_texts(sorted(pinned.items()), scope=evalsupport.DEFAULT_SCOPE))
    store, _ = Store.init(tmp_path / "s", profile="standard")
    with pytest.raises(restore.RestoreRefused, match="must carry its own scope"):
        restore.plan(bundle, store.config, "2026-12-01T00:00:00Z", verbatim=True)
    # The ordinary restore gives such a record the exporting store's scope.
    planned = restore.plan(bundle, store.config, "2026-12-01T00:00:00Z", verbatim=False)
    assert any("scope" in p.rewritten for p in planned)


def test_a_verbatim_restore_must_accept_confirmations(tmp_path):
    store, _ = Store.init(tmp_path / "s", profile="standard")
    bundle = evalsupport.fixture_bundle(FIXTURE)
    with pytest.raises(restore.RestoreRefused, match="must accept the bundled confirmations"):
        restore._restore(store, bundle, approve=None, accept_confirmations=False, fixture=FIXTURE,
                         verbatim=True)
    assert not list((store.root / "records").glob("*.md"))


def _fake_git(monkeypatch, answers):
    """Answer selected evalsupport git calls; pass the rest through."""
    real = evalsupport._git_out

    def fake(*args):
        for prefix, stdout in answers.items():
            if args[:len(prefix)] == prefix:
                return subprocess.CompletedProcess(["git", *args], 0, stdout, b"")
        return real(*args)

    monkeypatch.setattr(evalsupport, "_git_out", fake)


def test_pinned_sources_refuses_a_link_in_the_committed_tree(monkeypatch):
    base = "eval/fixtures/vendor-approval"
    link = "120000 blob %s\t%s/sources/ops/approvals.md\0" % ("0" * 40, base)
    _fake_git(monkeypatch, {("ls-tree",): link.encode("utf-8")})
    with pytest.raises(StoreError, match="not a regular file"):
        evalsupport.pinned_sources(base, evalsupport.head_commit())


def test_pinned_sources_refuses_a_submodule_in_the_committed_tree(monkeypatch):
    base = "eval/fixtures/vendor-approval"
    gitlink = "160000 commit %s\t%s/sources/vendored\0" % ("0" * 40, base)
    _fake_git(monkeypatch, {("ls-tree",): gitlink.encode("utf-8")})
    with pytest.raises(StoreError, match="not a regular file"):
        evalsupport.pinned_sources(base, evalsupport.head_commit())


BASE = "eval/fixtures/demo"


@pytest.fixture
def fixture_repo(tmp_path, monkeypatch):
    """A repository with one committed fixture source, standing in for this
    checkout, so staging and ignoring files never touches the real index."""
    repo = make_repo(tmp_path / "repo", {BASE + "/sources/ops/approvals.md": "| a | b |\n"})
    monkeypatch.setattr(evalsupport, "REPO", repo)
    return repo


def test_pinned_sources_accepts_exactly_the_committed_files(fixture_repo):
    commit = evalsupport.head_commit()
    assert evalsupport.pinned_sources(BASE, commit) == [BASE + "/sources/ops/approvals.md"]


@pytest.mark.parametrize("how", ["untracked", "staged", "ignored"])
def test_pinned_sources_refuses_a_file_that_is_not_in_the_commit(fixture_repo, how):
    commit = evalsupport.head_commit()
    planted = fixture_repo / BASE / "sources" / "ops" / "planted.md"
    planted.write_text("| a | planted |\n", encoding="utf-8")
    if how == "staged":
        git(fixture_repo, "add", "--", planted.relative_to(fixture_repo).as_posix())
    elif how == "ignored":
        (fixture_repo / ".gitignore").write_text("planted.md\n", encoding="utf-8")
    with pytest.raises(StoreError, match="not in the committed tree"):
        evalsupport.pinned_sources(BASE, commit)


def test_pinned_sources_refuses_a_directory_it_cannot_list(fixture_repo, monkeypatch):
    commit = evalsupport.head_commit()

    def walk(top, onerror=None, **_kw):
        onerror(PermissionError(13, "denied", str(top)))
        return iter(())

    monkeypatch.setattr(evalsupport.os, "walk", walk)
    with pytest.raises(StoreError, match="cannot be listed in full"):
        evalsupport.pinned_sources(BASE, commit)


def test_restore_fixture_refuses_planted_sources_and_leaves_nothing(tmp_path, monkeypatch):
    real = evalsupport._on_disk
    monkeypatch.setattr(evalsupport, "_on_disk",
                        lambda rel: real(rel) + [rel + "/ops/planted.md"])
    with pytest.raises(StoreError, match="not in the committed tree"):
        evalsupport.restore_fixture(tmp_path / "fx", FIXTURE)
    assert not (tmp_path / "fx").exists()


def test_a_sources_yaml_that_differs_from_the_commit_is_refused(tmp_path, monkeypatch):
    real = evalsupport._same_here
    seen = []

    def edited(rel, committed):
        if rel.endswith("/sources.yaml"):
            seen.append(rel)
            return False
        return real(rel, committed)

    monkeypatch.setattr(evalsupport, "_same_here", edited)
    with pytest.raises(StoreError, match="sources.yaml does not match the committed tree"):
        evalsupport.restore_fixture(tmp_path / "fx", "vendor-approval/value")
    assert seen and not (tmp_path / "fx").exists()


def test_a_working_copy_is_compared_with_the_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(evalsupport, "REPO", tmp_path)
    assert evalsupport._same_here("sources.yaml", None) and not evalsupport._same_here("sources.yaml", b"a\n")
    (tmp_path / "sources.yaml").write_bytes(b"a\r\n")
    assert evalsupport._same_here("sources.yaml", b"a\n")
    assert not evalsupport._same_here("sources.yaml", b"b\n") and not evalsupport._same_here("sources.yaml", None)


def test_parents_are_attested_before_their_children():
    def text(*parents):
        return "---\nid: x\nderived_from: [%s]\n---\n" % ", ".join(parents)

    assert evalsupport._parents_first({"a": text("z"), "b": text(), "m": text("a", "gone"), "z": text("y"), "y": text()}
                                      ) == ["y", "z", "a", "b", "m"]
    assert sorted(evalsupport._parents_first({"a": text("b"), "b": text("a")})) == ["a", "b"]  # a cycle ends


def test_a_fixture_record_without_its_own_scope_is_refused(standard):
    from tendmemory.recordfile import render_record_file, split_record_file

    texts = {}
    for path, text in evalsupport.pinned_fixture("vendor-approval/value").items():
        record, body = split_record_file(text)
        record.pop("scope", None)
        texts[path] = render_record_file(record, body)
    bundle = bundle_from_texts(sorted(texts.items()), scope=evalsupport.DEFAULT_SCOPE)
    at = "2026-12-07T12:00:00Z"
    assert restore.plan(bundle, standard.config, at)  # an ordinary restore gives it the exporter's
    with pytest.raises(StoreError, match="must carry its own scope"):
        restore.plan(bundle, standard.config, at, verbatim=True)
