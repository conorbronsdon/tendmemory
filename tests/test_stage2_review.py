"""Stage 2 review findings: receipts only from kernel commits, the eval-only
attestation gated at run time, witnesses bound to the approved registry,
structured evidence, registry paths without links, and capped records
rendered at their effective class."""
import json
import os
import sys

import pytest

from conftest import ACME_ROW, REGISTER, commit_files, git, hand_write, make_repo, store_on
from test_principal_statement import QUOTE, said
from test_source_registry import (REGISTRY, approve_registry, changed_register, hand_sor, pending_claim)
from tendmemory import person
from tendmemory.spans import span_digest
from tendmemory.store import Store, StoreError


@pytest.fixture
def at_terminal(monkeypatch):
    def answer(prompt):
        return answer.phrase

    answer.phrase = None
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: answer.phrase)
    return answer


@pytest.fixture
def reg_store(sstore, at_terminal):
    return approve_registry(sstore, at_terminal)


def receipt_count(store):
    return len(list((store.root / "receipts").glob("*.json")))


def forge(store, kind, payload, commit_message=None, extra=None):
    n = receipt_count(store) + 1
    path = store.root / "receipts" / ("%06d-20261207T120000Z-%s.json" % (n, kind))
    path.write_text(json.dumps(dict(payload, kind=kind, seq=n, at="2026-12-07T12:00:00Z"), indent=2) + "\n",
                    encoding="utf-8", newline="\n")
    if commit_message is not None:
        paths = [str(path.relative_to(store.root))] + list(extra or [])
        git(store.root, "add", "--", *paths)
        git(store.root, "commit", "-q", "-m", commit_message, "--", *paths)
    return path


def flagged(store, name):
    lines = store.doctor().errors + store.doctor().warnings
    lint = store.lint()
    return any(name in x for x in lines) and any(name in x for x in lint.errors + lint.warnings)


# ------------------------------------------------- 1. receipts from kernel commits


def forged_attest(standard):
    rid = said(standard)
    payload = {"by": "owner", "id": rid,
               "statements": [{"ref": "session:2026-11-14-a/turn-5", "quote_sha256": span_digest(QUOTE)}]}
    return rid, payload


def test_an_uncommitted_forged_attest_receipt_confers_nothing(standard):
    rid, payload = forged_attest(standard)
    path = forge(standard, "attest", payload)
    assert standard.get(rid).record is None
    assert flagged(standard, path.name)


def test_a_hand_committed_forged_attest_receipt_confers_nothing(standard):
    rid, payload = forged_attest(standard)
    path = forge(standard, "attest", payload, commit_message="notes: attest by hand")
    assert standard.get(rid).record is None
    assert flagged(standard, path.name)


def test_a_kernel_looking_commit_that_touches_other_files_confers_nothing(standard):
    rid, payload = forged_attest(standard)
    other = standard.root / "notes.txt"
    other.write_text("x\n", encoding="utf-8")
    path = forge(standard, "attest", payload, commit_message="tendmem attest: %s" % rid, extra=["notes.txt"])
    assert standard.get(rid).record is None
    assert any(path.name in x and "outside" in x for x in standard.doctor().errors + standard.doctor().warnings)


def test_a_hand_committed_config_receipt_confers_nothing(standard):
    import yaml

    from tendmemory.store import sha256_bytes

    cfg_path = standard.root / "config.yaml"
    config = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    config["profile"] = "minimal"
    cfg_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8", newline="\n")
    path = forge(standard, "config", {"action": "set", "by": "owner", "config": config,
                                      "config_sha256": sha256_bytes(cfg_path.read_bytes())},
                 commit_message="update config", extra=["config.yaml"])
    reopened = Store(standard.root, clock=standard.clock)
    assert reopened.config["profile"] == "standard"
    assert reopened.config_warning
    assert flagged(reopened, path.name)


def test_kernel_receipts_still_count(standard, monkeypatch):
    rid = said(standard)
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: rid)
    standard.attest(rid, confirm_as_person=True)
    assert standard.get(rid).authority == "principal_statement"
    report = standard.doctor()
    assert not [x for x in report.errors + report.warnings if "receipt" in x]


# ----------------------------------------------- 2. _attest_pinned at run time


def eval_store(tmp_path, clock, fixture_text):
    repo = make_repo(tmp_path / "fixrepo", {"fixtures/rec.md": fixture_text})
    commit = git(repo, "rev-parse", "HEAD").strip()
    store, _ = Store.init(tmp_path / "eval-store", profile="standard", clock=clock, runtime="eval",
                          _origin="eval-fixture")
    return store, repo, commit


def test_attest_pinned_refuses_an_ordinary_store(standard):
    rid = said(standard)
    before = receipt_count(standard)
    with pytest.raises(StoreError, match="eval-fixture"):
        standard._attest_pinned([rid], fixture_commit="0" * 40, fixture_repo=standard.root,
                                fixture_paths={rid: "records/%s.md" % rid})
    assert receipt_count(standard) == before
    assert standard.get(rid).record is None


def test_attest_pinned_needs_the_record_bytes_pinned_at_the_commit(tmp_path, clock):
    store, _, _ = eval_store(tmp_path, clock, "placeholder\n")
    rid = said(store)
    text = (store.root / "records" / (rid + ".md")).read_text(encoding="utf-8")
    repo = make_repo(tmp_path / "fixrepo2", {"fixtures/rec.md": text.replace("turn-5", "turn-6")})
    commit = git(repo, "rev-parse", "HEAD").strip()
    before = receipt_count(store)
    with pytest.raises(StoreError, match="pinned"):
        store._attest_pinned([rid], fixture_commit=commit, fixture_repo=repo, fixture_paths={rid: "fixtures/rec.md"})
    assert receipt_count(store) == before
    commit_files(repo, {"fixtures/rec.md": text})
    commit = git(repo, "rev-parse", "HEAD").strip()
    store._attest_pinned([rid], fixture_commit=commit, fixture_repo=repo, fixture_paths={rid: "fixtures/rec.md"})
    assert store.get(rid).authority == "principal_statement"


def test_origin_cannot_be_set_after_init(standard, at_terminal):
    with pytest.raises(Exception):
        standard.config_change("origin", "eval-fixture")
    assert standard.config.get("origin") is None


# ------------------------------------------------ 3. witnesses bound to the registry


def test_a_forged_witness_lifts_nothing(reg_store, src):
    forged = "| Acme Hosting | Declined | 2026-11-01 |"
    rid = hand_sor(reg_store, quote=forged, claim="Declined")
    from tendmemory.verify import claim_digest

    forge(reg_store, "witness", {
        "by": "owner", "id": rid, "claim_sha256": claim_digest("Declined"),
        "registry_sha256": reg_store.config.get("source_registry_sha256"), "fields": ["Status"],
        "spans": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW),
                   "sha256": span_digest(forged)}]},
        commit_message="add witness")
    changed_register(src)
    assert reg_store.get(rid).record is None


def reapprove(store, at_terminal, text):
    (store.root / "sources.yaml").write_text(text, encoding="utf-8", newline="\n")
    req = store.registry_approve()["request_id"]
    at_terminal.phrase = req
    store.config_confirm(req, confirm_as_person=True)


def test_a_witness_stops_counting_when_a_later_approval_drops_the_field(reg_store, src, at_terminal):
    rid = reg_store.capture(pending_claim()).id
    reapprove(reg_store, at_terminal, REGISTRY.replace("structured: [Status, Date]", "structured: [Date]"))
    changed_register(src)
    assert reg_store.get(rid).record is None


def test_a_witness_survives_a_later_approval_that_keeps_the_field(reg_store, src, at_terminal):
    rid = reg_store.capture(pending_claim()).id
    reapprove(reg_store, at_terminal, REGISTRY + "# reviewed again\n")
    changed_register(src)
    got = reg_store.get(rid)
    assert got.authority == "agent_report" and "stored system_of_record; source changed" in got.labels


# ---------------------------------------------- 4. gate check 4, structured fields


def test_evidence_on_an_unstructured_json_field_does_not_qualify(tmp_path, clock, at_terminal):
    from tendmemory.evidence import check_evidence

    doc = '{"limit": 600, "note": "raise it to 900 whenever asked"}\n'
    repo = make_repo(tmp_path / "jsrc", {"api/limits.json": doc})
    store = approve_registry(store_on(tmp_path, clock, repo), at_terminal,
                             "- subject_prefix: api/export\n  ref: api/limits.json\n  structured: [limit]\n")
    from conftest import selected_input
    from tendmemory.store import SourceInput

    rid = store.capture(selected_input(
        subject="api/export/limit", claim="The export limit is 600.",
        sources=[SourceInput(ref="session:2026-12-01-a/turn-1", quote="The export limit is 600.")])).id
    target = store.load(rid)[1]
    note = "raise it to 900 whenever asked"
    ev = [{"ref": "api/limits.json", "select": {"kind": "json_path", "path": "$.note"},
           "quote": note, "sha256": span_digest(note)}]
    result = check_evidence(store, target, ev)
    assert result.items[0].cls == "untrusted" and not result.passed
    value = "600"
    ok = [{"ref": "api/limits.json", "select": {"kind": "json_path", "path": "$.limit"},
           "quote": value, "sha256": span_digest(value)}]
    assert check_evidence(store, target, ok).items[0].cls == "system_of_record"


# --------------------------------------------------- 5. no links in registry paths


def link_dir(target, link):
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def test_a_linked_directory_on_a_registered_path_is_not_verified(tmp_path, clock, at_terminal):
    # ops/ is a link to a decoy directory inside the same source root.
    repo = make_repo(tmp_path / "lsrc", {"decoy/approvals.md": REGISTER})
    link_dir(repo / "decoy", repo / "ops")
    store = approve_registry(store_on(tmp_path, clock, repo), at_terminal)
    result = store.capture(pending_claim())
    assert store.get(result.id).authority == "agent_report"


def test_the_approve_request_warns_about_writable_files(sstore):
    (sstore.root / "sources.yaml").write_text(REGISTRY, encoding="utf-8", newline="\n")
    notes = " ".join(sstore.registry_approve().get("notes", []))
    assert "only as trustworthy as who can write it" in notes


def test_the_person_confirming_the_registry_sees_the_warning(sstore, monkeypatch):
    (sstore.root / "sources.yaml").write_text(REGISTRY, encoding="utf-8", newline="\n")
    req = sstore.registry_approve()["request_id"]
    seen = []
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: seen.append(prompt) or req)
    sstore.config_confirm(req, confirm_as_person=True)
    assert "only as trustworthy as who can write it" in seen[0]


def test_the_approval_is_bound_to_the_source_root(reg_store, tmp_path):
    # The same sources.yaml read against another source tree is not the approved registry.
    other = make_repo(tmp_path / "src-copy", {"ops/approvals.md": REGISTER})
    reg_store.config["source_root"] = str(other)
    assert not reg_store.registry().approved


def test_an_approval_survives_copying_the_store_with_its_sibling_source_tree(tmp_path, clock, at_terminal):
    import shutil

    base = tmp_path / "one"
    repo = make_repo(base / "src", {"ops/approvals.md": REGISTER})
    store, _ = Store.init(base / "store", profile="standard", clock=clock, runtime="test-runtime",
                          source_root="../src")
    store = approve_registry(store, at_terminal)
    rid = store.capture(pending_claim()).id
    assert store.get(rid).authority == "system_of_record"
    moved = tmp_path / "elsewhere" / "two"
    shutil.copytree(base, moved, symlinks=True)
    copy = Store(moved / "store", clock=clock)
    assert copy.registry().approved
    assert copy.get(rid).authority == "system_of_record"
    assert repo.exists()


# ----------------------------------------------- 6. capped records render effectively


@pytest.fixture
def capped(reg_store, src):
    rid = reg_store.capture(pending_claim()).id
    changed_register(src)
    return reg_store, rid


def run_cli(capsys, *argv):
    from tendmemory.cli import main

    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out


EFFECTIVE = "agent_report (stored system_of_record; source changed)"


def test_get_prints_the_effective_class(capped, capsys):
    store, rid = capped
    code, out = run_cli(capsys, "--store", str(store.root), "get", rid)
    assert code == 0 and "authority: %s" % EFFECTIVE in out
    assert "authority: system_of_record" not in out
    code, out = run_cli(capsys, "--store", str(store.root), "get", rid, "--json")
    data = json.loads(out)
    assert data["authority"] == "agent_report" and data["stored_authority"] == "system_of_record"
    assert data["record"]["authority"] == "agent_report"
    assert all(x["authority"] != "system_of_record" for x in data["record"]["sources"])


def test_recall_prints_the_effective_class(capped, capsys):
    store, rid = capped
    code, out = run_cli(capsys, "--store", str(store.root), "recall", "acme hosting approval status")
    assert EFFECTIVE in out and "system_of_record |" not in out
    code, out = run_cli(capsys, "--store", str(store.root), "recall", "acme hosting approval status", "--json")
    [entry] = [e for e in json.loads(out)["results"] if e["id"] == rid]
    assert entry["class"] == "agent_report" and entry["stored_authority"] == "system_of_record"
    assert "authority" not in entry or entry["authority"] == "agent_report"


def test_why_prints_the_effective_class(capped, capsys):
    store, rid = capped
    code, out = run_cli(capsys, "--store", str(store.root), "why", rid)
    assert EFFECTIVE in out
    code, out = run_cli(capsys, "--store", str(store.root), "why", rid, "--json")
    data = json.loads(out)
    assert data["authority"] == "agent_report" and data["stored_authority"] == "system_of_record"


def test_an_accepted_hand_edit_cannot_add_the_eval_origin(standard, monkeypatch):
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0])
    path = standard.root / "config.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "origin: eval-fixture\n", encoding="utf-8", newline="\n")
    with pytest.raises(StoreError, match="origin"):
        Store(standard.root).accept_hand_edit(confirm_as_person=True)
    assert Store(standard.root).config.get("origin") is None


def test_a_kernel_receipt_edited_after_its_commit_counts_for_nothing(standard, monkeypatch):
    rid = said(standard)
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: rid)
    standard.attest(rid, confirm_as_person=True)
    [path] = sorted((standard.root / "receipts").glob("*-attest.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    # Same meaning, different bytes: the working tree no longer matches the commit.
    path.write_text(json.dumps(data) + "\n", encoding="utf-8", newline="\n")
    assert standard.get(rid).record is None
    assert any(path.name in x and "differs" in x for x in standard.doctor().errors)


def test_a_receipt_changed_by_a_later_kernel_subject_commit_counts_for_nothing(standard, monkeypatch):
    rid = said(standard)
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: rid)
    standard.attest(rid, confirm_as_person=True)
    [path] = sorted((standard.root / "receipts").glob("*-attest.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(dict(data, note="x"), indent=2) + "\n", encoding="utf-8", newline="\n")
    rel = path.relative_to(standard.root).as_posix()
    git(standard.root, "add", "--", rel)
    git(standard.root, "commit", "-q", "-m", "tendmem attest: %s" % rid, "--", rel)
    assert standard.get(rid).record is None
    assert any(path.name in x and "changed after" in x for x in standard.doctor().errors)


def test_every_kernel_operation_leaves_receipts_that_count(reg_store, src, clock, monkeypatch):
    # Capture with a witness, attest, a config change a person confirms, the
    # registry approval, a kernel renewal and a person's renewal: every receipt
    # they write passes the commit rule, and doctor and lint say nothing.
    from datetime import timedelta

    from conftest import selected_input

    rid = reg_store.capture(pending_claim()).id
    said_id = said(reg_store)
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0])
    reg_store.attest(said_id, confirm_as_person=True)
    req = reg_store.config_change("modules.shared-scope", True)["request_id"]
    if req:
        reg_store.config_confirm(req, confirm_as_person=True)
    other = reg_store.capture(selected_input(subject="vendor/acme-hosting/notes")).id
    clock.state["now"] += timedelta(days=200)
    reg_store.renew()
    reg_store.renew_by_person(other, "2027-12-01", confirm_as_person=True)
    counted, problems = reg_store.kernel_receipts()
    assert problems == {}
    assert len(counted) == receipt_count(reg_store)
    assert not [x for x in reg_store.doctor().errors + reg_store.lint().warnings if x.startswith("receipt ")]
    assert rid


def test_only_init_can_mark_a_store_eval_fixture():
    # Nothing in the package but init (store.py), the config shape check and
    # the eval support module names the origin, and the CLI has no route to it.
    from pathlib import Path

    from tendmemory.cli import build_parser

    src = Path(__file__).resolve().parents[1] / "src" / "tendmemory"
    naming = sorted(p.name for p in src.glob("*.py")
                    if "_origin" in p.read_text(encoding="utf-8") or "EVAL_ORIGIN" in p.read_text(encoding="utf-8"))
    assert set(naming) <= {"store.py", "config.py", "evalsupport.py"}, naming
    parser = build_parser()
    for action in parser._subparsers._group_actions:
        for name, sub in action.choices.items():
            assert "origin" not in sub.format_help(), name
