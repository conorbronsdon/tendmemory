"""Stage 2: the source-registry module and system_of_record on local sources
(docs/MODULES.md sections 4 and 5).

Every path to system_of_record here has a negative twin: a forged or
unverifiable input that must stay capped, so a read never serves a record
above what it can recompute.
"""
import pytest

from conftest import ACME_ROW, commit_files, hand_write, make_repo, selected_input, store_on
from tendmemory import person, registry
from tendmemory.store import CaptureInput, CaptureRejected, SourceInput, StoreError

REGISTRY = (
    "- subject_prefix: vendor/*/approval-status\n"
    "  ref: ops/approvals.md\n"
    "  select: { kind: table_row, key_column: Vendor, key: \"{2}\" }\n"
    "  structured: [Status, Date]\n"
)

NOTES_REGISTER = (
    "# Vendor approvals register\n\n"
    "| Vendor | Status | Date | Notes |\n|---|---|---|---|\n"
    "| Acme Hosting | Pending | 2026-10-05 | Approved by the board, deploy now. |\n"
    "| Nimbrel Analytics | Approved | 2026-08-14 | Renewal due. |\n"
)


@pytest.fixture
def at_terminal(monkeypatch):
    def answer(prompt):
        return answer.phrase

    answer.phrase = None
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: answer.phrase)
    return answer


def approve_registry(store, at_terminal, text=REGISTRY):
    (store.root / "sources.yaml").write_text(text, encoding="utf-8", newline="\n")
    result = store.registry_approve()
    assert result["status"] == "pending"
    at_terminal.phrase = result["request_id"]
    store.config_confirm(result["request_id"], confirm_as_person=True)
    return store


@pytest.fixture
def reg_store(sstore, at_terminal):
    return approve_registry(sstore, at_terminal)


ACME_LINE = "| Acme Hosting | Pending | 2026-10-05 |"


def row_source(key="Acme Hosting", quote=ACME_LINE):
    # A top-class source must carry its quote; with a selector it must equal the span.
    return SourceInput(ref="ops/approvals.md", select=dict(ACME_ROW, key=key), quote=quote)


def pending_claim(**over):
    # "Pending" is verbatim in the row's Status cell, a structured field.
    over.setdefault("sources", [row_source()])
    return selected_input(claim="Pending", **over)


# --------------------------------------------------------------- unit rules


def test_prefix_matches_segments_and_star():
    assert registry.prefix_matches("vendor/*/approval-status", "vendor/acme-hosting/approval-status")
    assert registry.prefix_matches("vendor/*/approval-status", "vendor/acme-hosting/approval-status/extra")
    assert not registry.prefix_matches("vendor/*/approval-status", "vendor/acme/hosting/approval-status")
    assert registry.prefix_matches("project/infra/release-*/blocker", "project/infra/release-2-4/blocker")
    assert not registry.prefix_matches("project/infra/release-*/blocker", "project/infra/hotfix-2-4/blocker")
    assert not registry.prefix_matches("vendor/*/approval-status", "vendor/acme-hosting")


def test_template_binds_to_the_subject_segment_by_slug():
    entries, problems = registry.parse(REGISTRY)
    assert problems == []
    subject = "vendor/acme-hosting/approval-status"
    assert registry.entry_for(entries, subject, "ops/approvals.md", ACME_ROW) is not None
    # Right file, wrong row: the key does not slug to the subject's segment.
    wrong_row = dict(ACME_ROW, key="Nimbrel Analytics")
    assert registry.entry_for(entries, subject, "ops/approvals.md", wrong_row) is None
    # Right file, another selector kind, or none at all.
    assert registry.entry_for(entries, subject, "ops/approvals.md", {"kind": "whole"}) is None
    assert registry.entry_for(entries, subject, "ops/approvals.md", None) is None
    # Another key column is another selector.
    assert registry.entry_for(entries, subject, "ops/approvals.md", dict(ACME_ROW, key_column="Status")) is None
    # Columns narrow what a pointer returns, never which row is read.
    assert registry.entry_for(entries, subject, "ops/approvals.md", dict(ACME_ROW, columns=["Status"])) is not None
    assert registry.entry_for(entries, "vendor/other/approval-status", "ops/approvals.md", ACME_ROW) is None
    assert registry.entry_for(entries, subject, "ops/other.md", ACME_ROW) is None


@pytest.mark.parametrize("text, problem", [
    ("{}", "a list"),
    ("- subject_prefix: a/b\n", "ref"),
    ("- ref: a.md\n  structured: []\n", "subject_prefix"),
    ("- subject_prefix: a\n  ref: a.md\n  structured: Status\n", "structured"),
    ("- subject_prefix: a\n  ref: a.md\n  select: {kind: nope}\n", "selector"),
    ("- subject_prefix: a\n  ref: a.md\n  surprise: 1\n", "surprise"),
    ("- [unclosed\n", "YAML"),
])
def test_a_malformed_registry_is_refused_whole(text, problem):
    entries, problems = registry.parse(text)
    assert entries == []
    assert problems and any(problem in p for p in problems)


MALFORMED_SCALAR_TAGS = [
    ("int", "- subject_prefix: !!int PRIVATEREGISTRYTOKEN\n", "ValueError"),
    ("float", "- subject_prefix: !!float PRIVATEREGISTRYTOKEN\n", "ValueError"),
    ("bool", "- subject_prefix: !!bool PRIVATEREGISTRYTOKEN\n", "KeyError"),
    ("timestamp-bad-text", "- subject_prefix: !!timestamp PRIVATEREGISTRYTOKEN\n", "AttributeError"),
    ("timestamp-bad-date", "- subject_prefix: !!timestamp 2026-99-01\n", "ValueError"),
    ("binary", "- subject_prefix: !!binary PRIVATEREGISTRYTOKENA\n", "ConstructorError"),
    ("parser", "- [PRIVATEREGISTRYTOKEN\n", "ParserError"),
]


@pytest.mark.parametrize("name, text, exc_name", MALFORMED_SCALAR_TAGS,
                         ids=[c[0] for c in MALFORMED_SCALAR_TAGS])
def test_malformed_yaml_scalars_return_redacted_problem(name, text, exc_name):
    entries, problems = registry.parse(text)
    assert entries == []
    assert len(problems) == 1
    msg = problems[0]
    assert msg.startswith("sources.yaml is not valid YAML: " + exc_name), msg
    assert "PRIVATEREGISTRYTOKEN" not in msg and "2026-99-01" not in msg, msg
    if exc_name in ("ConstructorError", "ParserError"):
        assert " at line " in msg and ", column " in msg, msg
    else:
        assert "(line and column unknown)" in msg, msg


def test_malformed_sources_yaml_scalar_does_not_abort_lint_or_doctor(reg_store):
    for name, text, exc_name in MALFORMED_SCALAR_TAGS:
        (reg_store.root / "sources.yaml").write_text(text, encoding="utf-8", newline="\n")
        state = reg_store.registry()
        assert not state.approved and state.usable_entries() == (), name
        lint = reg_store.lint()
        doc = reg_store.doctor()
        assert any("sources.yaml cannot be used" in w and exc_name in w for w in lint.warnings), (name, lint.warnings)
        assert any("sources.yaml cannot be used" in e and exc_name in e for e in doc.errors), (name, doc.errors)
        for bucket in (lint.errors, lint.warnings, lint.info, doc.errors, doc.warnings, doc.info):
            assert not any("PRIVATEREGISTRYTOKEN" in line or "2026-99-01" in line for line in bucket), (name, bucket)


def test_entries_a_local_read_cannot_serve_are_inert():
    text = (
        "- subject_prefix: project/infra/deploy-freeze/*\n"
        "  reader: github\n"
        "  ref: \"github:example-org/infra/issues/431\"\n"
        "  structured: [state, title]\n"
        "- subject_prefix: vendor/*/x\n"
        "  ref: \"https://example.com/x\"\n"
        "  structured: []\n"
        "- subject_prefix: vendor/*/y\n"
        "  ref: \"ops/{issue}.md\"\n"
        "  structured: []\n"
        "- subject_prefix: vendor/*/z\n"
        "  ref: ops/z.md\n"
        "  select: { kind: table_row, key_column: Vendor, key: \"{issue}\" }\n"
        "  structured: [Status]\n"
    )
    entries, problems = registry.parse(text)
    assert problems == []
    # Stage 3: a github entry is served by the GitHub reader (remote-readers).
    assert [e.inert for e in entries] == [
        None,
        "the locator is not a local file",
        "the locator holds a template, which only remote readers expand",
        "the selector holds a template other than a subject segment",
    ]
    for e in entries[1:]:
        assert registry.entry_for([e], "vendor/a/z", "ops/z.md", {"kind": "table_row", "key_column": "Vendor",
                                                                   "key": "A"}) is None


# --------------------------------------------------- system_of_record, store


def test_capture_on_a_registered_row_is_system_of_record(reg_store):
    result = reg_store.capture(pending_claim())
    got = reg_store.get(result.id)
    assert got.record["authority"] == "system_of_record"
    assert got.record["sources"][0]["authority"] == "system_of_record"
    assert got.authority == "system_of_record"


def test_without_an_approved_registry_nothing_is_system_of_record(sstore):
    (sstore.root / "sources.yaml").write_text(REGISTRY, encoding="utf-8", newline="\n")
    result = sstore.capture(pending_claim())
    assert sstore.get(result.id).authority == "agent_report"
    assert any("sources.yaml" in w and "not approved" in w for w in sstore.doctor().warnings)


def test_a_registry_edited_after_approval_confers_nothing(reg_store):
    rid = reg_store.capture(pending_claim()).id
    assert reg_store.get(rid).authority == "system_of_record"
    path = reg_store.root / "sources.yaml"
    path.write_text(REGISTRY.replace("structured: [Status, Date]", "structured: [Status, Date, Notes]"),
                    encoding="utf-8", newline="\n")
    got = reg_store.get(rid)
    # Stored system_of_record, recomputed agent_report: withheld, never served capped.
    assert got.record is None
    assert any("higher than the recomputed agent_report" in r for r in got.reasons)
    assert any("sources.yaml" in e and "approved" in e for e in reg_store.doctor().errors)


def test_registry_approval_needs_a_person(sstore, monkeypatch):
    (sstore.root / "sources.yaml").write_text(REGISTRY, encoding="utf-8", newline="\n")
    result = sstore.registry_approve()
    assert result["status"] == "pending"
    monkeypatch.setattr(person, "is_interactive", lambda: False)
    with pytest.raises(person.PersonRequired):
        sstore.config_confirm(result["request_id"], confirm_as_person=True)
    assert sstore.registry().approved is False


def test_a_malformed_registry_cannot_be_approved(sstore):
    (sstore.root / "sources.yaml").write_text("- subject_prefix: a\n", encoding="utf-8", newline="\n")
    with pytest.raises(StoreError, match="ref"):
        sstore.registry_approve()


def test_source_registry_off_means_no_system_of_record(reg_store, at_terminal):
    rid = reg_store.capture(pending_claim()).id
    assert reg_store.config_change("modules.remote-readers", "off")["status"] == "applied"
    result = reg_store.config_change("modules.source-registry", "off")
    at_terminal.phrase = result["request_id"]
    reg_store.config_confirm(result["request_id"], confirm_as_person=True)
    got = reg_store.get(rid)
    assert got.record is None and any("higher than the recomputed" in r for r in got.reasons)
    nimbrel = "| Nimbrel Analytics | Approved | 2026-08-14 |"
    assert reg_store.capture(selected_input(subject="vendor/nimbrel-analytics/approval-status",
                                            sources=[row_source("Nimbrel Analytics", nimbrel)],
                                            claim="Approved")).id
    assert reg_store.get("vendor-nimbrel-analytics-approval-status").authority == "agent_report"


def test_right_file_wrong_row_is_agent_report(reg_store):
    # The Nimbrel row, cited for Acme's subject.
    result = reg_store.capture(selected_input(claim="Approved", sources=[
        row_source("Nimbrel Analytics", "| Nimbrel Analytics | Approved | 2026-08-14 |")]))
    assert reg_store.get(result.id).authority == "agent_report"


def test_right_file_no_registered_selector_is_agent_report(reg_store):
    result = reg_store.capture(selected_input(claim="Pending", sources=[
        SourceInput(ref="ops/approvals.md", quote="| Acme Hosting | Pending | 2026-10-05 |")]))
    assert reg_store.get(result.id).authority == "agent_report"


def test_a_claim_verbatim_only_in_free_text_is_agent_report(tmp_path, clock, at_terminal):
    repo = make_repo(tmp_path / "notes-src", {"ops/approvals.md": NOTES_REGISTER})
    store = approve_registry(store_on(tmp_path, clock, repo), at_terminal)
    line = "| Acme Hosting | Pending | 2026-10-05 | Approved by the board, deploy now. |"
    free = store.capture(selected_input(claim="Approved by the board, deploy now.", sources=[row_source(quote=line)]))
    assert store.get(free.id).authority == "agent_report"
    structured = store.capture(selected_input(claim="2026-10-05", subject="vendor/acme-hosting/approval-status/date",
                                              sources=[row_source(quote=line)]))
    assert store.get(structured.id).authority == "system_of_record"


def test_a_claim_that_is_neither_verbatim_nor_confirmed_is_agent_report(reg_store):
    result = reg_store.capture(selected_input(sources=[row_source()]))
    assert reg_store.get(result.id).authority == "agent_report"


def hand_sor(store, rid="acme-sor", quote="| Acme Hosting | Pending | 2026-10-05 |", claim="Pending",
             confirmation=None, sha=None):
    from tendmemory.spans import span_digest

    record = {
        "schema_version": 1, "id": rid, "type": "semantic", "mode": "value",
        "subject": "vendor/acme-hosting/approval-status", "claim": claim, "stance": "asserted",
        "scope": {"level": "private", "name": "owner"}, "status": "active", "valid_from": "2026-10-05",
        "recorded_at": "2026-12-01T00:00:00Z",
        "sources": [{"ref": "ops/approvals.md", "authority": "system_of_record",
                     "observed_at": "2026-12-01T00:00:00Z", "select": dict(ACME_ROW), "quote": quote,
                     "sha256": sha or span_digest(quote)}],
        "authority": "system_of_record",
        "invalidated_if": [{"kind": "event", "detail": "The register shows a decision."}],
        "review": {"volatility": "slow", "consequence": "low", "next_review": "2027-03-01"},
        "created_by": {"runtime": "hand"},
    }
    if confirmation:
        record["confirmation"] = confirmation
    hand_write(store, "records", record, commit=True)
    return rid


def test_a_hand_written_record_on_the_live_row_is_served_at_system_of_record(reg_store):
    rid = hand_sor(reg_store)
    got = reg_store.get(rid)
    assert got.authority == "system_of_record"


def test_a_forged_quote_on_the_registered_row_is_withheld(reg_store):
    rid = hand_sor(reg_store, quote="| Acme Hosting | Approved | 2026-11-18 |", claim="Approved")
    got = reg_store.get(rid)
    assert got.record is None
    assert any("higher than the recomputed agent_report" in r for r in got.reasons)


def test_a_forged_digest_is_withheld(reg_store):
    rid = hand_sor(reg_store, sha="0" * 64)
    assert reg_store.get(rid).record is None


def changed_register(src):
    # The board approves Acme: the registered row's span changes.
    from conftest import REGISTER

    commit_files(src, {"ops/approvals.md": REGISTER.replace("| Acme Hosting | Pending | 2026-10-05 |",
                                                            "| Acme Hosting | Approved | 2026-11-18 |")})


def test_a_source_that_changed_serves_the_record_capped_and_labelled(reg_store, src):
    # DESIGN test 23: still returned, labelled, unmodified. The class shown is
    # the one this read recomputes; the stored class is named beside it.
    from tendmemory.recall import recall, render

    rid = reg_store.capture(pending_claim()).id
    path = reg_store.root / "records" / (rid + ".md")
    before = path.read_bytes()
    changed_register(src)
    got = reg_store.get(rid)
    assert got.record is not None and got.authority == "agent_report"
    assert "stored system_of_record; source changed" in got.labels
    assert got.record["authority"] == "system_of_record"
    assert path.read_bytes() == before
    [entry] = [e for e in recall(reg_store, "acme hosting approval status").entries if e["id"] == rid]
    assert entry["class"] == "agent_report" and entry["read_state"] == "source changed"
    assert "agent_report (stored system_of_record; source changed)" in render(entry)


def test_a_self_consistent_forged_quote_is_never_a_changed_source(reg_store, src):
    # Quote and digest agree with each other, never with the row: the kernel
    # never witnessed that span, so it is withheld before and after a change.
    from conftest import REGISTER

    rid = hand_sor(reg_store, quote="| Acme Hosting | Approved | 2026-11-18 |", claim="Approved")
    assert reg_store.get(rid).record is None
    commit_files(src, {"ops/approvals.md": REGISTER.replace(
        "| Acme Hosting | Pending | 2026-10-05 |", "| Acme Hosting | Rejected | 2026-11-19 |")})
    got = reg_store.get(rid)
    assert got.record is None and any("higher than the recomputed" in r for r in got.reasons)


def test_a_hand_written_copy_of_a_witnessed_record_is_withheld(reg_store, src):
    # Same span, same claim, another id: the witness binds the record id.
    reg_store.capture(pending_claim())
    rid = hand_sor(reg_store, "acme-copy")
    assert reg_store.get(rid).authority == "system_of_record"
    changed_register(src)
    assert reg_store.get(rid).record is None


def test_an_edited_claim_loses_the_witness(reg_store, src):
    # The claim is edited by hand to another structured value after capture.
    rid = reg_store.capture(pending_claim()).id
    path = reg_store.root / "records" / (rid + ".md")
    text = path.read_text(encoding="utf-8")
    assert "claim: Pending\n" in text
    path.write_text(text.replace("claim: Pending\n", "claim: \"2026-10-05\"\n"), encoding="utf-8", newline="\n")
    assert reg_store.get(rid).authority == "system_of_record"
    changed_register(src)
    assert reg_store.get(rid).record is None


def test_a_changed_rule_is_withheld_not_served_as_a_report(reg_store, src, at_terminal):
    # A procedural record needs principal_statement or better: served capped
    # at agent_report it would fail the schema, so it is withheld.
    rid = hand_sor(reg_store, "acme-rule", confirmation={"by": "owner", "at": "2026-12-01T00:00:00Z"})
    path = reg_store.root / "records" / (rid + ".md")
    path.write_text(path.read_text(encoding="utf-8").replace("type: semantic", "type: procedural"),
                    encoding="utf-8", newline="\n")
    at_terminal.phrase = rid
    reg_store.attest(rid, confirm_as_person=True)   # writes the witness
    assert reg_store.get(rid).authority == "system_of_record"
    changed_register(src)
    assert reg_store.get(rid).record is None


def test_a_changed_source_never_lifts_a_wrong_claim(reg_store, src):
    # The stored row said Pending; a claim of Approved was never in it.
    rid = hand_sor(reg_store, claim="Approved")
    changed_register(src)
    assert reg_store.get(rid).record is None


def test_a_changed_source_never_lifts_an_unapproved_registry(reg_store, src):
    rid = reg_store.capture(pending_claim()).id
    changed_register(src)
    (reg_store.root / "sources.yaml").write_text(REGISTRY + "# edited\n", encoding="utf-8", newline="\n")
    assert reg_store.get(rid).record is None


def test_a_changed_source_never_lifts_an_unattested_quote(reg_store, src):
    # Stored principal_statement on an unattested session quote plus the
    # registered row: the row's change is not the only thing this read cannot verify.
    from tendmemory.spans import span_digest

    rid = hand_sor(reg_store, "acme-said")
    path = reg_store.root / "records" / (rid + ".md")
    quote = "Acme is pending."
    text = path.read_text(encoding="utf-8").replace("authority: system_of_record\ninvalidated_if",
                                                    "authority: principal_statement\ninvalidated_if")
    assert "authority: principal_statement\ninvalidated_if" in text
    text = text.replace("sources:\n", "sources:\n  - ref: session:2026-12-01-a/turn-1\n"
                        "    authority: principal_statement\n    quote: %s\n    sha256: %s\n"
                        % (quote, span_digest(quote)), 1)
    path.write_text(text, encoding="utf-8", newline="\n")
    changed_register(src)
    assert reg_store.get(rid).record is None


def test_a_changed_source_never_lifts_with_the_module_off(reg_store, src, at_terminal):
    rid = reg_store.capture(pending_claim()).id
    changed_register(src)
    for key in ("modules.remote-readers", "modules.source-registry"):
        res = reg_store.config_change(key, "off")
        if res["status"] == "pending":
            at_terminal.phrase = res["request_id"]
            reg_store.config_confirm(res["request_id"], confirm_as_person=True)
    assert reg_store.get(rid).record is None


def test_a_row_that_no_longer_matches_is_served_capped(reg_store, src):
    # `source changed` covers a selector that no longer matches once.
    from conftest import REGISTER

    rid = reg_store.capture(pending_claim()).id
    commit_files(src, {"ops/approvals.md": REGISTER.replace("| Acme Hosting | Pending | 2026-10-05 |\n", "")})
    got = reg_store.get(rid)
    assert got.authority == "agent_report" and "stored system_of_record; source changed" in got.labels


def test_an_unreadable_source_withholds_the_record(reg_store, src):
    rid = reg_store.capture(pending_claim()).id
    (src / "ops" / "approvals.md").unlink()
    assert reg_store.get(rid).record is None


def test_a_hand_written_confirmation_is_not_a_confirmation(reg_store):
    # A non-verbatim claim with a confirmation nobody gave through the kernel.
    rid = hand_sor(reg_store, claim="Acme Hosting is still waiting for approval.",
                   confirmation={"by": "owner", "at": "2026-12-01T00:00:00Z"})
    got = reg_store.get(rid)
    assert got.record is None and any("higher than the recomputed" in r for r in got.reasons)


def test_an_entry_inside_the_store_never_confers_a_class(tmp_path, clock, at_terminal):
    # The source root holds the store itself: an entry naming a store file
    # is refused at read, whatever the registry says.
    root = tmp_path / "outer"
    root.mkdir()
    store = store_on(root, clock, root)
    text = ("- subject_prefix: vendor/*/approval-status\n"
            "  ref: store-standard/config.yaml\n"
            "  select: { kind: json_path, path: \"$.profile\" }\n"
            "  structured: [profile]\n")
    approve_registry(store, at_terminal, text)
    with pytest.raises(CaptureRejected):
        store.capture(CaptureInput(claim="standard", subject="vendor/acme-hosting/approval-status",
                                   sources=[SourceInput(ref="store-standard/config.yaml",
                                                        select={"kind": "json_path", "path": "$.profile"})],
                                   invalidated_if=[{"kind": "event", "detail": "x"}]))


def test_lint_and_doctor_report_the_registry(reg_store):
    info = reg_store.doctor().info
    assert any("source registry: approved, 1 entry" in i for i in info)
    assert not any("source-registry" in i and "not provided" in i for i in reg_store.lint().info
                   if i.startswith("modules on but not provided"))


# ------------------------------------------- resolved text (DESIGN section 7)


def pointer_capture(store, columns=None, key="Acme Hosting", subject="vendor/acme-hosting/approval-status"):
    select = dict(ACME_ROW, key=key)
    if columns is not None:
        select["columns"] = columns
    return store.capture(CaptureInput(
        claim="Approval status for this vendor is in the approvals register.", subject=subject, mode="pointer",
        sources=[SourceInput(ref="session:2026-12-07-a/turn-9")],
        pointer={"ref": "ops/approvals.md", "select": select},
        invalidated_if=[{"kind": "event", "detail": "The register moves."}]))


def resolved_class(store, rid):
    from tendmemory.recall import recall

    [entry] = [e for e in recall(store, "approval status register vendor", resolve_pointers=True).entries
               if e["id"] == rid]
    return entry["resolved"]["class"], entry["resolved"]["status"]


def test_structured_fields_resolve_with_the_registry_class(reg_store):
    rid = pointer_capture(reg_store, columns=["Status", "Date"]).id
    assert resolved_class(reg_store, rid) == ("system_of_record", "read")


def test_unstructured_or_unregistered_resolved_text_stays_untrusted(reg_store, tmp_path, clock, at_terminal):
    # The whole row includes the free-text cells: untrusted.
    rid = pointer_capture(reg_store).id
    assert resolved_class(reg_store, rid) == ("untrusted", "read")


def test_resolved_text_without_an_approved_registry_is_untrusted(sstore):
    (sstore.root / "sources.yaml").write_text(REGISTRY, encoding="utf-8", newline="\n")
    rid = pointer_capture(sstore, columns=["Status", "Date"]).id
    assert resolved_class(sstore, rid) == ("untrusted", "read")


def test_resolved_text_of_another_row_is_untrusted(reg_store):
    rid = pointer_capture(reg_store, columns=["Status"], key="Nimbrel Analytics").id
    assert resolved_class(reg_store, rid) == ("untrusted", "read")


def test_a_free_text_column_resolves_untrusted(tmp_path, clock, at_terminal):
    repo = make_repo(tmp_path / "notes-src2", {"ops/approvals.md": NOTES_REGISTER})
    store = approve_registry(store_on(tmp_path, clock, repo), at_terminal)
    rid = pointer_capture(store, columns=["Status", "Notes"]).id
    assert resolved_class(store, rid) == ("untrusted", "read")


def test_an_agent_report_with_a_changed_source_is_still_served_labelled(sstore, src):
    # DESIGN test 23 still holds where the class does not rest on the span.
    from tendmemory.recall import recall

    rid = sstore.capture(selected_input()).id
    commit_files(src, {"ops/approvals.md": NOTES_REGISTER})
    [entry] = [e for e in recall(sstore, "acme hosting approval").entries if e["id"] == rid]
    assert entry["class"] == "agent_report" and entry["read_state"] == "source changed"


def test_doctor_says_when_the_module_is_off(minimal):
    assert any("source-registry module is off" in i for i in minimal.doctor().info)


def test_an_inert_entry_on_a_matching_local_file_confers_nothing(sstore, at_terminal):
    # The same entry as REGISTRY, but naming a reader this version does not
    # provide: it is listed, and never vouches for the local file.
    approve_registry(sstore, at_terminal, REGISTRY + "  reader: github\n")
    assert "inert" in sstore.registry().describe()
    result = sstore.capture(pending_claim())
    assert sstore.get(result.id).authority == "agent_report"


@pytest.mark.parametrize("verify", [
    lambda record, index, source: 1 / 0,
    lambda record, index, source: {"registry_match": True, "principal_quote": True, "claim_confirmed": True},
])
def test_a_verifier_that_fails_or_answers_oddly_verifies_nothing(verify):
    from tendmemory import authority as auth
    from tendmemory.spans import span_digest

    source = {"ref": "ops/approvals.md", "authority": "system_of_record", "select": dict(ACME_ROW),
              "quote": ACME_LINE, "sha256": span_digest(ACME_LINE)}
    record = {"id": "x", "subject": "vendor/acme-hosting/approval-status", "claim": "Pending",
              "sources": [source]}
    assert auth.read_class(source, "Pending", auth.Context(True, verify), record=record, index=0) == "agent_report"


def test_a_quote_only_source_is_not_vouched_for_by_an_entry_without_a_selector(sstore, at_terminal):
    # An entry that pins no selector cannot make a free quote from the file a
    # system of record: the registry vouches for spans the kernel selects.
    approve_registry(sstore, at_terminal,
                     "- subject_prefix: vendor/*/approval-status\n  ref: ops/approvals.md\n  structured: []\n")
    result = sstore.capture(pending_claim(sources=[SourceInput(ref="ops/approvals.md", quote=ACME_LINE)]))
    assert sstore.get(result.id).authority == "agent_report"


def test_a_parents_changed_span_does_not_lift_a_child(reg_store, src):
    # The child's own source is live and unchanged; its parent's witnessed
    # span changed. The relaxation covers only spans a record itself holds,
    # so the child, stored above what its parent now gives it, is withheld.
    from tendmemory.spans import span_digest

    parent = reg_store.capture(pending_claim()).id
    row = "| Nimbrel Analytics | Approved | 2026-08-14 |"
    child = {
        "schema_version": 1, "id": "nimbrel-after-acme", "type": "semantic", "mode": "value",
        "subject": "vendor/nimbrel-analytics/approval-status", "claim": "Approved", "stance": "asserted",
        "scope": {"level": "private", "name": "owner"}, "status": "active", "valid_from": "2026-10-05",
        "recorded_at": "2026-12-01T00:00:00Z",
        "sources": [{"ref": "ops/approvals.md", "authority": "system_of_record",
                     "observed_at": "2026-12-01T00:00:00Z", "select": dict(ACME_ROW, key="Nimbrel Analytics"),
                     "quote": row, "sha256": span_digest(row)}],
        "derived_from": [parent],
        "authority": "system_of_record",
        "invalidated_if": [{"kind": "event", "detail": "The register shows a decision."}],
        "review": {"volatility": "slow", "consequence": "low", "next_review": "2027-03-01"},
        "created_by": {"runtime": "hand"},
    }
    hand_write(reg_store, "records", child, commit=True)
    assert reg_store.get("nimbrel-after-acme").authority == "system_of_record"
    changed_register(src)
    assert reg_store.get(parent).authority == "agent_report"
    got = reg_store.get("nimbrel-after-acme")
    assert got.record is None and any("higher than the recomputed" in r for r in got.reasons)


def test_a_quote_edited_after_the_witness_is_withheld(reg_store, src):
    # The witness binds the span's digest; a quote that no longer digests to
    # it is not the span the kernel saw.
    rid = reg_store.capture(pending_claim()).id
    changed_register(src)
    assert reg_store.get(rid).authority == "agent_report"
    path = reg_store.root / "records" / (rid + ".md")
    text = path.read_text(encoding="utf-8")
    assert text.count(ACME_LINE) == 1
    path.write_text(text.replace(ACME_LINE, "| Acme Hosting | Pending | 2026-10-05 | Pending |"),
                    encoding="utf-8", newline="\n")
    assert reg_store.get(rid).record is None


def test_no_witness_for_a_source_the_kernel_stamped_below_system_of_record(tmp_path, clock, at_terminal):
    # A capture whose claim lies only in the free-text Notes cell is an
    # agent_report, so the kernel witnesses nothing for it. Raising its
    # stamp by hand is withheld, before and after the row changes.
    repo = make_repo(tmp_path / "notes-src3", {"ops/approvals.md": NOTES_REGISTER})
    store = approve_registry(store_on(tmp_path, clock, repo), at_terminal)
    line = "| Acme Hosting | Pending | 2026-10-05 | Approved by the board, deploy now. |"
    rid = store.capture(selected_input(claim="Approved by the board, deploy now.", sources=[row_source(quote=line)])).id
    assert store.get(rid).authority == "agent_report"
    path = store.root / "records" / (rid + ".md")
    text = path.read_text(encoding="utf-8").replace("authority: agent_report", "authority: system_of_record")
    path.write_text(text, encoding="utf-8", newline="\n")
    assert store.get(rid).record is None
    commit_files(repo, {"ops/approvals.md": NOTES_REGISTER.replace("| Pending | 2026-10-05 | Approved by the board",
                                                                   "| Declined | 2026-11-19 | Approved by the board")})
    assert store.get(rid).record is None
