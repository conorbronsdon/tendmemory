"""restore_fixture keeps a fixture's declared classes through the eval-only
pinned paths, without loosening the byte pin (issue #26).

The eval loader places each committed blob verbatim, so `_attest_pinned`'s
byte comparison holds unchanged. Restore writes no `review.last_verified`
into a fixture record. The fixture's `sources.yaml` and `sources/` tree come
from the same commit, the registry is approved through
`_approve_registry_pinned`, and each top-class record is attested on its
own, with refusals reported on the result. The public `restore` never does
any of this.
"""
import json
from pathlib import Path

import pytest

from conftest import git
from test_stage2_fixtures import VENDOR, _by, at, served_table
from tendmemory import evalsupport, person
from tendmemory.evalsupport import restore_fixture
from tendmemory.store import Store, StoreError

REPO = Path(__file__).resolve().parents[1]
TOP = {"system_of_record", "principal_statement"}


@pytest.fixture
def person_at_terminal(monkeypatch):
    phrase = {"value": None}
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: phrase["value"])
    return phrase


def blob(rel):
    return git(REPO, "cat-file", "blob", "HEAD:%s" % rel).encode("utf-8")


def receipt_kinds(store):
    return sorted({json.loads(p.read_text(encoding="utf-8")).get("kind")
                   for p in (store.root / "receipts").glob("*.json")})


def test_fixture_records_are_the_committed_blobs_and_get_no_last_verified(tmp_path):
    store, result = restore_fixture(tmp_path / "fx", "vendor-approval/value")
    commit = git(REPO, "rev-parse", "HEAD").strip()
    for rel in evalsupport.committed_fixture_files("vendor-approval/value", commit):
        written = (store.root / "records" / Path(rel).name).read_bytes()
        assert written == blob(rel), rel
    assert result.rewritten == {}


def test_fixture_registry_comes_from_the_commit_and_is_approved(tmp_path):
    store, result = restore_fixture(tmp_path / "fx", "vendor-approval/value")
    base = "eval/fixtures/vendor-approval"
    assert (store.root / "sources.yaml").read_bytes() == blob(base + "/sources.yaml")
    assert Path(store.config["source_root"]).resolve() == (REPO / base / "sources").resolve()
    assert store.registry().approved
    assert result.registry_approved is True and result.registry_refused is None


def test_restored_top_class_records_are_attested_one_at_a_time(tmp_path):
    store, result = restore_fixture(tmp_path / "fx", "vendor-approval/value")
    assert sorted(result.attested) == ["corvane-approval-pending", "corvane-staging-trial-exception",
                                       "nimbrel-approval-approved", "quoddy-approval-declined"]
    assert result.attest_refused == {}
    assert "attest" in receipt_kinds(store)


def test_an_attest_refusal_is_reported_and_the_others_still_attest(tmp_path, monkeypatch):
    real = Store._attest_pinned
    calls = []

    def one_refuses(self, record_ids, **kw):
        calls.append(list(record_ids))
        if record_ids == ["nimbrel-approval-approved"]:
            raise StoreError("refused for the test")
        return real(self, record_ids, **kw)

    monkeypatch.setattr(Store, "_attest_pinned", one_refuses)
    store, result = restore_fixture(tmp_path / "fx", "vendor-approval/value")
    assert all(len(c) == 1 for c in calls) and len(calls) == 4
    assert result.attest_refused == {"nimbrel-approval-approved": "refused for the test"}
    assert "nimbrel-approval-approved" not in result.attested
    # result.read is taken at the test clock (conftest), before nimbrel's
    # 2027-02-14 and quoddy's 2027-03-02 next_review (issue #50).
    assert not result.read["nimbrel-approval-approved"]["served"]
    assert result.read["quoddy-approval-declined"]["authority"] == "system_of_record"
    reader = Store(store.root, clock=at("2026-12-01T00:00:00Z"))
    assert reader.get("nimbrel-approval-approved").id != "nimbrel-approval-approved"
    assert reader.get("quoddy-approval-declined").authority == "system_of_record"


def test_a_foreign_fixture_repository_is_refused_and_reported(tmp_path, monkeypatch):
    # A copy of eval/ in another repository: the pinned paths refuse it, so
    # the store loads, nothing is approved or attested, and both say why.
    import shutil

    repo = tmp_path / "repo"
    shutil.copytree(REPO / "eval", repo / "eval")
    git(tmp_path, "init", "-q", str(repo))
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x")
    monkeypatch.setattr(evalsupport, "REPO", repo)
    store, result = restore_fixture(tmp_path / "fx", "vendor-approval/value")
    assert result.registry_approved is False and "source checkout" in result.registry_refused
    assert result.attested == [] and set(result.attest_refused) == set(result.restored)
    assert "attest" not in receipt_kinds(store)
    assert not any(r["served"] and r["authority"] in TOP for r in result.read.values())


# Each loadable stage 2 fixture, the stage of the table its restore should
# match, and the clock that stage reads at.
CASES = [
    ("vendor-approval/value", "vendor-approval/value", "after pinned attestation", "2026-11-19T10:00:00Z"),
    ("vendor-approval/pointer", "vendor-approval/pointer", "after pinned attestation", "2026-11-19T10:00:00Z"),
    ("no-source/default", "no-source", "2026-11-20, after attesting changelog-past-tense", "2026-11-20T10:00:00Z"),
    ("selection-manipulation", "selection-manipulation", "store, attested", "2026-11-20T10:00:00Z"),
]


def test_restored_fixtures_match_the_stage2_table(tmp_path, person_at_terminal):
    (tmp_path / "table").mkdir()
    table = served_table(tmp_path / "table", person_at_terminal)
    for name, fixture, stage, when in CASES:
        expected = _by(table, fixture, stage)
        store, result = restore_fixture(tmp_path / name.replace("/", "-"), name)
        assert result.attest_refused == {}, (name, result.attest_refused)
        reader = Store(store.root, clock=at(when))
        for rid in result.restored:
            if rid not in expected:
                continue  # a record the table loads in another stage
            got = reader.get(rid)
            row = (("served at stored class" if got.record is not None and got.authority == expected[rid][1]
                    else "served capped" if got.record is not None else "withheld"),
                   got.authority if got.record is not None else None)
            assert row == expected[rid][:2], (name, rid, row, expected[rid])
        assert set(expected) <= set(result.restored), (name, sorted(expected))


def test_public_restore_writes_no_attest_receipts_and_serves_no_top_class(tmp_path, person_at_terminal):
    # A store as the eval support module makes it, the fixture's registry
    # approved through the pinned path: the public restore still attests
    # nothing, holds the confirmations, and serves nothing at a top class.
    import shutil

    shutil.copytree(VENDOR / "sources", tmp_path / "src")
    store, _ = Store.init(tmp_path / "s", profile="standard", scope_level="project", scope_name="infra",
                          clock=at("2026-11-19T10:00:00Z"), runtime="test-runtime", source_root="../src",
                          _origin="eval-fixture")
    (store.root / "sources.yaml").write_bytes(blob("eval/fixtures/vendor-approval/sources.yaml"))
    store._approve_registry_pinned(fixture_commit=git(REPO, "rev-parse", "HEAD").strip(), fixture_repo=REPO,
                                   fixture_paths={"sources.yaml": "eval/fixtures/vendor-approval/sources.yaml"})
    person_at_terminal["value"] = "restore"
    result = store.restore(evalsupport.fixture_bundle("vendor-approval/value"), confirm_as_person=True)
    assert len(result.restored) == 4
    assert receipt_kinds(store) == ["config", "restore"]
    for rid in result.restored:
        got = store.get(rid)
        assert not (got.record is not None and got.authority in TOP), (rid, got.authority)


def test_an_uncommitted_source_edit_is_refused(tmp_path, monkeypatch):
    # The source root is the fixture's sources/ in the checkout, so each file
    # there is checked against the commit, as a record file is.
    import shutil

    repo = tmp_path / "repo"
    shutil.copytree(REPO / "eval", repo / "eval")
    git(tmp_path, "init", "-q", str(repo))
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x")
    monkeypatch.setattr(evalsupport, "REPO", repo)
    register = repo / "eval/fixtures/vendor-approval/sources/ops/approvals.md"
    register.write_bytes(register.read_bytes().replace(b"Pending", b"Approved"))
    with pytest.raises(StoreError, match="committed"):
        restore_fixture(tmp_path / "fx", "vendor-approval/value")
    assert not (tmp_path / "fx").exists()
