"""The eval-only attestation path (choice 65).

Fixture records carry pinned content: a confirmation and session quotes a
person would attest. The eval restores them without a person through
`Store._attest_pinned`, which writes the same receipts `attest` writes and
leaves the record files as they are. It is not a CLI command and nothing in
the package calls it except the eval support module.
"""
import json
from pathlib import Path

import pytest

from conftest import git, hand_write, make_repo, use_checkout
from tendmemory import person
from tendmemory.spans import span_digest
from tendmemory.store import CaptureRejected, Store, StoreError

QUOTE = "Use squash merges for documentation-only pull requests."


@pytest.fixture
def standard(tmp_path, clock):
    """A store the eval support module would make: origin eval-fixture."""
    store, _ = Store.init(tmp_path / "eval-store", profile="standard", clock=clock, runtime="eval",
                          _origin="eval-fixture")
    return store


def pin(store, rids, tmp_path_name="fixrepo"):
    """A fixture repository holding each record's current bytes, as
    (commit, repo, {id: path})."""
    repo_path = store.root.parent / tmp_path_name
    files = {"eval/fixtures/%s.md" % rid: (store.root / "records" / (rid + ".md")).read_text(encoding="utf-8")
             for rid in rids}
    repo = use_checkout(make_repo(repo_path, files))
    return git(repo, "rev-parse", "HEAD").strip(), repo, {rid: "eval/fixtures/%s.md" % rid for rid in rids}


def attest_pinned(store, rids):
    commit, repo, paths = pin(store, rids)
    store._attest_pinned(list(rids), fixture_commit=commit, fixture_repo=repo, fixture_paths=paths)
    return commit


def said(store, rid="docs-prs-squash-merge", claim=QUOTE, confirmation=None, ref="session:2026-11-14-a/turn-5",
         principal="owner"):
    record = {
        "schema_version": 1, "id": rid, "type": "semantic", "mode": "value",
        "subject": "workflow/merging/" + rid, "claim": claim, "stance": "asserted",
        "scope": {"level": "private", "name": "owner"}, "status": "active", "valid_from": "2026-11-14",
        "recorded_at": "2026-11-14T15:00:00Z",
        "sources": [{"ref": ref, "authority": "principal_statement", "observed_at": "2026-11-14T14:58:00Z",
                     "quote": QUOTE, "sha256": span_digest(QUOTE)}],
        "authority": "principal_statement",
        "invalidated_if": [{"kind": "principal_revokes", "detail": "The owner withdraws it."}],
        "review": {"volatility": "static", "consequence": "medium", "next_review": "2027-11-14"},
        "created_by": {"runtime": "eval-fixture", "principal": principal},
    }
    if confirmation:
        record["confirmation"] = confirmation
    hand_write(store, "records", record, commit=True)
    return rid


@pytest.fixture
def nobody_at_terminal(monkeypatch):
    def refuse(prompt):
        raise AssertionError("the eval path must not ask a person")

    monkeypatch.setattr(person, "is_interactive", lambda: False)
    monkeypatch.setattr(person, "ask", refuse)


def attest_receipts(store):
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((store.root / "receipts").glob("*-attest.json"))]


def test_pinned_attestation_writes_the_receipts_attest_writes(standard, nobody_at_terminal):
    verbatim = said(standard)
    conf = {"by": "owner", "at": "2026-11-14T15:00:00Z"}
    reworded = said(standard, "docs-prs-squash-merge-rule", claim="Squash-merge pull requests that change only "
                    "documentation.", confirmation=conf)
    files = {rid: (standard.root / "records" / (rid + ".md")).read_bytes() for rid in (verbatim, reworded)}
    assert standard.get(verbatim).record is None and standard.get(reworded).record is None
    commit, repo, paths = pin(standard, [verbatim, reworded])
    result = standard._attest_pinned([verbatim, reworded], fixture_commit=commit, fixture_repo=repo,
                                     fixture_paths=paths)
    assert [r["id"] for r in result] == [verbatim, reworded]
    assert standard.get(verbatim).authority == "principal_statement"
    assert standard.get(reworded).authority == "principal_statement"
    # Pinned content is not rewritten: the fixture's own confirmation is bound.
    for rid, data in files.items():
        assert (standard.root / "records" / (rid + ".md")).read_bytes() == data
    by_id = {r["id"]: r for r in attest_receipts(standard)}
    assert by_id[verbatim]["by"] == "owner" and by_id[verbatim]["fixture_commit"] == commit
    assert by_id[verbatim]["statements"] == [{"ref": "session:2026-11-14-a/turn-5", "quote_sha256": span_digest(QUOTE)}]
    assert "confirmation" not in by_id[verbatim]
    assert by_id[reworded]["confirmation"] == conf


def test_pinned_attestation_needs_a_pinned_confirmation_to_confirm(standard, nobody_at_terminal):
    rid = said(standard, "reworded", claim="Squash-merge pull requests that change only documentation.")
    with pytest.raises(StoreError, match="pinned confirmation"):
        attest_pinned(standard, [rid])
    assert attest_receipts(standard) == []


def test_pinned_attestation_binds_only_the_store_principal(standard, nobody_at_terminal):
    rid = said(standard, principal="someone-else")
    with pytest.raises(StoreError, match="principal"):
        attest_pinned(standard, [rid])
    rid2 = said(standard, "other-conf", claim="Squash-merge docs PRs.",
                confirmation={"by": "someone-else", "at": "2026-11-14T15:00:00Z"})
    with pytest.raises(StoreError, match="principal"):
        commit, repo, paths = pin(standard, [rid2], "fixrepo2")
        standard._attest_pinned([rid2], fixture_commit=commit, fixture_repo=repo, fixture_paths=paths)
    assert attest_receipts(standard) == []


@pytest.mark.parametrize("commit", [None, "", "not-a-commit", "ABC", "g" * 40, 7])
def test_pinned_attestation_names_the_fixture_commit(standard, nobody_at_terminal, commit):
    rid = said(standard)
    with pytest.raises(StoreError, match="fixture commit"):
        standard._attest_pinned([rid], fixture_commit=commit, fixture_repo=standard.root,
                                fixture_paths={rid: "records/%s.md" % rid})


def test_pinned_attestation_never_raises_what_cannot_verify(standard, nobody_at_terminal):
    # A selected source the kernel cannot read keeps the record below its
    # stored class: nothing is written, for any of the ids.
    good = said(standard)
    bad = "two-sources"
    said(standard, bad, confirmation={"by": "owner", "at": "2026-11-14T15:00:00Z"})
    path = standard.root / "records" / (bad + ".md")
    text = path.read_text(encoding="utf-8").replace(
        "sources:\n", "sources:\n  - ref: ops/approvals.md\n    authority: system_of_record\n"
        "    quote: Source of record.\n    sha256: %s\n" % span_digest("Source of record."), 1)
    path.write_text(text, encoding="utf-8", newline="\n")
    with pytest.raises(CaptureRejected):
        attest_pinned(standard, [good, bad])
    assert attest_receipts(standard) == []
    assert standard.get(good).record is None


def test_pinned_attestation_is_not_a_public_path():
    # No CLI command, and nothing in the package but the eval support module calls it.
    src = Path(__file__).resolve().parents[1] / "src" / "tendmemory"
    callers = sorted(p.name for p in src.glob("*.py") if "_attest_pinned" in p.read_text(encoding="utf-8"))
    assert set(callers) <= {"store.py", "evalsupport.py"}, callers
    from tendmemory.cli import build_parser

    assert "pinned" not in build_parser().format_help()
