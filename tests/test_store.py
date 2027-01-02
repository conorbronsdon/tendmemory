"""init layout, capture defaults and guards, get, lint."""
import json
import subprocess
from datetime import timedelta

import pytest

from tendmemory.checks import checkable_sources
from tendmemory.recordfile import split_record_file
from tendmemory.store import (
    LAYOUT, CaptureRejected, CredentialRejected, SourceInput, Store, StoreError, SubjectHeld,
)

from conftest import ACME_ROW, NOW, basic_input, git_log, make_store


# ------------------------------------------------------------------ init


def test_init_layout(standard):
    root = standard.root
    for d in LAYOUT:
        assert (root / d).is_dir(), d
    assert (root / ".gitignore").read_text(encoding="utf-8").splitlines() == [".sidecar/", ".local/", ".derived/"]
    tracked = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True, check=True).stdout
    assert "config.yaml" in tracked and ".gitignore" in tracked and "records/.gitkeep" in tracked
    assert "tendmem init: profile standard" in git_log(standard)
    status = subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=True)
    assert status.stdout == ""
    assert standard.config["profile"] == "standard"
    assert standard.config["import"]["mode"] == "propose"
    assert standard.config["modules"]["authority"] is True
    assert standard.doctor().errors == []


def test_init_minimal_has_core_only(minimal):
    assert not any(minimal.config["modules"].values())


def test_init_active_labeled_is_only_a_request(tmp_path, clock):
    store, pending = Store.init(tmp_path / "s", import_mode="active_labeled", clock=clock)
    assert store.config["import"]["mode"] == "propose"
    assert len(pending) == 1
    assert [r["id"] for r in store.config["pending"]] == pending
    assert any("pending request" in i for i in store.lint().info)


def test_init_refuses_inside_a_git_work_tree(tmp_path, clock):
    subprocess.run(["git", "init", "-q", str(tmp_path / "code")], check=True)
    with pytest.raises(StoreError, match="inside a git work tree"):
        Store.init(tmp_path / "code" / "memory", clock=clock)


def test_init_refuses_non_empty_dir(tmp_path, clock):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "f").write_text("a", encoding="utf-8")
    with pytest.raises(StoreError, match="not empty"):
        Store.init(tmp_path / "x", clock=clock)


# --------------------------------------------------------------- capture


def test_minimal_capture_six_fields_and_kernel_defaults(minimal):
    result = minimal.capture(basic_input(invalidated_if=[]))
    assert result.path == minimal.root / "records" / (result.id + ".md")
    record, body = split_record_file(result.path.read_text(encoding="utf-8"))
    assert record["id"] == "project-infra-tests-fast-command"
    assert record["schema_version"] == 1
    assert record["type"] == "semantic"
    assert record["stance"] == "asserted"
    assert record["status"] == "active"
    assert record["scope"] == {"level": "private", "name": "owner"}
    assert record["valid_from"] == "2026-12-07"
    assert record["recorded_at"] == "2026-12-07T12:00:00Z"
    assert record["authority"] == "agent_report"
    assert record["sources"][0] == {"ref": "session:2026-12-07-a/turn-4", "authority": "agent_report",
                                    "observed_at": "2026-12-07T12:00:00Z"}
    assert record["review"] == {"volatility": "slow", "consequence": "low", "next_review": "2027-03-07"}
    assert record["created_by"] == {"runtime": "test-runtime", "principal": "owner"}
    assert body == ""
    assert minimal.lint().errors == []


def test_review_date_follows_volatility_and_consequence(standard):
    result = standard.capture(basic_input(volatility="fast", consequence="low"))
    _, record, _ = standard.load(result.id)
    assert record["review"]["next_review"] == (NOW.date() + timedelta(days=30)).isoformat()


def test_standard_needs_invalidation_condition(standard):
    with pytest.raises(CaptureRejected, match="invalidated_if"):
        standard.capture(basic_input(invalidated_if=[]))


def test_strict_needs_readers(tmp_path, clock):
    strict = make_store(tmp_path, clock, "strict")
    with pytest.raises(CaptureRejected, match="access"):
        strict.capture(basic_input())
    assert strict.capture(basic_input(readers=["owner"])).id


def test_quote_gets_kernel_digest(standard):
    from tendmemory.spans import span_digest

    result = standard.capture(basic_input(sources=[SourceInput(ref="Makefile", quote="test-fast:  \r\n\tpytest")]))
    _, record, _ = standard.load(result.id)
    assert record["sources"][0]["sha256"] == span_digest("test-fast:\n\tpytest")


def test_a_file_cited_without_a_selector_is_called_out(sstore, src):
    """Nothing compares such a source again, so its memory outlives a change."""
    quote = "| Vendor | Status |"
    (src / "table.md").write_text(quote + "\n", encoding="utf-8")
    bare = sstore.capture(basic_input(sources=[
        SourceInput(ref="session:a"), SourceInput(ref="table.md", quote=quote)]))
    warning, = bare.warnings
    assert warning.startswith("source 2 is a file cited without a selector") and "tendmem suggest" in warning
    assert "table.md" not in warning  # a locator can be private
    # What the warning says is so.
    assert checkable_sources(sstore.load(bare.id)[1]) == []


@pytest.mark.parametrize("source", [
    SourceInput(ref="session:a"),
    SourceInput(ref="https://example.org/limits", quote="60", channel="external"),
    SourceInput(ref="ops/missing.md"),
    SourceInput(ref="ops/approvals.md", select={"kind": "whole"}),
])
def test_only_a_readable_file_without_a_selector_is_called_out(sstore, source):
    assert sstore.capture(basic_input(sources=[source])).warnings == []


def test_a_pointers_source_needs_no_selector(sstore):
    """Its value is read from the pointer, not from the source."""
    result = sstore.capture(basic_input(
        claim="Read the register for the vendor's status.", mode="pointer",
        sources=[SourceInput(ref="ops/approvals.md")],
        pointer={"ref": "ops/approvals.md", "select": dict(ACME_ROW)}))
    assert result.warnings == []


def test_fast_high_value_record_must_be_a_pointer(standard):
    with pytest.raises(CaptureRejected, match="pointer"):
        standard.capture(basic_input(volatility="fast", consequence="high"))
    result = standard.capture(basic_input(volatility="fast", consequence="medium"))
    assert result.warnings


def test_path_traversal_locator_is_rejected(standard):
    with pytest.raises(CaptureRejected, match="traversal"):
        standard.capture(basic_input(sources=[SourceInput(ref="../../etc/passwd")]))


def _creds():
    # Assembled at run time so no credential-shaped literal sits in the repository.
    return {
        "cloud key": "AKIA" + "Q7" * 8,
        "code host token": "gh" + "p_" + "a1B2" * 9,
        "private key": "-----BEGIN " + "RSA PRIVATE KEY-----",
        "assignment": "pass" + "word = " + "hunter2hunter2",
        "url": "https://user:" + "s3cr3tpass" + "@db.example.com/x",
    }


@pytest.mark.parametrize("name", sorted(_creds()))
def test_credentials_rejected_everywhere(standard, name):
    secret = _creds()[name]
    for inp in (
        basic_input(claim="The value is " + secret),
        basic_input(sources=[SourceInput(ref="session:a", quote="here: " + secret)]),
        basic_input(body="note " + secret),
    ):
        with pytest.raises(CredentialRejected) as exc:
            standard.capture(inp)
        assert secret not in str(exc.value)
    assert list((standard.root / "records").glob("*.md")) == []


def test_digests_are_not_credentials(standard):
    standard.capture(basic_input(claim="The release commit is " + "ab" * 20 + ", digest " + "0f" * 32 + "."))


def test_one_active_record_per_subject_per_scope(standard):
    first = standard.capture(basic_input(id="first-record"))
    with pytest.raises(SubjectHeld) as exc:
        standard.capture(basic_input(id="second-record", claim="Different words, same subject."))
    assert exc.value.existing_id == "first-record"
    assert not (standard.root / "records" / "second-record.md").exists()
    assert first.id == "first-record"


def test_same_subject_in_another_scope_is_allowed(standard):
    standard.capture(basic_input(id="first-record"))
    # A record in review/ is still active and still holds the subject.
    other = standard.root / "records" / "first-record.md"
    record, body = split_record_file(other.read_text(encoding="utf-8"))
    assert standard.active_holder(record["subject"], ("private", "owner")) == "first-record"
    assert standard.active_holder(record["subject"], ("project", "infra")) is None


def test_review_dir_holds_subject(standard):
    standard.capture(basic_input(id="first-record"))
    (standard.root / "records" / "first-record.md").rename(standard.root / "review" / "first-record.md")
    with pytest.raises(SubjectHeld):
        standard.capture(basic_input(id="second-record"))


def test_ids_are_never_reused(standard):
    standard.capture(basic_input(id="kept-id"))
    (standard.root / "records" / "kept-id.md").rename(standard.root / "history" / "kept-id.md")
    with pytest.raises(CaptureRejected, match="never reused"):
        standard.capture(basic_input(id="kept-id", subject="other/subject"))


def test_generated_id_avoids_collision(standard):
    a = standard.capture(basic_input(subject="a/b"))
    (standard.root / "records" / (a.id + ".md")).rename(standard.root / "history" / (a.id + ".md"))
    b = standard.capture(basic_input(subject="a/b"))
    assert a.id == "a-b" and b.id.startswith("a-b-") and b.id != a.id


def test_several_writers_capture_to_inbox(tmp_path, clock):
    store = make_store(tmp_path, clock, "standard", writers="several")
    result = store.capture(basic_input())
    assert result.inbox and result.path.parent.name == "inbox"
    assert result.path.name.startswith("20261207T120000Z-") and result.path.name.endswith("-test-runtime.json")
    assert ":" not in result.path.name
    data = json.loads(result.path.read_text(encoding="utf-8"))
    assert data["record"]["id"] == result.id
    assert list((store.root / "records").glob("*.md")) == []
    assert store.lint().errors == []


def test_commits_and_receipts_carry_no_record_text(standard):
    claim = "Unique claim text zebra-quokka."
    subject = "project/unique-subject-walrus"
    result = standard.capture(basic_input(claim=claim, subject=subject, id="opaque-id",
                                          sources=[SourceInput(ref="session:z", quote="quoted-penguin words")]))
    log = git_log(standard)
    assert "opaque-id" in log
    for text in (claim, "zebra", "walrus", "penguin", subject):
        assert text not in log
    for receipt in (standard.root / "receipts").glob("*.json"):
        body = receipt.read_text(encoding="utf-8")
        assert "zebra" not in body and "walrus" not in body
    assert result.id == "opaque-id"


def test_capture_is_committed(standard):
    result = standard.capture(basic_input())
    status = subprocess.run(["git", "status", "--porcelain"], cwd=standard.root, capture_output=True,
                            text=True, check=True).stdout
    assert status == ""
    assert "tendmem capture: %s" % result.id in git_log(standard)


# ------------------------------------------------------------------- get


def test_get_returns_eligible_record(standard):
    result = standard.capture(basic_input())
    got = standard.get(result.id)
    assert got.record["id"] == result.id and got.reasons == []


def test_get_withholds_after_review_date(standard, clock):
    result = standard.capture(basic_input())
    clock.state["now"] = NOW + timedelta(days=90)
    got = standard.get(result.id)
    assert got.record is None and any("next_review" in r for r in got.reasons)


def test_get_withholds_after_date_reached(standard, clock):
    result = standard.capture(basic_input(invalidated_if=[{"kind": "date_reached", "date": "2026-12-20", "detail": "Expires."}]))
    clock.state["now"] = NOW + timedelta(days=13)
    assert standard.get(result.id).record is None


def test_get_rejects_bad_ids(standard):
    assert standard.get("../config").record is None
    assert standard.get("missing-record").record is None


def test_get_follows_superseded_by(standard):
    old = standard.capture(basic_input(id="old-fact"))
    path = standard.root / "records" / "old-fact.md"
    text = path.read_text(encoding="utf-8").replace("status: active", "status: superseded\nvalid_to: '2026-12-07'\nsuperseded_by: new-fact")
    path.unlink()
    (standard.root / "history" / "old-fact.md").write_text(text, encoding="utf-8", newline="\n")
    new = standard.capture(basic_input(id="new-fact", claim="New claim."))
    got = standard.get(old.id)
    assert got.id == new.id and got.record["claim"] == "New claim."


def test_get_terminates_on_a_cycle(standard):
    for rid, nxt in (("loop-a", "loop-b"), ("loop-b", "loop-a")):
        standard.capture(basic_input(id=rid, subject="loop/" + rid))
        path = standard.root / "records" / (rid + ".md")
        text = path.read_text(encoding="utf-8").replace(
            "status: active", "status: superseded\nvalid_to: '2026-12-07'\nsuperseded_by: " + nxt)
        path.unlink()
        (standard.root / "history" / (rid + ".md")).write_text(text, encoding="utf-8", newline="\n")
    assert standard.get("loop-a").record is None


# ------------------------------------------------------------------ lint


def test_lint_reports_duplicate_subjects_and_misplaced_files(standard):
    standard.capture(basic_input(id="one-rec"))
    src = (standard.root / "records" / "one-rec.md").read_text(encoding="utf-8")
    (standard.root / "records" / "two-rec.md").write_text(src.replace("id: one-rec", "id: two-rec"),
                                                         encoding="utf-8", newline="\n")
    (standard.root / "records" / "wrong-name.md").write_text(src.replace("subject: project", "subject: other"),
                                                            encoding="utf-8", newline="\n")
    errors = standard.lint().errors
    assert any("share one subject" in e for e in errors)
    assert any("filename stem does not equal id" in e for e in errors)


def test_lint_lists_protections_and_unprovided_modules(minimal, standard):
    info = minimal.lint().info
    assert any(i.startswith("protections off: ") and "authority" in i for i in info)
    info = standard.lint().info
    line = next(i for i in info if i.startswith("modules on but not provided"))
    assert "import-restore" not in line and "cost-ledger" not in line
    assert any("import-restore: untrusted inbox drafts" in i for i in info)
    assert any("cost-ledger: local token estimates" in i for i in info)
    standard.config_change("modules.eval-adapters", True)
    assert any("modules on but not provided" in i and "eval-adapters" in i for i in standard.lint().info)


def test_lint_finds_credentials_in_hand_written_records(standard):
    standard.capture(basic_input(id="one-rec"))
    path = standard.root / "records" / "one-rec.md"
    path.write_text(path.read_text(encoding="utf-8") + "\n" + _creds()["cloud key"] + "\n",
                    encoding="utf-8", newline="\n")
    assert any("credential-shaped" in e for e in standard.lint().errors)


def test_mistyped_neighbours_do_not_crash(standard):
    for rid, extra in (("bad-review", "review: soon\n"), ("bad-scope", "scope: x\n")):
        (standard.root / "records" / (rid + ".md")).write_text(
            "---\nid: %s\nsubject: project/infra/tests/fast-command\nclaim: c\nmode: value\n"
            "status: active\nsources:\n  - ref: s\n%s---\n" % (rid, extra), encoding="utf-8", newline="\n")
    report = standard.lint()
    assert any("bad-review" in e for e in report.errors) and any("bad-scope" in e for e in report.errors)
    standard.capture(basic_input(subject="project/other"))
    assert standard.get("bad-review").record is None


def test_impossible_dates_are_rejected(standard):
    with pytest.raises(CaptureRejected, match="not a real date"):
        standard.capture(basic_input(valid_from="2026-02-31"))
    result = standard.capture(basic_input())
    path = result.path
    path.write_text(path.read_text(encoding="utf-8").replace("2027-03-07", "2027-02-31"),
                    encoding="utf-8", newline="\n")
    assert any("not a real date" in e for e in standard.lint().errors)
    got = standard.get(result.id)
    assert got.record is None and any("does not exist" in r for r in got.reasons)


def test_pointer_capture_needs_a_pointer_block(standard):
    # Slice A refused every pointer. Slice B accepts them, with a pointer block.
    with pytest.raises(CaptureRejected, match="pointer block"):
        standard.capture(basic_input(mode="pointer"))


def test_generated_ids_are_subject_slugs_in_commit_messages(standard):
    # Ids are allowed in commit messages, and a generated id is a slug of the
    # subject, as in the examples. The claim, quote and body never appear.
    result = standard.capture(basic_input(claim="Claim text marmot.", body="Body ocelot.",
                                          sources=[SourceInput(ref="session:z", quote="quote ibex")]))
    log = git_log(standard)
    assert result.id in log
    for word in ("marmot", "ocelot", "ibex"):
        assert word not in log


def test_store_git_keeps_background_maintenance_with_writer(standard):
    from tendmemory.store import _git

    for key in ("maintenance.autoDetach", "gc.autoDetach"):
        assert _git(standard.root, "config", "--get", key).stdout.strip() == "false"
