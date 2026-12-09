"""`tendmem migrate`: moving a store between spec minor versions (SPEC section 4,
ROADMAP stage 8, the 0.2 gate).

The shipped registry holds spec 1.0 only. The `spec11` fixture registers a
test-only spec 1.1 that adds one optional field, `test_only_note`, so the
upgrade, the lossless downgrade and the downgrade refusal all run for real.
No release ships 1.1.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tendmemory import SPEC_VERSION
from tendmemory import migrate as mg
from tendmemory import person
from tendmemory import schema as sch
from tendmemory.person import PersonRequired
from tendmemory.recordfile import read_text, split_record_file
from tendmemory.store import Store, StoreError

from conftest import REPO, basic_input, make_store

FIELD = "test_only_note"
NEWER_FIXTURE = REPO / "tests" / "data" / "migrate-newer-field"
EXAMPLE_PROFILES = {"fast-test-command": "minimal", "billing-event-sourcing-declined": "strict"}


@pytest.fixture
def at_terminal(monkeypatch):
    def ask(prompt):
        return prompt.split("Type ", 1)[1].split(" to confirm", 1)[0]

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", ask)


def _spec11(upgrade=None):
    versions = dict(mg.VERSIONS)
    versions["1.1"] = mg.Version("1.1", added={FIELD: {"type": "string", "minLength": 1, "maxLength": 200}})
    step = mg.Step("1.0", "1.1", upgrade=upgrade) if upgrade else mg.Step("1.0", "1.1")
    return versions, (step,)


@pytest.fixture
def spec11(monkeypatch):
    versions, steps = _spec11()
    monkeypatch.setattr(mg, "VERSIONS", versions)
    monkeypatch.setattr(mg, "STEPS", steps)
    return monkeypatch


def _git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _seed(store, files):
    """Copy record files into the store as a person would, in one commit."""
    for src, d in files:
        dest = store.root / d / Path(src).name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
    _git(store.root, "add", "-A")
    _git(store.root, "commit", "-q", "-m", "seed records")


def _record_bytes(store):
    out = {}
    for d in ("records", "review", "history", "inbox"):
        for p in sorted((store.root / d).glob("*.md")):
            out[p.relative_to(store.root).as_posix()] = p.read_bytes()
    return out


def _migrate(store, to):
    plan = mg.plan(store, to)
    result = mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    return plan, result


def _example_files():
    out = []
    for p in sorted((REPO / "examples").rglob("*.md")):
        if p.name == "README.md":
            continue
        out.append((p, "history" if p.parent.name == "history" else "records"))
    assert len(out) >= 9
    return out


def _fixture_stores():
    from tendmemory import evalsupport

    dirs = evalsupport.store_dirs()
    assert len(dirs) >= 6
    out = []
    for d in dirs:
        files = [(p, p.parent.name) for p in sorted(d.rglob("*.md"))]
        assert files, d
        out.append((d, files))
    return out


# ------------------------------------------------------------ the registry


def test_shipped_registry_tops_out_at_the_spec_version():
    assert mg.latest() == SPEC_VERSION
    assert sorted(mg.VERSIONS) == ["1.0"] and mg.STEPS == ()
    assert FIELD not in sch.RECORD_SCHEMA["properties"]


def test_versions_are_quoted_major_minor_strings():
    assert mg.parse_version("1.0") == (1, 0)
    assert mg.parse_version("1.10") == (1, 10)
    for bad in (1.0, "1", "1.0.0", "v1.0", None, True, " 1.0"):
        with pytest.raises(mg.MigrateError):
            mg.parse_version(bad)


def test_the_newer_field_fixture_is_valid_only_at_spec_11(spec11):
    record, _ = split_record_file(read_text(NEWER_FIXTURE / "records" / "staging-deploy-command.md"))
    assert record[FIELD]
    assert mg.record_errors_at(record, "standard", "1.1") == []
    errors = mg.record_errors_at(record, "standard", "1.0")
    assert any("written to a newer minor version" in e and "1.1" in e and FIELD in e for e in errors), errors


# ------------------------------------------------------------ the 0.2 gate


@pytest.mark.parametrize("profile", ["minimal", "standard", "strict"])
def test_every_example_round_trips_unchanged(tmp_path, clock, spec11, at_terminal, profile):
    store = make_store(tmp_path, clock, profile)
    _seed(store, _example_files())
    before = _record_bytes(store)
    plan, result = _migrate(store, "1.1")
    assert plan["from"] == "1.0" and plan["to"] == "1.1"
    assert len([i for i in plan["items"] if i["action"] == mg.RECORD_ACTION]) == len(before)
    assert Store(store.root).config["spec_version"] == "1.1"
    assert Store(store.root).config_warning is None
    assert _record_bytes(store) == before
    _migrate(store, "1.0")
    again = Store(store.root)
    assert again.config["spec_version"] == "1.0" and again.config_warning is None
    assert _record_bytes(store) == before


def test_every_store_fixture_round_trips_unchanged(tmp_path, clock, spec11, at_terminal):
    for n, (d, files) in enumerate(_fixture_stores()):
        store = make_store(tmp_path / str(n), clock)
        _seed(store, files)
        before = _record_bytes(store)
        assert len(before) == len(files)
        _migrate(store, "1.1")
        assert _record_bytes(store) == before, d
        _migrate(store, "1.0")
        assert _record_bytes(store) == before, d
        assert Store(store.root).config["spec_version"] == "1.0"


def test_a_store_using_the_newer_field_upgrades_and_refuses_to_downgrade(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    _migrate(store, "1.1")
    _seed(store, [(NEWER_FIXTURE / "records" / "staging-deploy-command.md", "records")])
    before = _record_bytes(store)
    runs = sorted((store.root / "proposals").glob("*-migrate-*"))
    with pytest.raises(mg.MigrateError) as exc:
        mg.plan(store, "1.0")
    msg = str(exc.value)
    assert "staging-deploy-command" in msg and FIELD in msg and "1.1" in msg
    assert Store(store.root).config["spec_version"] == "1.1"
    assert _record_bytes(store) == before
    assert sorted((store.root / "proposals").glob("*-migrate-*")) == runs


def test_conformance_verdicts_hold_at_every_version_and_through_every_step(spec11):
    cases = json.loads((REPO / "conformance" / "record-cases.json").read_text(encoding="utf-8"))["cases"]
    checked = {"accept": 0, "reject": 0}
    for case in cases:
        if case["schema"] == "sidecar":
            continue
        for version in ("1.0", "1.1"):
            for target in ("1.0", "1.1"):
                if case["schema"] == "record":
                    record, body = case["record"], ""
                    after, _ = mg.migrate_record(record, body, version, target)
                    assert not mg.change_problems(record, after, body, body)
                    rejected = bool(mg.record_errors_at(after, case["profile"], target))
                else:
                    try:
                        record, body = split_record_file(case["file"])
                    except Exception:
                        rejected = True
                    else:
                        after, after_body = mg.migrate_record(record, body, version, target)
                        assert not mg.change_problems(record, after, body, after_body)
                        rejected = bool(mg.file_errors_at(case["file"], target))
                assert rejected == (case["expect"] == "reject"), (case["name"], version, target)
        checked[case["expect"]] += 1
    assert checked["accept"] > 50 and checked["reject"] > 50


def test_examples_keep_their_verdict_at_every_version(spec11):
    for path, _ in _example_files():
        text = read_text(path)
        record, _ = split_record_file(text)
        profile = EXAMPLE_PROFILES.get(record["id"], "standard")
        for version in ("1.0", "1.1"):
            assert mg.record_errors_at(record, profile, version) == [], (path, version)
            assert mg.file_errors_at(text, version) == []


# ------------------------------------------------------------ the guard


@pytest.mark.parametrize("field,change,needle", [
    ("claim", lambda r: dict(r, claim=r["claim"] + " Also on Fridays."), "changes its claim"),
    ("sources", lambda r: dict(r, sources=r["sources"][:0]), "changes its sources"),
    ("authority", lambda r: dict(r, authority="system_of_record"), "changes its authority"),
    ("subject", lambda r: dict(r, subject=r["subject"] + "/x"), "changes subject, which"),
    ("dropped", lambda r: {k: v for k, v in r.items() if k != "review"}, "changes review, which"),
])
def test_a_step_that_changes_a_record_is_refused_at_plan(tmp_path, clock, monkeypatch, field, change, needle):
    versions, steps = _spec11(upgrade=lambda record, body: (change(record), body))
    monkeypatch.setattr(mg, "VERSIONS", versions)
    monkeypatch.setattr(mg, "STEPS", steps)
    store = make_store(tmp_path, clock)
    _seed(store, [(REPO / "examples" / "records" / "staging-deploy-command.md", "records")])
    with pytest.raises(mg.MigrateError) as exc:
        mg.plan(store, "1.1")
    assert needle in str(exc.value) and "staging-deploy-command" in str(exc.value)
    assert not list((store.root / "proposals").glob("*-migrate-*"))


def test_a_step_that_changes_the_body_is_refused(tmp_path, clock, monkeypatch):
    versions, steps = _spec11(upgrade=lambda record, body: (record, body + "\nmore\n"))
    monkeypatch.setattr(mg, "VERSIONS", versions)
    monkeypatch.setattr(mg, "STEPS", steps)
    store = make_store(tmp_path, clock)
    _seed(store, [(REPO / "examples" / "records" / "staging-deploy-command.md", "records")])
    with pytest.raises(mg.MigrateError, match="body"):
        mg.plan(store, "1.1")


def test_change_problems_names_each_protected_field():
    record = {"id": "a", "claim": "x", "sources": [{"ref": "r"}], "authority": "agent_report", "subject": "s"}
    assert mg.change_problems(record, dict(record), "", "") == []
    assert mg.change_problems(record, dict(record, claim="y"), "", "") == ["changes its claim"]
    assert mg.change_problems(record, dict(record, sources=[]), "", "") == ["changes its sources"]
    assert mg.change_problems(record, dict(record, authority="untrusted"), "", "") == ["changes its authority"]
    gone = {k: v for k, v in record.items() if k != "authority"}
    assert mg.change_problems(record, gone, "", "") == ["changes its authority"]
    assert mg.change_problems(record, dict(record, subject="t"), "", "") == [
        "changes subject, which a minor version step may not touch"]
    assert mg.change_problems(record, dict(record), "a", "b") == ["changes its body"]


def test_the_guard_runs_again_at_apply(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    _seed(store, [(REPO / "examples" / "records" / "staging-deploy-command.md", "records")])
    plan = mg.plan(store, "1.1")
    versions, steps = _spec11(upgrade=lambda record, body: (dict(record, claim="changed"), body))
    spec11.setattr(mg, "STEPS", steps)
    with pytest.raises(mg.MigrateError, match="claim"):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert Store(store.root).config["spec_version"] == "1.0"


# ------------------------------------------------------------ apply binding


def test_apply_needs_the_batch_digest(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    plan = mg.plan(store, "1.1")
    with pytest.raises(mg.MigrateError, match="digest"):
        mg.apply(store, plan["run"], "0" * 64, confirm_as_person=True)
    path = store.root / "proposals" / plan["run"] / "proposals.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["to"] = "1.0"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(mg.MigrateError, match="digest"):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert Store(store.root).config["spec_version"] == "1.0"


def test_apply_needs_a_person(tmp_path, clock, spec11, monkeypatch):
    store = make_store(tmp_path, clock)
    plan = mg.plan(store, "1.1")
    with pytest.raises(PersonRequired):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=False)
    monkeypatch.setattr(person, "is_interactive", lambda: False)
    with pytest.raises(PersonRequired):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert Store(store.root).config["spec_version"] == "1.0"


def test_a_record_changed_since_the_plan_makes_the_batch_stale(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    _seed(store, [(REPO / "examples" / "records" / "staging-deploy-command.md", "records")])
    plan = mg.plan(store, "1.1")
    p = store.root / "records" / "staging-deploy-command.md"
    p.write_bytes(p.read_bytes() + b"\nedited\n")
    _git(store.root, "commit", "-qam", "edit")
    with pytest.raises(mg.MigrateError, match="stale"):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert Store(store.root).config["spec_version"] == "1.0"


def test_a_record_added_since_the_plan_makes_the_batch_stale(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    plan = mg.plan(store, "1.1")
    store.capture(basic_input())
    with pytest.raises(mg.MigrateError, match="stale"):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert Store(store.root).config["spec_version"] == "1.0"


def test_a_batch_applies_once(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    plan, _ = _migrate(store, "1.1")
    with pytest.raises(mg.MigrateError, match="already"):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)


def test_an_applied_batch_cannot_be_replayed_after_a_round_trip(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    up, _ = _migrate(store, "1.1")
    _migrate(store, "1.0")
    with pytest.raises(mg.MigrateError, match="already applied"):
        mg.apply(store, up["run"], up["batch_sha256"], confirm_as_person=True)
    assert Store(store.root).config["spec_version"] == "1.0"


def test_the_apply_is_a_receipted_config_change(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    plan, result = _migrate(store, "1.1")
    receipt = json.loads(Path(result["receipt"]).read_text(encoding="utf-8"))
    assert receipt["kind"] == "config" and receipt["action"] == "migrate"
    assert receipt["change"] == {"key": "spec_version", "value": "1.1", "from": "1.0", "run": plan["run"],
                                 "batch_sha256": plan["batch_sha256"]}
    assert Path(result["receipt"]) in Store(store.root).kernel_receipts()[0]


def test_the_batch_uses_the_proposal_run_layout(tmp_path, clock, spec11):
    store = make_store(tmp_path, clock)
    _seed(store, [(REPO / "examples" / "records" / "staging-deploy-command.md", "records")])
    plan = mg.plan(store, "1.1")
    import re

    assert re.match(r"^\d{8}T\d{6}Z-migrate-[a-z0-9]{6}$", plan["run"])
    data = json.loads((store.root / "proposals" / plan["run"] / "proposals.json").read_text(encoding="utf-8"))
    assert data["run"] == plan["run"] and data["curator"] == "migrate" and data["rejected"] == []
    actions = [i["action"] for i in data["items"]]
    assert actions == [mg.RECORD_ACTION, mg.CONFIG_ACTION]
    assert [i["id"] for i in data["items"]] == ["migrate-001", "migrate-002"]
    rec = data["items"][0]
    assert rec["target"] == "staging-deploy-command" and rec["changes"] == []
    assert len(rec["base_sha256"]) == 64
    # The plan is committed, so it is part of the store's record.
    out = subprocess.run(["git", "status", "--porcelain"], cwd=store.root, capture_output=True, text=True).stdout
    assert out.strip() == ""


# ------------------------------------------------------------ refusals


def test_unknown_same_and_cross_major_targets_are_refused(tmp_path, clock, spec11):
    store = make_store(tmp_path, clock)
    for target, needle in (("1.2", "does not know"), ("1.0", "already"), ("2.0", "major"), ("x", "major.minor")):
        with pytest.raises(mg.MigrateError, match=needle):
            mg.plan(store, target)


def test_a_store_newer_than_the_tool_is_refused(tmp_path, clock, monkeypatch, at_terminal):
    versions, steps = _spec11()
    monkeypatch.setattr(mg, "VERSIONS", versions)
    monkeypatch.setattr(mg, "STEPS", steps)
    store = make_store(tmp_path, clock)
    _migrate(store, "1.1")
    # The installed tool knows only 1.0 again.
    monkeypatch.setattr(mg, "VERSIONS", {"1.0": mg.VERSIONS["1.0"]})
    monkeypatch.setattr(mg, "STEPS", ())
    store = Store(store.root, clock=clock)
    for call in (lambda: mg.plan(store, "1.0"), lambda: store.capture(basic_input())):
        with pytest.raises(StoreError) as exc:
            call()
        assert "written to a newer minor version" in str(exc.value) and "1.1" in str(exc.value)
    assert not list((store.root / "records").glob("*.md"))


def test_a_hand_edit_cannot_move_the_spec_version(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    path = store.root / "config.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("spec_version: '1.0'", "spec_version: '1.1'"),
                    encoding="utf-8")
    store = Store(store.root, clock=clock)
    assert store.config_warning
    with pytest.raises(StoreError, match="migrate"):
        store.accept_hand_edit(confirm_as_person=True)
    assert Store(store.root).config["spec_version"] == "1.0"


def test_a_store_without_a_counted_receipt_can_still_accept_its_version(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    _migrate(store, "1.1")
    # Every receipt stops counting: changed in a commit the kernel did not make.
    for p in (store.root / "receipts").glob("*.json"):
        p.write_bytes(p.read_bytes() + b" ")
    _git(store.root, "commit", "-qam", "touch receipts")
    store = Store(store.root, clock=clock)
    assert store.config_warning and store.config["spec_version"] == "1.0"
    store.accept_hand_edit(confirm_as_person=True)
    assert Store(store.root).config["spec_version"] == "1.1"


def test_a_newer_store_is_reported_and_its_newer_records_withheld(tmp_path, clock, monkeypatch, at_terminal):
    versions, steps = _spec11()
    monkeypatch.setattr(mg, "VERSIONS", versions)
    monkeypatch.setattr(mg, "STEPS", steps)
    store = make_store(tmp_path, clock)
    _migrate(store, "1.1")
    _seed(store, [(NEWER_FIXTURE / "records" / "staging-deploy-command.md", "records")])
    monkeypatch.setattr(mg, "VERSIONS", {"1.0": mg.VERSIONS["1.0"]})
    monkeypatch.setattr(mg, "STEPS", ())
    store = Store(store.root, clock=clock)
    got = store.get("staging-deploy-command")
    assert got.record is None and got.body is None
    for report in (store.lint(), store.doctor()):
        assert any("written to a newer minor version" in e and "1.1" in e for e in report.errors), report.errors


def test_cli_status_plan_and_apply(tmp_path, clock, spec11, capsys):
    from tendmemory import cli

    store = make_store(tmp_path, clock)
    root = str(store.root)
    assert cli.main(["--store", root, "migrate"]) == 0
    assert "spec 1.0" in capsys.readouterr().out
    assert cli.main(["--store", root, "migrate", "plan", "--to", "1.1"]) == 0
    out = capsys.readouterr().out
    run = next(line.split()[-1] for line in out.splitlines() if line.startswith("run "))
    digest = next(line.split()[-1] for line in out.splitlines() if line.startswith("batch digest "))
    assert cli.main(["--store", root, "migrate", "show", run]) == 0
    assert "migrate-001" in capsys.readouterr().out
    assert cli.main(["--store", root, "migrate", "apply", run, "--confirm", digest]) == cli.EXIT_PERSON
    assert Store(root).config["spec_version"] == "1.0"
