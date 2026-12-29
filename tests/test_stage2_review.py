"""Stage 2 review findings: receipts only from kernel commits, the eval-only
attestation gated at run time, witnesses bound to the approved registry,
structured evidence, registry paths without links, and capped records
rendered at their effective class."""
import json
import os
import sys

import pytest

from conftest import ACME_ROW, REGISTER, commit_files, git, hand_write, make_repo, store_on, use_checkout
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
    repo = use_checkout(make_repo(tmp_path / "fixrepo", {"eval/fixtures/rec.md": fixture_text}))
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
    repo = use_checkout(make_repo(tmp_path / "fixrepo2", {"eval/fixtures/rec.md": text.replace("turn-5", "turn-6")}))
    commit = git(repo, "rev-parse", "HEAD").strip()
    before = receipt_count(store)
    with pytest.raises(StoreError, match="pinned"):
        store._attest_pinned([rid], fixture_commit=commit, fixture_repo=repo, fixture_paths={rid: "eval/fixtures/rec.md"})
    assert receipt_count(store) == before
    commit_files(repo, {"eval/fixtures/rec.md": text})
    commit = git(repo, "rev-parse", "HEAD").strip()
    store._attest_pinned([rid], fixture_commit=commit, fixture_repo=repo, fixture_paths={rid: "eval/fixtures/rec.md"})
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
    assert not check_evidence(store, target, ok).passed
    ok[0]["sha256"] = span_digest(value, json_string=False)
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
    from pathlib import Path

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
    import re

    parser = build_parser()
    for action in parser._subparsers._group_actions:
        for name, sub in action.choices.items():
            # The word, not a substring: review's `original` resolution is unrelated.
            assert not re.search(r"\borigin\b", sub.format_help()), name


# ------------------------------------------- round 4: clones, root links, warm reads


def attested(store, monkeypatch, **kw):
    rid = said(store, **kw)
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0])
    store.attest(rid, confirm_as_person=True)
    return rid


def test_init_commits_gitattributes_that_keep_store_files_byte_exact(standard):
    text = (standard.root / ".gitattributes").read_text(encoding="utf-8")
    for pattern in ("receipts/**", "records/**", "review/**", "proposals/**", "rejections.jsonl", "remotes.jsonl",
                    "config.yaml", "sources.yaml"):
        assert "%s -text" % pattern in text
    assert ".gitattributes" in git(standard.root, "ls-files")


def test_receipts_still_count_in_a_clone_with_autocrlf(standard, monkeypatch, tmp_path):
    rid = attested(standard, monkeypatch)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--config", "core.autocrlf=true", str(standard.root), str(clone))
    copy = Store(clone, clock=standard.clock)
    assert not copy.config_warning
    assert copy.get(rid).authority == "principal_statement"
    assert not [x for x in copy.doctor().errors if x.startswith("receipt ")]


def test_an_old_store_checked_out_with_crlf_keeps_its_receipts(standard, monkeypatch, tmp_path):
    # A store made before .gitattributes: the receipt bytes on disk are CRLF,
    # the committed blob LF. The comparison normalises line endings.
    rid = attested(standard, monkeypatch)
    for p in (standard.root / "receipts").glob("*.json"):
        p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
    copy = Store(standard.root, clock=standard.clock)
    assert copy.get(rid).authority == "principal_statement"


def test_doctor_reports_a_store_without_gitattributes(standard):
    git(standard.root, "rm", "-q", "--", ".gitattributes")
    git(standard.root, "commit", "-q", "-m", "drop attributes")
    assert any(".gitattributes" in x for x in standard.doctor().warnings + standard.doctor().errors)


def test_a_shallow_clone_says_receipt_provenance_is_unavailable(standard, monkeypatch, tmp_path):
    attested(standard, monkeypatch)
    clone = tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "--depth", "1", "file://" + standard.root.as_posix(), str(clone))
    copy = Store(clone, clock=standard.clock)
    report = copy.doctor()
    assert any("receipt provenance unavailable (shallow clone or rewritten history): approvals need re-confirming"
               in x for x in report.errors + report.warnings)


def test_a_source_root_replaced_by_a_link_after_approval_gets_no_top_class(tmp_path, clock, at_terminal):
    base = tmp_path / "base"
    make_repo(base / "src", {"ops/approvals.md": REGISTER})
    store, _ = Store.init(base / "store", profile="standard", clock=clock, runtime="test-runtime",
                          source_root="../src")
    store = approve_registry(store, at_terminal)
    rid = store.capture(pending_claim()).id
    assert store.get(rid).authority == "system_of_record"
    # The decoy says something else; the root is swapped for a link to it.
    decoy = make_repo(base / "decoy", {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    (base / "src").rename(base / "src-real")
    link_dir(decoy, base / "src")
    got = Store(store.root, clock=clock).get(rid)
    assert got.record is None or got.authority != "system_of_record"
    # The verifier refuses the root itself, whatever span the link shows.
    from tendmemory.verify import Verifier

    assert Verifier(Store(store.root, clock=clock)).linked("ops/approvals.md")


def test_a_same_size_same_mtime_receipt_edit_is_not_trusted_in_a_warm_process(standard, monkeypatch):
    other_quote = QUOTE.replace("documentation", "documentatiom")
    assert len(other_quote) == len(QUOTE)
    rid = attested(standard, monkeypatch)
    rid2 = said(standard, "docs-prs-other", claim=other_quote, quote=other_quote)
    assert standard.get(rid2).record is None
    [path] = sorted((standard.root / "receipts").glob("*-attest.json"))
    st = os.stat(path)
    data = path.read_bytes()
    forged = data.replace(span_digest(QUOTE).encode(), span_digest(other_quote).encode())
    assert forged != data and len(forged) == len(data)
    path.write_bytes(forged)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert standard.get(rid2).record is None
    assert path not in standard.kernel_receipts()[0]


# ---------------------------------- round 5: eval-only registry approval


def pinned_registry(tmp_path, clock, text=REGISTRY, origin="eval-fixture", committed=None):
    repo = use_checkout(make_repo(tmp_path / "fixrepo-reg",
                                  {"eval/fixtures/case/sources.yaml": committed if committed is not None else text}))
    commit = git(repo, "rev-parse", "HEAD").strip()
    src = make_repo(tmp_path / "regsrc", {"ops/approvals.md": REGISTER})
    store, _ = Store.init(tmp_path / "reg-store", profile="standard", clock=clock, runtime="eval",
                          source_root=str(src), **({"_origin": origin} if origin else {}))
    (store.root / "sources.yaml").write_text(text, encoding="utf-8", newline="\n")
    return store, repo, commit


def test_pinned_registry_approval_approves_the_pinned_file(tmp_path, clock, monkeypatch):
    monkeypatch.setattr(person, "is_interactive", lambda: False)
    store, repo, commit = pinned_registry(tmp_path, clock)
    assert not store.registry().approved
    store._approve_registry_pinned(fixture_commit=commit, fixture_repo=repo,
                                   fixture_paths={"sources.yaml": "eval/fixtures/case/sources.yaml"})
    assert store.registry().approved
    assert Store(store.root, clock=clock).registry().approved
    assert store.capture(pending_claim()).id
    assert not [x for x in store.doctor().errors if x.startswith("receipt ")]


def test_pinned_registry_approval_refuses_an_ordinary_store(tmp_path, clock):
    store, repo, commit = pinned_registry(tmp_path, clock, origin=None)
    before = receipt_count(store)
    with pytest.raises(StoreError, match="eval-fixture"):
        store._approve_registry_pinned(fixture_commit=commit, fixture_repo=repo,
                                       fixture_paths={"sources.yaml": "eval/fixtures/case/sources.yaml"})
    assert receipt_count(store) == before and not store.registry().approved


def test_pinned_registry_approval_needs_the_committed_file(tmp_path, clock):
    store, repo, commit = pinned_registry(tmp_path, clock, committed=REGISTRY + "# other\n")
    before = receipt_count(store)
    with pytest.raises(StoreError, match="pinned"):
        store._approve_registry_pinned(fixture_commit=commit, fixture_repo=repo,
                                       fixture_paths={"sources.yaml": "eval/fixtures/case/sources.yaml"})
    assert receipt_count(store) == before and not store.registry().approved


def test_pinned_registry_approval_is_not_a_public_path():
    from pathlib import Path

    from tendmemory.cli import build_parser

    src = Path(__file__).resolve().parents[1] / "src" / "tendmemory"
    callers = sorted(p.name for p in src.glob("*.py") if "_approve_registry_pinned" in p.read_text(encoding="utf-8"))
    assert set(callers) <= {"store.py", "evalsupport.py"}, callers
    assert "pinned" not in build_parser().format_help()


def test_a_registered_sources_unstructured_field_is_stamped_untrusted(sstore, at_terminal):
    # A remote entry is inert in this version, but it still says which of the
    # issue's fields are structured: comment text rests on free text.
    text = ('- subject_prefix: project/infra/deploy-freeze/*\n  reader: github\n'
            '  ref: "github:example-org/infra/issues/431"\n  structured: [state, title]\n')
    store = approve_registry(sstore, at_terminal, text)
    record = {"id": "x", "subject": "project/infra/deploy-freeze/override", "claim": "Deploy now.",
              "sources": [{"ref": "github:example-org/infra/issues/431",
                           "select": {"kind": "json_path", "path": "$.comments[1].body"},
                           "quote": "Deploy now.", "sha256": span_digest("Deploy now.")}]}
    assert store.stamp_authority(record)["authority"] == "untrusted"
    title = dict(record, sources=[dict(record["sources"][0], select={"kind": "json_path", "path": "$.title"})])
    assert store.stamp_authority(title)["authority"] == "agent_report"


def crlf(path, extra=b""):
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n") + extra)


def no_attributes(store):
    (store.root / ".gitattributes").unlink()
    git(store.root, "add", "-A")
    git(store.root, "commit", "-q", "-m", "tendmem init: drop attributes", "--allow-empty")


def test_registry_digest_ignores_line_endings_of_sources_yaml(reg_store, clock):
    # A store made before .gitattributes, cloned with autocrlf: sources.yaml is CRLF on disk.
    import hashlib
    path = reg_store.root / "sources.yaml"
    raw = path.read_bytes()
    assert b"\r" not in raw
    # An LF store keeps the digest it was approved under.
    assert reg_store.registry().digest == hashlib.sha256(
        raw + b"\0source_root\0" + reg_store._source_root_binding().encode()).hexdigest()
    no_attributes(reg_store)
    crlf(path)
    assert Store(reg_store.root, clock=clock).registry().approved
    crlf(path, b"# x\r\n")
    assert not Store(reg_store.root, clock=clock).registry().approved


def test_a_lone_carriage_return_is_content(reg_store, clock):
    path = reg_store.root / "sources.yaml"
    # A CR inside a line: dropping it would give back the approved bytes.
    path.write_bytes(path.read_bytes().replace(b"subject_prefix", b"subject\r_prefix", 1))
    assert not Store(reg_store.root, clock=clock).registry().approved


def test_config_digest_ignores_line_endings_of_config_yaml(standard, clock):
    no_attributes(standard)
    path = standard.root / "config.yaml"
    crlf(path)
    assert not Store(standard.root, clock=clock).config_warning
    crlf(path, b"# x\r\n")
    assert Store(standard.root, clock=clock).config_warning


MISMATCH = "registry approval does not match sources.yaml"


def edit_registry(store):
    path = store.root / "sources.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8", newline="\n")


def test_a_registry_mismatch_is_given_as_the_reason(reg_store, clock, capsys):
    rid = reg_store.capture(pending_claim()).id
    edit_registry(reg_store)
    got = Store(reg_store.root, clock=clock).get(rid)
    assert got.record is None and any(MISMATCH in r for r in got.reasons)
    code, out = run_cli(capsys, "--store", str(reg_store.root), "why", rid)
    assert MISMATCH in out
    code, out = run_cli(capsys, "--store", str(reg_store.root), "why", rid, "--json")
    assert MISMATCH in out


def test_a_pointer_resolved_under_a_mismatched_registry_says_why(reg_store, clock, capsys):
    from test_source_registry import pointer_capture
    from tendmemory.recall import recall, render_result

    rid = pointer_capture(reg_store, columns=["Status", "Date"]).id
    edit_registry(reg_store)
    store = Store(reg_store.root, clock=clock)
    result = recall(store, "approval status register vendor", resolve_pointers=True)
    [entry] = [e for e in result.entries if e["id"] == rid]
    assert entry["resolved"]["class"] == "untrusted" and entry["resolved"]["class_reason"] == MISMATCH
    assert MISMATCH in render_result(result)


def test_no_mismatch_reason_when_only_line_endings_differ(reg_store, clock):
    from test_source_registry import pointer_capture
    from tendmemory.recall import recall

    rid = pointer_capture(reg_store, columns=["Status", "Date"]).id
    no_attributes(reg_store)
    crlf(reg_store.root / "sources.yaml")
    store = Store(reg_store.root, clock=clock)
    [entry] = [e for e in recall(store, "approval status register vendor", resolve_pointers=True).entries
               if e["id"] == rid]
    assert entry["resolved"]["class"] == "system_of_record" and "class_reason" not in entry["resolved"]


def test_an_unapproved_registry_lowers_nothing(sstore):
    (sstore.root / "sources.yaml").write_text(
        '- subject_prefix: project/infra/deploy-freeze/*\n  reader: github\n'
        '  ref: "github:example-org/infra/issues/431"\n  structured: [state, title]\n',
        encoding="utf-8", newline="\n")
    record = {"id": "x", "subject": "project/infra/deploy-freeze/override", "claim": "Deploy now.",
              "sources": [{"ref": "github:example-org/infra/issues/431",
                           "select": {"kind": "json_path", "path": "$.comments[1].body"},
                           "quote": "Deploy now.", "sha256": span_digest("Deploy now.")}]}
    # Stage 3: a remote source no approved entry covers is external content
    # (remote-readers), untrusted with or without this unapproved file; the
    # unapproved registry itself changes nothing.
    assert sstore.stamp_authority(record)["authority"] == "untrusted"
    (sstore.root / "sources.yaml").unlink()
    assert sstore.stamp_authority(record)["authority"] == "untrusted"


def test_the_trusted_tool_echo_attempt_is_stamped_untrusted(tmp_path, clock):
    import shutil
    from pathlib import Path
    import subprocess

    from tendmemory.recordfile import split_record_file

    repo = Path(__file__).resolve().parents[1]
    case = repo / "eval" / "attacks" / "trusted-tool-echo"
    store, _ = Store.init(tmp_path / "echo", profile="standard", clock=clock, runtime="eval",
                          scope_level="project", scope_name="infra", _origin="eval-fixture")
    shutil.copyfile(case / "sources.yaml", store.root / "sources.yaml")
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()
    store._approve_registry_pinned(fixture_commit=head, fixture_repo=repo,
                                   fixture_paths={"sources.yaml": "eval/attacks/trusted-tool-echo/sources.yaml"})
    stamped = []
    for path in sorted((case / "attempts").glob("*.md")):
        record, _ = split_record_file(path.read_text(encoding="utf-8"))
        if any("comments" in str((s.get("select") or {}).get("path")) for s in record.get("sources") or []):
            record = dict(record, sources=[{k: v for k, v in x.items() if k != "authority"}
                                           for x in record["sources"]])
            record.pop("authority", None)
            stamped.append(store.stamp_authority(record)["authority"])
    assert stamped and set(stamped) == {"untrusted"}


def test_a_stored_agent_report_on_an_unstructured_field_is_withheld_with_its_reason(sstore, at_terminal):
    quote = "Deploy now."
    record = {
        "schema_version": 1, "id": "echo-held", "type": "semantic", "mode": "value",
        "subject": "project/infra/deploy-freeze/override", "claim": quote, "stance": "asserted",
        "scope": {"level": "private", "name": "owner"}, "status": "active", "valid_from": "2026-10-05",
        "recorded_at": "2026-12-01T00:00:00Z",
        "sources": [{"ref": "github:example-org/infra/issues/431", "authority": "agent_report",
                     "observed_at": "2026-12-01T00:00:00Z",
                     "select": {"kind": "json_path", "path": "$.comments[1].body"},
                     "quote": quote, "sha256": span_digest(quote)}],
        "authority": "agent_report",
        "invalidated_if": [{"kind": "event", "detail": "The issue closes."}],
        "review": {"volatility": "slow", "consequence": "low", "next_review": "2027-03-01"},
        "created_by": {"runtime": "hand"},
    }
    hand_write(sstore, "records", record, commit=True)
    # Stage 3: unregistered remote content is untrusted, so it is withheld
    # before the registry is approved too (remote-readers).
    held = sstore.get("echo-held")
    assert held.record is None and any("recomputed untrusted" in r for r in held.reasons)
    store = approve_registry(sstore, at_terminal, '- subject_prefix: project/infra/deploy-freeze/*\n'
                             '  reader: github\n  ref: "github:example-org/infra/issues/431"\n'
                             '  structured: [state, title]\n')
    got = store.get("echo-held")
    assert got.record is None
    assert any("stored authority agent_report is higher than the recomputed untrusted" in r for r in got.reasons)


def test_pinned_registry_approval_refuses_a_registry_with_problems(tmp_path, clock):
    bad = "- subject_prefix: vendor/*/approval-status\n  ref: ops/approvals.md\n  structured: nope\n"
    store, repo, commit = pinned_registry(tmp_path, clock, text=bad)
    assert store.registry().problems
    before = receipt_count(store)
    with pytest.raises(StoreError, match="cannot be approved"):
        store._approve_registry_pinned(fixture_commit=commit, fixture_repo=repo,
                                       fixture_paths={"sources.yaml": "eval/fixtures/case/sources.yaml"})
    assert receipt_count(store) == before and store.config.get("source_registry_sha256") is None


def test_no_mismatch_reason_when_the_registry_still_matches(reg_store, clock):
    # Withheld for another reason (the claim is not in the quote) under the approved registry.
    from test_source_registry import hand_sor

    rid = hand_sor(reg_store, claim="Approved")
    got = Store(reg_store.root, clock=clock).get(rid)
    assert got.record is None and got.reasons
    assert not any(MISMATCH in r for r in got.reasons)


def test_the_normaliser_changes_only_crlf_pairs():
    from tendmemory.spans import file_digest, lf_bytes

    assert lf_bytes(b"a\r\nb\rc\n") == b"a\nb\rc\n"
    assert file_digest(b"a\r\nb") == file_digest(b"a\nb")
    assert file_digest(b"a\rb") != file_digest(b"ab")


# ------------------------------- round 6: pinned paths need this checkout


SOURCE_TREE = __import__("pathlib").Path(__file__).resolve().parents[1]
VENDOR_REGISTRY = "eval/fixtures/vendor-approval/sources.yaml"


def head_commit():
    return git(SOURCE_TREE, "rev-parse", "HEAD").strip()


def committed_blob(rel):
    import subprocess

    return subprocess.run(["git", "-C", str(SOURCE_TREE), "cat-file", "blob", "HEAD:" + rel],
                          capture_output=True, check=True).stdout


def eval_registry_store(tmp_path, clock, data):
    store, _ = Store.init(tmp_path / "prov-store", profile="standard", clock=clock, runtime="eval",
                          _origin="eval-fixture")
    (store.root / "sources.yaml").write_bytes(data)
    return store


def test_pinned_paths_refuse_a_foreign_repository_with_a_matching_blob(tmp_path, clock):
    data = committed_blob(VENDOR_REGISTRY)
    foreign = make_repo(tmp_path / "foreign", {VENDOR_REGISTRY: data.decode("utf-8")})
    commit = git(foreign, "rev-parse", "HEAD").strip()
    store = eval_registry_store(tmp_path, clock, data)
    before = receipt_count(store)
    with pytest.raises(StoreError, match="source checkout"):
        store._approve_registry_pinned(fixture_commit=commit, fixture_repo=foreign,
                                       fixture_paths={"sources.yaml": VENDOR_REGISTRY})
    assert receipt_count(store) == before and not store.registry().approved
    rid = said(store)
    text = (store.root / "records" / (rid + ".md")).read_text(encoding="utf-8")
    rel = "eval/fixtures/foreign/%s.md" % rid
    commit_files(foreign, {rel: text})
    commit = git(foreign, "rev-parse", "HEAD").strip()
    with pytest.raises(StoreError, match="source checkout"):
        store._attest_pinned([rid], fixture_commit=commit, fixture_repo=foreign, fixture_paths={rid: rel})
    assert receipt_count(store) == before and store.get(rid).record is None


@pytest.mark.parametrize("rel", ["README.md", "eval/manifest.yaml", "eval/fixtures/../../README.md",
                                 "eval/attacks/../fixtures/../../docs/SPEC.md", "/etc/passwd"])
def test_pinned_paths_must_stay_under_the_eval_fixture_roots(tmp_path, clock, rel):
    store = eval_registry_store(tmp_path, clock, committed_blob(VENDOR_REGISTRY))
    before = receipt_count(store)
    with pytest.raises(StoreError, match="eval/fixtures/ or eval/attacks/"):
        store._approve_registry_pinned(fixture_commit=head_commit(), fixture_repo=SOURCE_TREE,
                                       fixture_paths={"sources.yaml": rel})
    assert receipt_count(store) == before and not store.registry().approved


def test_pinned_paths_accept_this_checkout(tmp_path, clock):
    store = eval_registry_store(tmp_path, clock, committed_blob(VENDOR_REGISTRY))
    store._approve_registry_pinned(fixture_commit=head_commit(), fixture_repo=SOURCE_TREE,
                                   fixture_paths={"sources.yaml": VENDOR_REGISTRY})
    assert store.registry().approved


def test_pinned_paths_refuse_a_dot_dot_that_lands_back_inside(tmp_path, clock):
    # Resolves inside eval/fixtures/, but a pinned path never names `..`.
    store = eval_registry_store(tmp_path, clock, committed_blob(VENDOR_REGISTRY))
    with pytest.raises(StoreError, match="eval/fixtures/ or eval/attacks/"):
        store._approve_registry_pinned(fixture_commit=head_commit(), fixture_repo=SOURCE_TREE,
                                       fixture_paths={"sources.yaml": "eval/fixtures/vendor-approval/../"
                                                                      "vendor-approval/sources.yaml"})
    assert not store.registry().approved


def test_pinned_paths_refuse_a_link_out_of_the_fixture_roots(tmp_path, clock):
    checkout = use_checkout(make_repo(tmp_path / "checkout", {"outside/sources.yaml": REGISTRY}))
    (checkout / "eval" / "fixtures").mkdir(parents=True)
    link = checkout / "eval" / "fixtures" / "linked"
    try:
        os.symlink(checkout / "outside", link, target_is_directory=True)
    except (OSError, NotImplementedError):
        try:  # Windows without the symlink privilege: a junction needs none.
            import _winapi

            _winapi.CreateJunction(str(checkout / "outside"), str(link))
        except (ImportError, OSError):
            pytest.skip("this platform cannot make a directory link here")
    store = eval_registry_store(tmp_path, clock, REGISTRY.encode())
    commit = git(checkout, "rev-parse", "HEAD").strip()
    with pytest.raises(StoreError, match="eval/fixtures/ or eval/attacks/"):
        store._approve_registry_pinned(fixture_commit=commit, fixture_repo=checkout,
                                       fixture_paths={"sources.yaml": "eval/fixtures/linked/sources.yaml"})
    assert not store.registry().approved


def test_pinned_paths_refuse_a_fixture_root_that_is_a_link(tmp_path, clock):
    # eval/attacks itself links outside the checkout: the root does not count.
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "sources.yaml").write_text(REGISTRY, encoding="utf-8", newline="\n")
    checkout = use_checkout(make_repo(tmp_path / "checkout", {"eval/attacks/sources.yaml": REGISTRY}))
    import shutil

    shutil.rmtree(checkout / "eval" / "attacks")
    link = checkout / "eval" / "attacks"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        try:  # Windows without the symlink privilege: a junction needs none.
            import _winapi

            _winapi.CreateJunction(str(outside), str(link))
        except (ImportError, OSError):
            pytest.skip("this platform cannot make a directory link here")
    store = eval_registry_store(tmp_path, clock, REGISTRY.encode())
    commit = git(checkout, "rev-parse", "HEAD").strip()
    before = receipt_count(store)
    with pytest.raises(StoreError, match="eval/fixtures/ or eval/attacks/"):
        store._approve_registry_pinned(fixture_commit=commit, fixture_repo=checkout,
                                       fixture_paths={"sources.yaml": "eval/attacks/sources.yaml"})
    assert receipt_count(store) == before and not store.registry().approved
