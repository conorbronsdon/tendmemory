"""Review round 6 on the sensitive-sidecar lane: one destructive-path
guard, byte-bound erase commits with literal pathspecs, one receipt index
for scrub, and the remaining diagnostics and typing findings."""

import json

import pytest

from tendmemory import erase as erase_mod
from tendmemory import person as person_mod
from tendmemory import sidecar
from tendmemory.recordfile import read_text, render_record_file, split_record_file
from tendmemory.store import CaptureRejected, SourceInput, StoreError, locator_digest

from conftest import ACME_ROW, basic_input, git
from test_erase import person, plant_references  # noqa: F401 - fixture
from test_principal_statement import said
from test_restore_review import approve  # noqa: F401 - fixture
from test_restore_review2 import NOW, rule_store
from test_scrub import leaked  # noqa: F401 - fixture
from test_store_sensitive import sensitive_input


def head_of(store):
    return git(store.root, "rev-parse", "HEAD").strip()


def key_file_of(store, rid):
    return sidecar.key_store(store.root).primary.path / ("rec-%s.key" % rid)


def links_at(monkeypatch, *paths):
    """Make these paths read as links to the guard."""
    wanted = {str(p) for p in paths}
    real = sidecar._is_link
    monkeypatch.setattr(sidecar, "_is_link", lambda p: str(p) in wanted or real(p))


# ------------------------------------------------- A: one destructive-path guard


def test_the_guard_walks_every_component_from_the_root(tmp_path, monkeypatch):
    target = tmp_path / "a" / "b" / "c.txt"
    links_at(monkeypatch, tmp_path / "a")
    with pytest.raises(sidecar.SidecarError, match="link"):
        sidecar.guard_paths(tmp_path, [target])
    with pytest.raises(sidecar.SidecarError, match="outside"):
        sidecar.guard_paths(tmp_path / "a" / "b", [tmp_path / "x.txt"])


def test_erase_refuses_a_link_two_levels_above_a_purged_file(standard, person, monkeypatch):
    rid = standard.capture(sensitive_input()).id
    plant_references(standard, rid)
    links_at(monkeypatch, standard.root / "proposals")
    head = head_of(standard)
    with pytest.raises(StoreError, match="link"):
        standard.erase(rid, confirm_as_person=True)
    assert (standard.root / ".sidecar" / (rid + ".enc")).exists() and key_file_of(standard, rid).exists()
    assert head_of(standard) == head


def test_erase_checks_for_links_again_after_the_prompt(standard, person, monkeypatch):
    rid = standard.capture(sensitive_input()).id
    answer = person_mod.ask

    def link_then_answer(prompt):
        links_at(monkeypatch, standard.root / "history")
        return answer(prompt)

    monkeypatch.setattr(person_mod, "ask", link_then_answer)
    head = head_of(standard)
    with pytest.raises(StoreError, match="link"):
        standard.erase(rid, confirm_as_person=True)
    assert (standard.root / ".sidecar" / (rid + ".enc")).exists() and key_file_of(standard, rid).exists()
    assert head_of(standard) == head


def test_scrub_refuses_a_link_inside_a_path_it_would_remove(standard, person, leaked, monkeypatch):
    links_at(monkeypatch, standard.root / "proposals")
    head = head_of(standard)
    with pytest.raises(StoreError, match="link"):
        standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert head_of(standard) == head


# ------------------------------------------------- B: byte-bound erase commits


def test_erase_commits_only_the_bytes_it_recorded(standard, person, monkeypatch):
    import tendmemory.store as st

    rid = standard.capture(sensitive_input()).id
    real = st.Store._write_receipt
    stub = standard.root / "history" / (rid + ".md")

    def write_then_tamper(self, payload, destination=None):
        path = real(self, payload, destination)
        if payload.get("kind") == "erase":
            stub.write_bytes(stub.read_bytes() + b"\n# added after the digest was taken\n")
        return path

    monkeypatch.setattr(st.Store, "_write_receipt", write_then_tamper)
    head = head_of(standard)
    with pytest.raises(StoreError, match="recorded"):
        standard.erase(rid, confirm_as_person=True)
    assert head_of(standard) == head


def test_the_retry_checks_each_purged_output_against_its_recorded_digest(standard, person, monkeypatch):
    import tendmemory.store as st

    rid = standard.capture(sensitive_input()).id
    plant_references(standard, rid)
    git(standard.root, "add", "-A")
    git(standard.root, "commit", "-q", "-m", "test: proposals committed")
    real = st.Store._commit

    def boom(self, paths, message, dates=None, expect=None):
        raise st.StoreError("disk full")

    monkeypatch.setattr(st.Store, "_commit", boom)
    with pytest.raises(StoreError, match="run `tendmem erase"):
        standard.erase(rid, confirm_as_person=True)
    monkeypatch.setattr(st.Store, "_commit", real)
    proposals = standard.root / "proposals" / "20261207T120000Z-rot-abc123" / "proposals.json"
    data = json.loads(proposals.read_text(encoding="utf-8"))
    data["items"].append({"id": "rot-009", "action": "down_weight", "target": "unrelated", "reason": "draft"})
    proposals.write_text(json.dumps(data), encoding="utf-8")
    head = head_of(standard)
    with pytest.raises(StoreError, match="does not match its erase receipt"):
        standard.erase(rid, confirm_as_person=True)
    assert head_of(standard) == head


def test_a_wildcard_in_a_committed_path_stages_nothing_else(standard):
    # A path git has not seen yet is matched as a glob unless pathspecs are
    # literal: committing inbox/new[1].json would also take inbox/new1.json.
    named = standard.root / "inbox" / "new[1].json"
    sibling = standard.root / "inbox" / "new1.json"
    named.write_text("{}", encoding="utf-8")
    sibling.write_text("{}", encoding="utf-8")
    standard._commit([named], "tendmem test: one file")
    assert git(standard.root, "ls-files", "--", ":(literal)inbox/new1.json").strip() == ""
    assert git(standard.root, "ls-files", "--", ":(literal)inbox/new[1].json").strip() == "inbox/new[1].json"


def erased_with_local_copy(store):
    rid = store.capture(sensitive_input()).id
    enc = store.root / ".sidecar" / (rid + ".enc")
    key = key_file_of(store, rid)
    saved = {p: p.read_bytes() for p in (enc, key)}
    store.erase(rid, confirm_as_person=True)
    for p, data in saved.items():
        p.write_bytes(data)
    return rid, enc, key


def test_local_cleanup_compares_the_index_mode(standard, person):
    rid, enc, key = erased_with_local_copy(standard)
    git(standard.root, "update-index", "--chmod=+x", "history/%s.md" % rid)
    with pytest.raises(StoreError, match="index"):
        standard.erase(rid, confirm_as_person=True)
    assert enc.exists() and key.exists()


def test_local_cleanup_compares_raw_bytes(standard, person):
    rid, enc, key = erased_with_local_copy(standard)
    stub = standard.root / "history" / (rid + ".md")
    stub.write_bytes(stub.read_bytes().replace(b"\n", b"\r\n"))
    with pytest.raises(StoreError, match="differs from HEAD"):
        erase_mod._committed_erasure(standard, [rid], head_of(standard))
    assert enc.exists() and key.exists()


# ------------------------------------------- C: one receipt index for scrub


def test_scrub_takes_a_historical_attest_receipt(standard, person):
    rid = said(standard)
    standard.attest(rid, confirm_as_person=True)
    receipt = next(p for p in (standard.root / "receipts").glob("*.json")
                   if json.loads(p.read_text(encoding="utf-8")).get("kind") == "attest")
    rel = "receipts/" + receipt.name
    result = standard.scrub([rid], confirm_as_person=True, rewrite_history=True)
    assert rel in result.paths
    assert git(standard.root, "log", "--all", "--format=%H", "--", rel).strip() == ""


def test_scrub_takes_restore_and_restore_confirm_receipts(tmp_path, approve):
    from tendmemory.store import Store

    store = rule_store(tmp_path, approve)
    store = Store(store.root, clock=lambda: NOW)
    store.confirm_restored("skip-review-for-small-prs", confirm_as_person=True)
    kinds = {}
    for p in (store.root / "receipts").glob("*.json"):
        kinds.setdefault(json.loads(p.read_text(encoding="utf-8")).get("kind"), []).append("receipts/" + p.name)
    # The restore-confirm receipt is historical: a later commit removed it.
    confirm_rel = kinds["restore-confirm"][0]
    (store.root / confirm_rel).unlink()
    git(store.root, "add", "-A")
    git(store.root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "drop")
    result = store.scrub(["skip-review-for-small-prs"], confirm_as_person=True, rewrite_history=True)
    for rel in [confirm_rel] + kinds["restore"]:
        assert rel in result.paths
        assert git(store.root, "log", "--all", "--format=%H", "--", rel).strip() == ""


def test_scrub_refuses_when_refs_change_while_the_person_is_asked(standard, person, leaked, monkeypatch):
    answer = person_mod.ask

    def branch_then_answer(prompt):
        git(standard.root, "branch", "side-while-asked")
        return answer(prompt)

    monkeypatch.setattr(person_mod, "ask", branch_then_answer)
    head = head_of(standard)
    with pytest.raises(StoreError, match="changed"):
        standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert head_of(standard) == head


def test_scrub_refuses_when_a_planned_path_changes_while_asked(standard, person, leaked, monkeypatch):
    answer = person_mod.ask
    target = standard.root / "proposals" / leaked["run"] / "proposals.json"

    def edit_then_answer(prompt):
        target.write_bytes(target.read_bytes() + b"\n")
        git(standard.root, "update-index", "--assume-unchanged",
            target.relative_to(standard.root).as_posix())
        return answer(prompt)

    monkeypatch.setattr(person_mod, "ask", edit_then_answer)
    head = head_of(standard)
    with pytest.raises(StoreError, match="changed"):
        standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert head_of(standard) == head


# --------------------- 6: build errors on a capture that may be sensitive


def test_a_sensitive_capture_build_error_prints_no_locator_digest(standard):
    ref = "../people/dana/phone"
    with pytest.raises(CaptureRejected) as caught:
        standard.capture(sensitive_input(sources=[SourceInput(ref=ref, quote="Dana: 360-555-0142 tonight")]))
    text = str(caught.value)
    assert "traversal" in text
    assert locator_digest(ref) not in text and "sha256" not in text


def test_a_sensitive_capture_selector_error_prints_no_column(sstore):
    column = "Dana mobile 360-555-0142"
    with pytest.raises(CaptureRejected) as caught:
        sstore.capture(sensitive_input(sources=[SourceInput(
            ref="ops/approvals.md", select=dict(ACME_ROW, columns=[column]))]))
    assert column not in str(caught.value) and "Dana" not in str(caught.value)


# ------------------------------------------- 7: receipt fields are type-checked


def test_a_receipt_with_a_non_text_kind_is_reported_not_raised(standard):
    rid = standard.capture(basic_input()).id
    (standard.root / "receipts" / "000097-20261207T120000Z-erase.json").write_text(
        json.dumps({"kind": ["erase"], "id": rid}), encoding="utf-8")
    git(standard.root, "add", "-A")
    git(standard.root, "commit", "-q", "-m", "tendmem erase: %s" % rid)
    report = standard.doctor()
    assert any("000097" in e for e in report.errors)


# ------------------------------- 8: hydrated sources carry recomputed classes


def test_a_hydrated_source_is_returned_at_its_recomputed_class(standard):
    rid = standard.capture(sensitive_input()).id
    path = standard.root / "records" / (rid + ".md")
    stub, _ = split_record_file(read_text(path))
    stub["sources"][0]["authority"] = "system_of_record"
    path.write_text(render_record_file(stub, ""), encoding="utf-8", newline="\n")
    git(standard.root, "add", "-A")
    git(standard.root, "commit", "-q", "-m", "test: a hand-raised source stamp")
    got = standard.get(rid)
    assert got.record is not None
    assert got.record["sources"][0]["authority"] == "agent_report"


# ------------- round 7: a restore receipt holding another pending confirmation


def test_scrub_refuses_to_strand_another_records_pending_confirmation(tmp_path, approve):
    from test_restore_review import RULE, bundle_of, project_store
    from tendmemory.cli import main
    from tendmemory.export import serialize
    from tendmemory.store import Store

    src = tmp_path / "src"
    src.mkdir()
    (src / "skip-review-for-small-prs.md").write_text(RULE, encoding="utf-8")
    second = RULE.replace("skip-review-for-small-prs", "skip-review-for-docs-prs").replace(
        "review/small-prs", "review/docs-prs").replace("under ten lines", "touching only docs")
    (src / "skip-review-for-docs-prs.md").write_text(second, encoding="utf-8")
    out = tmp_path / "b.json"
    out.write_bytes(serialize(bundle_of(src)))
    store = project_store(tmp_path / "s")
    assert main(["--store", str(store.root), "restore", str(out), "--confirm-as-person"]) == 0
    store = Store(store.root, clock=lambda: NOW)
    head = git(store.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError, match="skip-review-for-docs-prs"):
        store.scrub(["skip-review-for-small-prs"], confirm_as_person=True, rewrite_history=True)
    assert git(store.root, "rev-parse", "HEAD") == head
    store.confirm_restored("skip-review-for-docs-prs", confirm_as_person=True)
    store.scrub(["skip-review-for-small-prs"], confirm_as_person=True, rewrite_history=True)


@pytest.mark.parametrize("name", ["remotes.jsonl", ".derived"])
def test_scrub_checks_its_ledger_and_derived_paths_before_rewriting(standard, person, leaked, monkeypatch, name):
    links_at(monkeypatch, standard.root / name)
    head = head_of(standard)
    with pytest.raises(StoreError, match="link"):
        standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert head_of(standard) == head


def test_a_receipt_is_never_written_through_a_link(standard, monkeypatch):
    links_at(monkeypatch, standard.root / "receipts")
    with pytest.raises(StoreError, match="link"):
        standard._write_receipt({"kind": "config"})


# ------------- round 8: receipts count under their own operation only


def test_a_config_receipt_in_a_capture_commit_is_not_counted(standard):
    rid = standard.capture(basic_input()).id
    witness = {"kind": "witness", "id": rid, "claim_sha256": "0" * 64, "spans": []}
    config = {"kind": "config", "action": "set", "by": "owner", "config_sha256": "0" * 64,
              "config": {"profile": "minimal"}}
    names = ["000090-20261207T120000Z-witness.json", "000091-20261207T120000Z-config.json"]
    for name, data in zip(names, (witness, config)):
        (standard.root / "receipts" / name).write_text(json.dumps(data), encoding="utf-8")
    git(standard.root, "add", "-A")
    git(standard.root, "commit", "-q", "-m", "tendmem capture: %s" % rid)
    counted, problems = standard.counted_receipts()
    named = {p.name for p, _ in counted}
    assert names[0] in named
    assert names[1] not in named and names[1] in problems


# ------------- round 8: the receipt's own path is checked before destruction


def test_erase_checks_its_receipt_path_before_destroying(standard, person, monkeypatch):
    rid = standard.capture(sensitive_input()).id
    links_at(monkeypatch, standard._receipt_destination("erase")[1])
    head = head_of(standard)
    with pytest.raises(StoreError, match="link"):
        standard.erase(rid, confirm_as_person=True)
    assert (standard.root / ".sidecar" / (rid + ".enc")).exists() and key_file_of(standard, rid).exists()
    assert head_of(standard) == head


def test_scrub_checks_its_receipt_path_before_rewriting(standard, person, leaked, monkeypatch):
    # The destination is fixed before the rewrite (the clock is fixed here).
    links_at(monkeypatch, standard._receipt_destination("scrub")[1])
    head = head_of(standard)
    with pytest.raises(StoreError, match="link"):
        standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert head_of(standard) == head


# ------------- round 9: the receipt name must be vacant; malformed siblings


def test_erase_refuses_when_its_receipt_name_is_taken(standard, person):
    rid = standard.capture(sensitive_input()).id
    standard._receipt_destination("erase")[1].write_text("not a receipt", encoding="utf-8")
    head = head_of(standard)
    with pytest.raises(StoreError, match="already exists"):
        standard.erase(rid, confirm_as_person=True)
    assert (standard.root / ".sidecar" / (rid + ".enc")).exists() and key_file_of(standard, rid).exists()
    assert head_of(standard) == head


def test_scrub_refuses_when_its_receipt_name_is_taken(standard, person, leaked):
    standard._receipt_destination("scrub")[1].write_text("not a receipt", encoding="utf-8")
    head = head_of(standard)
    with pytest.raises(StoreError, match="already exists"):
        standard.scrub([leaked["x"]], confirm_as_person=True, rewrite_history=True)
    assert head_of(standard) == head


def test_a_malformed_sibling_receipt_does_not_void_the_commit(standard):
    rid = standard.capture(basic_input()).id
    witness = {"kind": "witness", "id": rid, "claim_sha256": "0" * 64, "spans": []}
    names = ["000090-20261207T120000Z-witness.json", "000091-20261207T120000Z-witness.json"]
    (standard.root / "receipts" / names[0]).write_text(json.dumps(witness), encoding="utf-8")
    (standard.root / "receipts" / names[1]).write_text(json.dumps({"kind": ["witness"]}), encoding="utf-8")
    git(standard.root, "add", "-A")
    git(standard.root, "commit", "-q", "-m", "tendmem capture: %s" % rid)
    counted, problems = standard.counted_receipts()
    assert names[0] in {p.name for p, _ in counted}
    assert names[1] in problems
