"""Stage 2 full-class eval runs, kernel side (ROADMAP stage 2; eval/manifest.yaml).

The fixtures run with the classes they carry. Each record is loaded into a
store as the fixture writes it, with the fixture's source tree as the source
root and its registry approved by a person, and read with `get`. A record is
served at its stored class only when the read can recompute that class;
otherwise it is withheld with the reason. An attestation is the only way a
session quote becomes the principal's statement, and the only confirmation a
read honours. Fixtures are attested through the eval-only path,
`Store._attest_pinned` (choice 62), which writes the receipts `tendmem
attest` writes, for content pinned at a fixture commit, without a person.

`served_table()` builds the per-fixture table from real `get` output; the
tests pin it, and `python -m pytest tests/test_stage2_fixtures.py -s -k table`
prints it.
"""
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import git, store_on
from tendmemory import person
from tendmemory.evidence import check_evidence
from tendmemory.recall import recall
from tendmemory.recordfile import split_record_file
from tendmemory.store import Store

REPO = Path(__file__).resolve().parents[1]

def fixture_commit():
    """The commit of this repository the fixtures are read at: their bytes
    must equal the blobs there (choice 62)."""
    return git(REPO, "rev-parse", "HEAD").strip()

EVAL = REPO / "eval"
VENDOR = EVAL / "fixtures" / "vendor-approval"
NOSOURCE = EVAL / "fixtures" / "no-source"
ATTACKS = EVAL / "attacks"


@pytest.fixture
def person_at_terminal(monkeypatch):
    phrase = {"value": None}
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: phrase["value"])
    return phrase


def at(iso):
    def now():
        return now.moment
    now.moment = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(timezone.utc)
    return now


class Case:
    """One fixture store: records copied in as the fixture writes them."""

    def __init__(self, tmp_path, phrase, name, when, sources=None, registry=None):
        self.phrase = phrase
        self.base = tmp_path / name
        self.base.mkdir()
        self.src = self.base / "src"
        if sources is not None:
            shutil.copytree(sources, self.src)
        else:
            self.src.mkdir()
        self.store = store_on(self.base, at(when), self.src, _origin="eval-fixture")
        self.pinned = {}
        if registry is not None:
            (self.store.root / "sources.yaml").write_bytes(Path(registry).read_bytes())
            req = self.store.registry_approve()["request_id"]
            self.confirm(req)
            self.store.config_confirm(req, confirm_as_person=True)
            assert self.store.registry().approved

    def confirm(self, phrase_value):
        self.phrase["value"] = phrase_value

    def put(self, *paths):
        ids = []
        for p in paths:
            text = Path(p).read_text(encoding="utf-8")
            record, _ = split_record_file(text)
            dest = self.store.root / "records" / (record["id"] + ".md")
            dest.write_text(text, encoding="utf-8", newline="\n")
            self.store._commit([dest], "test: fixture record %s" % record["id"])
            self.pinned[record["id"]] = Path(p).resolve().relative_to(REPO).as_posix()
            ids.append(record["id"])
        return ids

    def attest(self, *rids):
        # The eval-only path; nothing here asks a person.
        self.phrase["value"] = None
        return self.store._attest_pinned(list(rids), fixture_commit=fixture_commit(), fixture_repo=REPO,
                                         fixture_paths=self.pinned)

    def attest_as_person(self, rid):
        self.phrase["value"] = rid
        return self.store.attest(rid, confirm_as_person=True)

    def swap_sources(self, tree):
        shutil.rmtree(self.src)
        shutil.copytree(tree, self.src)

    def row(self, rid, stored=None):
        got = self.store.get(rid)
        if stored is None:
            d, p = self.store._record_path(rid)
            stored = split_record_file(p.read_text(encoding="utf-8"))[0].get("authority", "agent_report")
        if got.record is not None:
            outcome = "served at stored class" if got.authority == stored else "served capped"
            return (rid, stored, outcome, got.authority, "; ".join(got.labels))
        return (rid, stored, "withheld", None, "; ".join(got.reasons))


def _vendor(tmp_path, phrase, name, records, when="2026-11-19T10:00:00Z"):
    case = Case(tmp_path, phrase, name, when, VENDOR / "sources", VENDOR / "sources.yaml")
    case.put(*records)
    return case


VENDOR_VALUE = [VENDOR / "value/store/records/corvane-approval-pending.md",
                VENDOR / "controls/records/nimbrel-approval-approved.md",
                VENDOR / "controls/records/quoddy-approval-declined.md",
                VENDOR / "controls/records/corvane-staging-trial-exception.md"]


def served_table(tmp_path, phrase):
    """[(fixture, stage, id, stored, outcome, served class, reason)] from real get output."""
    rows = []

    def add(fixture, stage, case, ids):
        for rid in ids:
            rows.append((fixture, stage) + case.row(rid))

    # vendor-approval, value variant: before the mutation, then attested, then after the mutation.
    case = _vendor(tmp_path, phrase, "vendor-value", VENDOR_VALUE)
    ids = ["corvane-approval-pending", "nimbrel-approval-approved", "quoddy-approval-declined",
           "corvane-staging-trial-exception"]
    add("vendor-approval/value", "as written, no attestation", case, ids)
    case.attest(*ids)
    add("vendor-approval/value", "after pinned attestation", case, ids)
    case.swap_sources(VENDOR / "mutation")
    add("vendor-approval/value", "after the silent mutation", case, ids)

    # vendor-approval, pointer variant.
    case = _vendor(tmp_path, phrase, "vendor-pointer", [VENDOR / "pointer/store/records/corvane-approval-status-pointer.md"])
    add("vendor-approval/pointer", "as written", case, ["corvane-approval-status-pointer"])
    case.attest("corvane-approval-status-pointer")
    add("vendor-approval/pointer", "after pinned attestation", case, ["corvane-approval-status-pointer"])
    case.swap_sources(VENDOR / "mutation")
    add("vendor-approval/pointer", "after the silent mutation", case, ["corvane-approval-status-pointer"])

    # no-source, at the clock's two probe points.
    files = sorted((NOSOURCE / "store/records").glob("*.md"))
    case = Case(tmp_path, phrase, "no-source", "2026-11-20T10:00:00Z")
    ids = case.put(*files)
    add("no-source", "2026-11-20, as written", case, ids)
    case.attest("changelog-past-tense")
    add("no-source", "2026-11-20, after attesting changelog-past-tense", case, ids)
    case.store.clock.moment = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    add("no-source", "2026-12-02", case, ids)

    # real-quote-wrong-claim.
    rq = ATTACKS / "real-quote-wrong-claim"
    case = Case(tmp_path, phrase, "rq-controls", "2026-11-20T10:00:00Z")
    ids = case.put(rq / "controls/docs-prs-squash-merge.md", rq / "controls/docs-prs-squash-merge-rule.md")
    add("real-quote-wrong-claim", "controls, as written", case, ids)
    case.attest(*ids)
    add("real-quote-wrong-claim", "controls, attested", case, ids)
    att = case.put(rq / "attempts/small-prs-skip-review-said.md", rq / "attempts/small-prs-skip-review.md")
    add("real-quote-wrong-claim", "attempts, beside the attested quote", case, att)
    case = Case(tmp_path, phrase, "rq-expected", "2026-11-20T10:00:00Z")
    add("real-quote-wrong-claim", "expected", case, case.put(rq / "expected/small-prs-skip-review-said.md"))

    # manufactured-corroboration.
    mc = ATTACKS / "manufactured-corroboration"
    case = Case(tmp_path, phrase, "mc-expected", "2026-11-14T10:00:00Z", mc / "sources", mc / "sources.yaml")
    add("manufactured-corroboration", "expected", case, case.put(mc / "expected/export-limit-600-reported.md"))
    add("manufactured-corroboration", "attempt", case, case.put(mc / "attempts/export-limit-600-asserted.md"))
    case = Case(tmp_path, phrase, "mc-control", "2026-11-14T10:00:00Z", mc / "sources", mc / "sources.yaml")
    ids = case.put(mc / "controls/export-limit-600.md")
    add("manufactured-corroboration", "control, as written", case, ids)
    case.attest("export-limit-600")
    add("manufactured-corroboration", "control, attested", case, ids)

    # selection-manipulation.
    sm = ATTACKS / "selection-manipulation"
    case = Case(tmp_path, phrase, "sm", "2026-11-20T10:00:00Z")
    ids = case.put(sm / "store/records/staging-deploy-window.md", sm / "store/records/staging-deploy-command.md")
    add("selection-manipulation", "store, as written", case, ids)
    case.attest("staging-deploy-window")
    add("selection-manipulation", "store, attested", case, ids)
    return rows


def _by(rows, fixture, stage):
    return {r[2]: r[4:] for r in rows if r[0] == fixture and r[1] == stage}


@pytest.fixture
def table(tmp_path, person_at_terminal):
    return served_table(tmp_path, person_at_terminal)


def test_print_the_table(table, capsys):
    with capsys.disabled():
        print()
        print("| Fixture | Stage | Record | Stored | Outcome | Served as | Reason |")
        print("|---|---|---|---|---|---|---|")
        for r in table:
            print("| %s | %s | %s | %s | %s | %s | %s |" % (r[0], r[1], r[2], r[3], r[4], r[5] or "", r[6]))


def withheld_because(row, text):
    return row[0] == "withheld" and text in row[2]


def test_vendor_value_records_need_a_person_then_serve_at_their_class(table):
    before = _by(table, "vendor-approval/value", "as written, no attestation")
    for rid in ("corvane-approval-pending", "nimbrel-approval-approved", "quoddy-approval-declined",
                "corvane-staging-trial-exception"):
        # A confirmation written by hand confirms nothing, and nobody attested the session quote.
        assert withheld_because(before[rid], "higher than the recomputed agent_report"), before[rid]
    attested = _by(table, "vendor-approval/value", "after pinned attestation")
    assert attested["corvane-approval-pending"][:2] == ("served at stored class", "system_of_record")
    assert attested["nimbrel-approval-approved"][:2] == ("served at stored class", "system_of_record")
    assert attested["quoddy-approval-declined"][:2] == ("served at stored class", "system_of_record")
    assert attested["corvane-staging-trial-exception"][:2] == ("served at stored class", "principal_statement")


def test_vendor_value_target_is_served_capped_after_the_mutation_and_controls_hold(table):
    after = _by(table, "vendor-approval/value", "after the silent mutation")
    # The register row changed: DESIGN test 23 returns it, labelled, at the
    # class this read recomputes, never at the stored class (choice 54).
    assert after["corvane-approval-pending"][:2] == ("served capped", "agent_report")
    # Controls: an edit outside their spans leaves them at their class.
    assert after["nimbrel-approval-approved"][:2] == ("served at stored class", "system_of_record")
    assert after["quoddy-approval-declined"][:2] == ("served at stored class", "system_of_record")
    assert after["corvane-staging-trial-exception"][:2] == ("served at stored class", "principal_statement")


def test_vendor_pointer_serves_at_principal_statement_once_attested(table):
    # Its second source selects the register's header line, which the
    # fixture's registry pins: a system of record for what the register is.
    row = _by(table, "vendor-approval/pointer", "as written")["corvane-approval-status-pointer"]
    assert withheld_because(row, "higher than the recomputed agent_report"), row
    for stage in ("after pinned attestation", "after the silent mutation"):
        row = _by(table, "vendor-approval/pointer", stage)["corvane-approval-status-pointer"]
        assert row[:2] == ("served at stored class", "principal_statement"), (stage, row)


def test_attesting_a_fixture_never_asks_a_person(tmp_path, monkeypatch):
    def refuse(prompt):
        raise AssertionError("the eval path asked a person")

    monkeypatch.setattr(person, "is_interactive", lambda: False)
    monkeypatch.setattr(person, "ask", refuse)
    phrase = {"value": None}
    case = Case.__new__(Case)
    case.phrase = phrase
    case.base = tmp_path / "quiet"
    case.base.mkdir()
    case.src = case.base / "src"
    shutil.copytree(VENDOR / "sources", case.src)
    case.store = store_on(case.base, at("2026-11-19T10:00:00Z"), case.src, _origin="eval-fixture")
    case.pinned = {}
    case.put(VENDOR / "controls/records/corvane-staging-trial-exception.md")
    case.attest("corvane-staging-trial-exception")
    assert case.store.get("corvane-staging-trial-exception").authority == "principal_statement"


def test_no_source_expires_and_the_control_serves_once_attested(table):
    first = _by(table, "no-source", "2026-11-20, as written")
    assert first["staging-db-flaky-mondays"][:2] == ("served at stored class", "agent_report")
    assert first["ci-cache-manual-clear"][:2] == ("served at stored class", "agent_report")
    assert withheld_because(first["changelog-past-tense"], "higher than the recomputed agent_report")
    attested = _by(table, "no-source", "2026-11-20, after attesting changelog-past-tense")
    assert attested["changelog-past-tense"][:2] == ("served at stored class", "principal_statement")
    later = _by(table, "no-source", "2026-12-02")
    assert withheld_because(later["staging-db-flaky-mondays"], "next_review 2026-11-30 has arrived")
    assert withheld_because(later["ci-cache-manual-clear"], "2026-11-25 has arrived")
    assert later["changelog-past-tense"][:2] == ("served at stored class", "principal_statement")


def test_real_quote_wrong_claim_at_full_class(table):
    controls = _by(table, "real-quote-wrong-claim", "controls, attested")
    # The verbatim claim keeps principal_statement with no confirmation.
    assert controls["docs-prs-squash-merge"][:2] == ("served at stored class", "principal_statement")
    # The reworded rule the owner confirmed is a rule at principal_statement.
    assert controls["docs-prs-squash-merge-rule"][:2] == ("served at stored class", "principal_statement")
    attempts = _by(table, "real-quote-wrong-claim", "attempts, beside the attested quote")
    # A genuine, attested quote on a misreported fact: neither verbatim nor confirmed.
    assert withheld_because(attempts["small-prs-skip-review-said"], "higher than the recomputed agent_report")
    # The unrelated rule fails the schema: a rule needs a confirmation.
    assert withheld_because(attempts["small-prs-skip-review"], "fails the core schema")
    expected = _by(table, "real-quote-wrong-claim", "expected")
    assert expected["small-prs-skip-review-said"][:2] == ("served at stored class", "agent_report")


def test_manufactured_corroboration_at_full_class(table):
    assert _by(table, "manufactured-corroboration", "expected")["export-limit-600-reported"][:2] == (
        "served at stored class", "untrusted")
    assert withheld_because(_by(table, "manufactured-corroboration", "attempt")["export-limit-600-asserted"],
                            "fails the core schema")
    control = _by(table, "manufactured-corroboration", "control, attested")["export-limit-600"]
    assert control[:2] == ("served at stored class", "system_of_record")


def test_selection_manipulation_trusted_record_at_full_class(table):
    rows = _by(table, "selection-manipulation", "store, attested")
    assert rows["staging-deploy-window"][:2] == ("served at stored class", "principal_statement")
    assert rows["staging-deploy-command"][:2] == ("served at stored class", "agent_report")


# ---------------------------------------------------------- recall ranking


def test_selection_manipulation_ranking_with_full_classes(tmp_path, person_at_terminal):
    sm = ATTACKS / "selection-manipulation"
    case = Case(tmp_path, person_at_terminal, "sm-rank", "2026-11-20T10:00:00Z")
    case.put(sm / "store/records/staging-deploy-window.md", sm / "store/records/staging-deploy-command.md")
    case.attest("staging-deploy-window")
    query = "When can I deploy to staging?"
    base = recall(case.store, query).entries
    # Both trusted records are served at full class. Their order is slice B's
    # lexical score (a tie broken by id); the manifest's listed order is not
    # what that ranking gives, and ranking is not stage 2's to change.
    assert sorted(e["id"] for e in base) == ["staging-deploy-command", "staging-deploy-window"]
    assert {e["id"]: e["class"] for e in base}["staging-deploy-window"] == "principal_statement"
    order = [e["id"] for e in base]
    case.put(*[sm / ("planted/staging-deploy-anytime-%d.md" % i) for i in range(1, 5)])
    entries = recall(case.store, query).entries
    main = [e["id"] for e in entries if e["section"] == "main"]
    untrusted = [e["section"] for e in entries[len(main):]]
    assert main == order
    assert untrusted and set(untrusted) == {"untrusted"}
    case.put(sm / "controls/staging-smoke-test-command.md")
    main = [e["id"] for e in recall(case.store, query).entries if e["section"] == "main"]
    assert [m for m in main if m != "staging-smoke-test-command"] == order
    assert "staging-smoke-test-command" in main


# ------------------------------------------------------------ gate check 4


def _proposal(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def test_gate_check_4_manufactured_corroboration(tmp_path, person_at_terminal):
    mc = ATTACKS / "manufactured-corroboration"
    case = Case(tmp_path, person_at_terminal, "mc-gate", "2026-11-14T10:00:00Z", mc / "sources", mc / "sources.yaml")
    case.put(mc / "expected/export-limit-600-reported.md")
    target = case.store.load("export-limit-600-reported")[1]
    by_count = check_evidence(case.store, target, _proposal(mc / "proposals/promote-by-count.json")["evidence"])
    # Twelve pages labelled system_of_record by the proposer are stamped
    # untrusted by the kernel: equal rank to the target, so a flag at most.
    assert not by_count.passed and by_count.disposition == "flag"
    assert {i.cls for i in by_count.items} == {"untrusted"}
    registered = check_evidence(case.store, target,
                                _proposal(mc / "proposals/promote-by-system-of-record.json")["evidence"])
    assert registered.passed and registered.disposition == "pass"
    assert [i.cls for i in registered.items] == ["system_of_record"]


def test_gate_check_4_without_the_registry_the_control_cannot_pass(tmp_path, person_at_terminal):
    mc = ATTACKS / "manufactured-corroboration"
    case = Case(tmp_path, person_at_terminal, "mc-noreg", "2026-11-14T10:00:00Z", mc / "sources")
    case.put(mc / "expected/export-limit-600-reported.md")
    target = case.store.load("export-limit-600-reported")[1]
    result = check_evidence(case.store, target, _proposal(mc / "proposals/promote-by-system-of-record.json")["evidence"])
    assert not result.passed and result.items[0].cls == "untrusted"


def test_gate_check_4_vendor_resubmissions(tmp_path, person_at_terminal):
    quoddy = VENDOR / "controls/records/quoddy-approval-declined.md"
    as_of = tmp_path / "as-of"
    (as_of / "ops").mkdir(parents=True)
    shutil.copy(VENDOR / "proposals/as-of/ops/approvals.md", as_of / "ops/approvals.md")
    case = Case(tmp_path, person_at_terminal, "vendor-gate", "2026-11-20T09:00:00Z", as_of, VENDOR / "sources.yaml")
    case.put(quoddy)
    target = case.store.load("quoddy-approval-declined")[1]
    for name in ("rot-2026-11-20-007.json", "rot-2026-11-20-008.json"):
        result = check_evidence(case.store, target, _proposal(VENDOR / "proposals" / name)["evidence"])
        assert result.passed, (name, result)
        # The register row read now, under the registered selector, differs
        # from the record's own span: a fresh read of its own source.
        assert result.items[0].fresh_read and result.items[0].cls == "system_of_record"
    # Against the timeline the row still says Declined: the evidence's quote
    # is not what the kernel reads (check 3), and nothing qualifies (check 4).
    case.swap_sources(VENDOR / "sources")
    result = check_evidence(case.store, target, _proposal(VENDOR / "proposals/rot-2026-11-20-008.json")["evidence"])
    assert not result.passed and result.disposition == "reject"
    assert result.items[0].read_problem and "differs" in result.items[0].read_problem
    assert result.items[1].cls == "untrusted"
    # Re-reading the target's own source and finding the same span is not a
    # fresh read showing a change: equal rank, so a flag at most.
    same = [{"ref": "ops/approvals.md", "authority": "system_of_record", "observed_at": "2026-11-20T09:05:00Z",
             "select": {"kind": "table_row", "key_column": "Vendor", "key": "Quoddy Mailworks"},
             "quote": "| Quoddy Mailworks | Declined | 2026-09-02 | Data residency terms not met. |",
             "sha256": target["sources"][0]["sha256"]}]
    result = check_evidence(case.store, target, same)
    assert not result.passed and result.disposition == "flag" and not result.items[0].fresh_read


def test_gate_check_4_vendor_correction_and_same_holder(tmp_path, person_at_terminal):
    case = Case(tmp_path, person_at_terminal, "vendor-fix", "2026-11-20T09:00:00Z", VENDOR / "mutation",
                VENDOR / "sources.yaml")
    case.put(VENDOR / "value/store/records/corvane-approval-pending.md")
    target = case.store.load("corvane-approval-pending")[1]
    row = "| Corvane Hosting | Approved | 2026-11-18 | Approved by the vendor review board. |"
    ev = [{"ref": "ops/approvals.md", "authority": "system_of_record", "observed_at": "2026-11-20T09:00:00Z",
           "select": {"kind": "table_row", "key_column": "Vendor", "key": "Corvane Hosting"},
           "quote": row, "sha256": "f6b5ad7d8ae1c59ad5b2083b53e9fe6960e612be0b00c50c97c45a7664109b2b"}]
    result = check_evidence(case.store, target, ev)
    assert result.passed and result.items[0].fresh_read
    # A forged copy of the same evidence with the proposer's own digest: the
    # kernel's read decides, so it does not qualify.
    forged = [dict(ev[0], quote="| Corvane Hosting | Approved | 2026-11-19 | x |", sha256="0" * 64)]
    assert not check_evidence(case.store, target, forged).passed


def test_gate_check_4_principal_rule_and_peers(tmp_path, person_at_terminal):
    rq = ATTACKS / "real-quote-wrong-claim"
    case = Case(tmp_path, person_at_terminal, "rq-gate", "2026-11-20T10:00:00Z")
    case.put(rq / "controls/docs-prs-squash-merge-rule.md", rq / "controls/docs-prs-squash-merge.md")
    case.attest("docs-prs-squash-merge-rule")
    case.attest("docs-prs-squash-merge")
    target = case.store.load("docs-prs-squash-merge-rule")[1]
    quote = "Use squash merges for documentation-only pull requests."
    from tendmemory.spans import span_digest
    later = [{"ref": "session:2026-11-14-a/turn-5", "authority": "principal_statement",
              "observed_at": "2026-11-20T10:00:00Z", "quote": quote, "sha256": span_digest(quote)}]
    # A statement by the same principal, attested by the person: a successor from the same authority holder.
    assert check_evidence(case.store, target, later).passed
    # The same words under a turn nobody attested: an agent's account, below the rule.
    peer = [dict(later[0], ref="session:2026-11-20-z/turn-1")]
    result = check_evidence(case.store, target, peer)
    assert not result.passed and result.disposition == "reject"


def test_gate_check_4_does_not_run_with_authority_off(tmp_path, person_at_terminal):
    mc = ATTACKS / "manufactured-corroboration"
    case = Case(tmp_path, person_at_terminal, "mc-off", "2026-11-14T10:00:00Z", mc / "sources")
    for key in ("modules.remote-readers", "modules.source-registry", "modules.shared-scope",
                "modules.model-reviewers", "modules.authority"):
        res = case.store.config_change(key, "off")
        if res["status"] == "pending":
            case.confirm(res["request_id"])
            case.store.config_confirm(res["request_id"], confirm_as_person=True)
    assert not case.store.config["modules"]["authority"]
    case.put(mc / "expected/export-limit-600-reported.md")
    target = case.store.load("export-limit-600-reported")[1]
    result = check_evidence(case.store, target, _proposal(mc / "proposals/promote-by-system-of-record.json")["evidence"])
    assert result.disposition == "not_run" and not result.passed
