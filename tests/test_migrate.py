"""`tendmem migrate`: moving a store between spec minor versions (SPEC section 4,
ROADMAP stage 8, the 0.2 gate).

The shipped registry holds spec 1.0 only. The `spec11` fixture registers two
test-only minors: 1.1 adds the optional field `test_only_note`, 1.2 adds
`test_only_tag`. So the upgrade, the lossless downgrade, a round trip of a
store using a newer field, and the downgrade refusal all run for real. No
release ships either.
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
FIELD12 = "test_only_tag"
NEWER_FIXTURE = REPO / "tests" / "data" / "migrate-newer-field" / "records" / "staging-deploy-command.md"
EXAMPLE = REPO / "examples" / "records" / "staging-deploy-command.md"
EXAMPLE_PROFILES = {"fast-test-command": "minimal", "billing-event-sourcing-declined": "strict"}
VERSIONS = ("1.0", "1.1", "1.2")


def _type(prompt):
    return prompt.split("Type ", 1)[1].split(" to confirm", 1)[0]


@pytest.fixture
def at_terminal(monkeypatch):
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", _type)


def _spec11(upgrade=None):
    versions = dict(mg.VERSIONS)
    versions["1.1"] = mg.Version("1.1", added={FIELD: {"type": "string", "minLength": 1, "maxLength": 200}})
    versions["1.2"] = mg.Version("1.2", added={FIELD12: {"type": "string", "minLength": 1, "maxLength": 50}})
    first = mg.Step("1.0", "1.1", upgrade=upgrade) if upgrade else mg.Step("1.0", "1.1")
    return versions, (first, mg.Step("1.1", "1.2"))


def _register(monkeypatch, upgrade=None):
    versions, steps = _spec11(upgrade)
    monkeypatch.setattr(mg, "VERSIONS", versions)
    monkeypatch.setattr(mg, "STEPS", steps)


def _only_10(monkeypatch):
    monkeypatch.setattr(mg, "VERSIONS", {"1.0": mg.Version("1.0")})
    monkeypatch.setattr(mg, "STEPS", ())


@pytest.fixture
def spec11(monkeypatch):
    _register(monkeypatch)
    return monkeypatch


def _git(root, *args):
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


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
        for p in sorted((store.root / d).glob("*")):
            if p.name != ".gitkeep":
                out[p.relative_to(store.root).as_posix()] = p.read_bytes()
    return out


def _migrate(store, to):
    plan = mg.plan(store, to)
    result = mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    return plan, result


def _version(store):
    s = Store(store.root)
    assert s.config_warning is None
    return s.config["spec_version"]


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


def _break_receipts(store):
    """Make every config receipt stop counting: changed in a commit the
    kernel did not make."""
    for p in (store.root / "receipts").glob("*.json"):
        p.write_bytes(p.read_bytes() + b" ")
    _git(store.root, "commit", "-qam", "touch receipts")


# ------------------------------------------------------------ the registry


def test_shipped_registry_tops_out_at_the_spec_version():
    assert mg.latest() == SPEC_VERSION
    assert sorted(mg.VERSIONS) == ["1.0"] and mg.STEPS == ()
    assert FIELD not in sch.RECORD_SCHEMA["properties"] and FIELD12 not in sch.RECORD_SCHEMA["properties"]


def test_versions_are_quoted_major_minor_strings():
    assert mg.parse_version("1.0") == (1, 0)
    assert mg.parse_version("1.10") == (1, 10)
    assert mg.parse_version("9999.9999") == (9999, 9999)
    for bad in (1.0, "1", "1.0.0", "v1.0", None, True, " 1.0", "1.0 ", "1.0\n", "01.0", "1.00",
                "10000.0", "1.10000", "1.-1"):
        with pytest.raises(mg.MigrateError):
            mg.parse_version(bad)


def test_the_newer_field_fixture_is_valid_from_spec_11_only(spec11):
    record, _ = split_record_file(read_text(NEWER_FIXTURE))
    assert record[FIELD]
    assert mg.record_errors_at(record, "standard", "1.1") == []
    assert mg.record_errors_at(record, "standard", "1.2") == []
    errors = mg.record_errors_at(record, "standard", "1.0")
    assert any("written to a newer minor version" in e and "1.1" in e and FIELD in e for e in errors), errors


# ------------------------------------------------------------ the 0.2 gate


@pytest.mark.parametrize("profile", ["minimal", "standard", "strict"])
def test_every_example_round_trips_unchanged(tmp_path, clock, spec11, at_terminal, profile):
    store = make_store(tmp_path, clock, profile)
    _seed(store, _example_files())
    before = _record_bytes(store)
    plan, _ = _migrate(store, "1.1")
    assert plan["from"] == "1.0" and plan["to"] == "1.1"
    assert len([i for i in plan["items"] if i["action"] == mg.RECORD_ACTION]) == len(before)
    assert _version(store) == "1.1" and _record_bytes(store) == before
    _migrate(store, "1.2")
    assert _version(store) == "1.2" and _record_bytes(store) == before
    _migrate(store, "1.0")
    assert _version(store) == "1.0" and _record_bytes(store) == before


def test_every_store_fixture_round_trips_unchanged(tmp_path, clock, spec11, at_terminal):
    for n, (d, files) in enumerate(_fixture_stores()):
        store = make_store(tmp_path / str(n), clock)
        _seed(store, files)
        before = _record_bytes(store)
        assert len(before) == len(files)
        _migrate(store, "1.2")
        assert _record_bytes(store) == before, d
        _migrate(store, "1.0")
        assert _record_bytes(store) == before, d
        assert _version(store) == "1.0"


def test_a_store_using_a_newer_field_round_trips_and_refuses_to_drop_it(tmp_path, clock, spec11, at_terminal):
    # A store declared 1.1 holding the 1.1 field goes to 1.2 and back with
    # every byte kept; its downgrade below 1.1 is refused.
    store = make_store(tmp_path, clock)
    _migrate(store, "1.1")
    _seed(store, [(NEWER_FIXTURE, "records")])
    store = Store(store.root, clock=clock)
    record, _ = split_record_file(read_text(store.root / "records" / NEWER_FIXTURE.name))
    assert store._validate_for_profile(record) == []
    before = _record_bytes(store)
    _migrate(store, "1.2")
    assert _version(store) == "1.2" and _record_bytes(store) == before
    _migrate(store, "1.1")
    assert _version(store) == "1.1" and _record_bytes(store) == before
    runs = sorted((store.root / "proposals").glob("*-migrate-*"))
    with pytest.raises(mg.MigrateError) as exc:
        mg.plan(store, "1.0")
    msg = str(exc.value)
    assert "staging-deploy-command" in msg and FIELD in msg and "1.1" in msg
    assert _version(store) == "1.1" and _record_bytes(store) == before
    assert sorted((store.root / "proposals").glob("*-migrate-*")) == runs


def test_conformance_verdicts_hold_at_every_version_and_through_every_step(spec11):
    cases = json.loads((REPO / "conformance" / "record-cases.json").read_text(encoding="utf-8"))["cases"]
    checked = {"accept": 0, "reject": 0}
    for case in cases:
        if case["schema"] == "sidecar":
            continue
        for source in VERSIONS:
            for target in VERSIONS:
                if case["schema"] == "record":
                    record, body = case["record"], ""
                    after, after_body = mg.migrate_record(record, body, source, target)
                    assert not mg.change_problems(record, after, body, after_body)
                    rejected = bool(mg.record_errors_at(after, case["profile"], target))
                else:
                    try:
                        record, body = split_record_file(case["file"])
                    except Exception:
                        rejected = True
                    else:
                        after, after_body = mg.migrate_record(record, body, source, target)
                        assert not mg.change_problems(record, after, body, after_body)
                        rejected = bool(mg.file_rule_errors(after, after_body))
                assert rejected == (case["expect"] == "reject"), (case["name"], source, target)
        checked[case["expect"]] += 1
    assert checked == {"accept": 65, "reject": 247}


def test_examples_keep_their_verdict_at_every_version(spec11):
    for path, _ in _example_files():
        record, body = split_record_file(read_text(path))
        profile = EXAMPLE_PROFILES.get(record["id"], "standard")
        for source in VERSIONS:
            for target in VERSIONS:
                after, after_body = mg.migrate_record(record, body, source, target)
                assert mg.record_errors_at(after, profile, target) == [], (path, target)
                assert mg.file_rule_errors(after, after_body) == []


def test_file_rules_still_reject_after_a_step(spec11):
    # The file-rule check runs on the record as the step leaves it, not on
    # the original text.
    record, body = split_record_file(read_text(REPO / "examples" / "records" / "s-7k2m9x4q1d8f.md"))
    assert mg.file_rule_errors(record, body) == []
    assert mg.file_rule_errors(record, "text\n") == ["sensitive stub has a markdown body"]


# ------------------------------------------------------------ the guard


@pytest.mark.parametrize("field,change,needle", [
    ("claim", lambda r: dict(r, claim=r["claim"] + " Also on Fridays."), "changes its claim"),
    ("sources", lambda r: dict(r, sources=r["sources"][:0]), "changes its sources"),
    ("authority", lambda r: dict(r, authority="system_of_record"), "changes its authority"),
    ("subject", lambda r: dict(r, subject=r["subject"] + "/x"), "changes subject, which"),
    ("dropped", lambda r: {k: v for k, v in r.items() if k != "review"}, "changes review, which"),
])
def test_a_step_that_changes_a_record_is_refused_at_plan(tmp_path, clock, monkeypatch, field, change, needle):
    _register(monkeypatch, upgrade=lambda record, body: (change(record), body))
    store = make_store(tmp_path, clock)
    _seed(store, [(EXAMPLE, "records")])
    with pytest.raises(mg.MigrateError) as exc:
        mg.plan(store, "1.1")
    assert needle in str(exc.value) and "staging-deploy-command" in str(exc.value)
    assert not list((store.root / "proposals").glob("*-migrate-*"))


def test_a_step_that_changes_the_body_is_refused(tmp_path, clock, monkeypatch):
    _register(monkeypatch, upgrade=lambda record, body: (record, body + "\nmore\n"))
    store = make_store(tmp_path, clock)
    _seed(store, [(EXAMPLE, "records")])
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
    _seed(store, [(EXAMPLE, "records")])
    plan = mg.plan(store, "1.1")
    _register(spec11, upgrade=lambda record, body: (dict(record, claim="changed"), body))
    with pytest.raises(mg.MigrateError, match="claim"):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert _version(store) == "1.0"


# ------------------------------------------------------------ binding to HEAD


def test_plan_refuses_while_the_store_differs_from_its_last_commit(tmp_path, clock, spec11):
    store = make_store(tmp_path, clock)
    _seed(store, [(EXAMPLE, "records")])
    p = store.root / "records" / EXAMPLE.name
    original = p.read_bytes()
    p.write_bytes(original + b"\nedited\n")
    with pytest.raises(mg.MigrateError, match="last commit"):
        mg.plan(store, "1.1")
    _git(store.root, "add", "-A")  # staged, not committed
    with pytest.raises(mg.MigrateError, match="last commit"):
        mg.plan(store, "1.1")
    _git(store.root, "reset", "-q", "--hard")
    (store.root / "records" / "untracked.md").write_bytes(original)
    with pytest.raises(mg.MigrateError, match="untracked.md"):
        mg.plan(store, "1.1")


def test_a_downgrade_is_checked_against_the_committed_records(tmp_path, clock, spec11, at_terminal):
    # The commit still holds the 1.1 field; an uncommitted edit that drops it
    # must not let the downgrade through, at plan or at apply.
    store = make_store(tmp_path, clock)
    _migrate(store, "1.1")
    p = store.root / "records" / NEWER_FIXTURE.name
    stripped = read_text(NEWER_FIXTURE).replace("test_only_note: Added by the test-only spec 1.1, which no "
                                                 "release ships.\n", "")
    assert stripped != read_text(NEWER_FIXTURE)
    p.parent.mkdir(exist_ok=True)
    p.write_text(stripped, encoding="utf-8", newline="\n")
    _git(store.root, "add", "-A")
    _git(store.root, "commit", "-qm", "without the field")
    plan = mg.plan(store, "1.0")
    # After the plan, the committed record gains the field; the working tree
    # is put back without it.
    shutil.copyfile(NEWER_FIXTURE, p)
    _git(store.root, "commit", "-qam", "with the field")
    p.write_text(stripped, encoding="utf-8", newline="\n")
    with pytest.raises(mg.MigrateError, match="last commit"):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert _version(store) == "1.1"


def test_an_inbox_draft_is_bound_and_its_change_refuses_the_batch(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    draft = store.root / "inbox" / "draft-1.json"
    draft.write_text(json.dumps({"record": {"id": "draft-1", "claim": "x"}}), encoding="utf-8")
    _git(store.root, "add", "-A")
    _git(store.root, "commit", "-qm", "draft")
    plan = mg.plan(store, "1.1")
    inbox = [i for i in plan["items"] if i["action"] == mg.INBOX_ACTION]
    assert [i["path"] for i in inbox] == ["inbox/draft-1.json"]
    assert "inbox/draft-1.json" in mg.show(store, plan["run"])
    draft.write_text(json.dumps({"record": {"id": "draft-1", "claim": "y"}}), encoding="utf-8")
    _git(store.root, "commit", "-qam", "edit draft")
    with pytest.raises(mg.MigrateError, match="stale"):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    plan = mg.plan(store, "1.1")
    (store.root / "inbox" / "draft-2.json").write_text("{}", encoding="utf-8")
    _git(store.root, "add", "-A")
    _git(store.root, "commit", "-qm", "another draft")
    with pytest.raises(mg.MigrateError, match="stale"):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert _version(store) == "1.0"


def test_an_ignored_file_under_a_bound_directory_refuses_the_plan(tmp_path, clock, spec11):
    # git status does not show an ignored draft; the batch would bind a file
    # the commit lacks.
    store = make_store(tmp_path, clock)
    exclude = store.root / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with open(exclude, "a", encoding="utf-8") as fh:
        fh.write("\ninbox/hidden.json\n")
    (store.root / "inbox" / "hidden.json").write_text("{}", encoding="utf-8")
    assert _git(store.root, "status", "--porcelain").strip() == ""
    with pytest.raises(mg.MigrateError, match="hidden.json"):
        mg.plan(store, "1.1")


def test_a_committed_symlink_refuses_the_plan(tmp_path, clock, spec11):
    store = make_store(tmp_path, clock)
    target = tmp_path / "outside.md"
    shutil.copyfile(EXAMPLE, target)
    link = store.root / "records" / EXAMPLE.name
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this platform cannot create a symlink")
    _git(store.root, "add", "-A")
    _git(store.root, "commit", "-qm", "a symlink")
    if _git(store.root, "ls-files", "-s", "records/" + link.name).split()[0] != "120000":
        pytest.skip("git stored the link as a regular file (core.symlinks off)")
    with pytest.raises(mg.MigrateError, match="not regular files"):
        mg.plan(store, "1.1")


def test_the_batch_holds_the_committed_bytes(tmp_path, clock, spec11):
    store = make_store(tmp_path, clock)
    _seed(store, [(EXAMPLE, "records")])
    plan = mg.plan(store, "1.1")
    item = next(i for i in plan["items"] if i["action"] == mg.RECORD_ACTION)
    blob = subprocess.run(["git", "show", "HEAD:records/" + EXAMPLE.name], cwd=store.root, check=True,
                          capture_output=True).stdout
    from tendmemory.spans import file_digest
    assert item["base_sha256"] == file_digest(blob)


def test_a_failed_commit_leaves_the_store_as_it_was(tmp_path, clock, spec11, at_terminal, monkeypatch):
    store = make_store(tmp_path, clock)
    plan = mg.plan(store, "1.1")
    before_cfg = (store.root / "config.yaml").read_bytes()
    before_receipts = sorted(p.name for p in (store.root / "receipts").glob("*.json"))

    def boom(*a, **kw):
        raise StoreError("simulated commit failure")

    # Scoped, so the autouse git identity from conftest stays in place.
    with monkeypatch.context() as m:
        m.setattr(Store, "_commit", boom)
        with pytest.raises(StoreError, match="simulated"):
            mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert (store.root / "config.yaml").read_bytes() == before_cfg
    assert sorted(p.name for p in (store.root / "receipts").glob("*.json")) == before_receipts
    assert _git(store.root, "status", "--porcelain").strip() == ""
    mg.apply(Store(store.root, clock=clock), plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert _version(store) == "1.1"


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
    assert _version(store) == "1.0"


def test_apply_needs_a_person(tmp_path, clock, spec11, monkeypatch):
    store = make_store(tmp_path, clock)
    plan = mg.plan(store, "1.1")
    with pytest.raises(PersonRequired):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=False)
    monkeypatch.setattr(person, "is_interactive", lambda: False)
    with pytest.raises(PersonRequired):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert _version(store) == "1.0"


def test_a_record_changed_since_the_plan_makes_the_batch_stale(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    _seed(store, [(EXAMPLE, "records")])
    plan = mg.plan(store, "1.1")
    p = store.root / "records" / EXAMPLE.name
    p.write_bytes(p.read_bytes() + b"\nedited\n")
    _git(store.root, "commit", "-qam", "edit")
    with pytest.raises(mg.MigrateError, match="stale"):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert _version(store) == "1.0"


def test_a_record_added_since_the_plan_makes_the_batch_stale(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    plan = mg.plan(store, "1.1")
    store.capture(basic_input())
    with pytest.raises(mg.MigrateError, match="stale"):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert _version(store) == "1.0"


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
    assert _version(store) == "1.0"


def test_replay_is_refused_when_the_receipt_no_longer_counts(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    up, result = _migrate(store, "1.1")
    _migrate(store, "1.0")
    receipt = Path(result["receipt"])
    receipt.write_bytes(receipt.read_bytes() + b" ")
    _git(store.root, "commit", "-qam", "alter a receipt")
    assert receipt not in Store(store.root).kernel_receipts()[0]
    with pytest.raises(mg.MigrateError, match="already applied"):
        mg.apply(Store(store.root, clock=clock), up["run"], up["batch_sha256"], confirm_as_person=True)


@pytest.mark.parametrize("edit", ["deleted", "committed deletion", "rewritten", "malformed"])
def test_replay_checks_original_receipt_after_a_round_trip(tmp_path, clock, spec11, at_terminal, edit):
    store = make_store(tmp_path, clock)
    up, result = _migrate(store, "1.1")
    _migrate(store, "1.0")
    receipt = result["receipt"]
    if edit == "rewritten":
        receipt.write_bytes(b"{}\n")
    elif edit == "malformed":
        receipt.write_bytes(b"\xff")
    else:
        receipt.unlink()
    if edit in ("committed deletion", "rewritten"):
        _git(store.root, "commit", "-qam", "change old receipt")
    # The latest config remains approved. Only the applied run is spent.
    reopened = Store(store.root, clock=clock)
    assert not reopened.config_warning
    spec11.setattr(person, "ask", lambda _: pytest.fail("asked again about an applied batch"))
    with pytest.raises(mg.MigrateError, match="already applied"):
        mg.apply(reopened, up["run"], up["batch_sha256"], confirm_as_person=True)
    assert _version(reopened) == "1.0"
    assert mg._used(reopened, "unrelated-run") is None


@pytest.mark.parametrize("edit,reason", [
    ("batch", "batch digest"),
    ("linked batch", "no readable migrate run"),
    ("record", "stale"),
    ("draft", "last commit"),
    ("configuration", "last config receipt"),
    ("approval", "no config receipt"),
    ("use", "already applied"),
    ("step", "changes its claim"),
])
def test_apply_checks_again_after_the_prompt(tmp_path, clock, spec11, at_terminal, edit, reason):
    store = make_store(tmp_path, clock)
    _seed(store, [(EXAMPLE, "records")])
    plan = mg.plan(store, "1.1")
    config = store.root / "config.yaml"
    state = {}

    def edit_during_prompt(prompt):
        if edit in ("batch", "linked batch"):
            batch = store.root / "proposals" / plan["run"] / "proposals.json"
            if edit == "batch":
                batch.write_bytes(batch.read_bytes() + b" ")
            else:
                moved = tmp_path / "batch.json"
                batch.rename(moved)
                try:
                    batch.symlink_to(moved)
                except OSError:
                    pytest.skip("this platform cannot create a symlink")
        elif edit == "record":
            path = store.root / "records" / EXAMPLE.name
            path.write_bytes(path.read_bytes() + b"changed\n")
            _git(store.root, "commit", "-qam", "record changed")
        elif edit == "draft":
            (store.root / "inbox" / "draft.json").write_bytes(b"{}")
        elif edit == "configuration":
            config.write_bytes(config.read_bytes() + b"# edited\n")
        elif edit == "approval":
            store._receipt_paths()[0].unlink()
        elif edit == "use":
            store._write_receipt({"kind": "config", "change": {"run": plan["run"]}})
        else:
            _register(spec11, upgrade=lambda record, body: (dict(record, claim="changed"), body))
        state.update(head=_git(store.root, "rev-parse", "HEAD"), config=config.read_bytes(),
                     receipts=store._receipt_paths())
        return _type(prompt)

    spec11.setattr(person, "ask", edit_during_prompt)
    with pytest.raises(StoreError, match=reason):
        mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert _git(store.root, "rev-parse", "HEAD") == state["head"]
    assert config.read_bytes() == state["config"]
    assert store._receipt_paths() == state["receipts"]


def test_the_apply_is_a_receipted_config_change(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    plan, result = _migrate(store, "1.1")
    receipt = json.loads(Path(result["receipt"]).read_text(encoding="utf-8"))
    assert receipt["kind"] == "config" and receipt["action"] == "migrate"
    assert receipt["change"] == {"key": "spec_version", "value": "1.1", "from": "1.0", "run": plan["run"],
                                 "batch_sha256": plan["batch_sha256"]}
    assert Path(result["receipt"]) in Store(store.root).kernel_receipts()[0]


def test_the_batch_uses_the_proposal_run_layout(tmp_path, clock, spec11):
    import re

    store = make_store(tmp_path, clock)
    _seed(store, [(EXAMPLE, "records")])
    plan = mg.plan(store, "1.1")
    assert re.fullmatch(r"\d{8}T\d{6}Z-migrate-[a-z0-9]{6}", plan["run"])
    data = json.loads((store.root / "proposals" / plan["run"] / "proposals.json").read_text(encoding="utf-8"))
    assert data["run"] == plan["run"] and data["curator"] == "migrate" and data["rejected"] == []
    assert [i["action"] for i in data["items"]] == [mg.RECORD_ACTION, mg.CONFIG_ACTION]
    assert [i["id"] for i in data["items"]] == ["migrate-001", "migrate-002"]
    rec = data["items"][0]
    assert rec["target"] == "staging-deploy-command" and rec["changes"] == []
    assert len(rec["base_sha256"]) == 64
    assert _git(store.root, "status", "--porcelain").strip() == ""


# ------------------------------------------------------------ refusals


def test_unknown_same_and_cross_major_targets_are_refused(tmp_path, clock, spec11):
    store = make_store(tmp_path, clock)
    for target, needle in (("1.3", "does not know"), ("1.0", "already"), ("2.0", "major"), ("x", "major.minor")):
        with pytest.raises(mg.MigrateError, match=needle):
            mg.plan(store, target)


def test_a_store_newer_than_the_tool_is_refused(tmp_path, clock, monkeypatch, at_terminal):
    _register(monkeypatch)
    store = make_store(tmp_path, clock)
    _migrate(store, "1.1")
    _only_10(monkeypatch)
    store = Store(store.root, clock=clock)
    for call in (lambda: mg.plan(store, "1.0"), lambda: store.capture(basic_input())):
        with pytest.raises(StoreError) as exc:
            call()
        assert "written to a newer minor version" in str(exc.value) and "1.1" in str(exc.value)
    assert not list((store.root / "records").glob("*.md"))


def test_a_newer_store_is_reported_and_its_newer_records_withheld(tmp_path, clock, monkeypatch, at_terminal):
    _register(monkeypatch)
    store = make_store(tmp_path, clock)
    _migrate(store, "1.1")
    _seed(store, [(NEWER_FIXTURE, "records")])
    _only_10(monkeypatch)
    store = Store(store.root, clock=clock)
    got = store.get("staging-deploy-command")
    assert got.record is None and got.body is None
    for report in (store.lint(), store.doctor()):
        assert any("written to a newer minor version" in e and "1.1" in e for e in report.errors), report.errors


def test_records_are_validated_at_the_version_the_store_declares(tmp_path, clock, spec11, at_terminal):
    # A tool that knows 1.1 checks a store declared 1.0 against 1.0, naming
    # the field and the version that added it.
    record, _ = split_record_file(read_text(NEWER_FIXTURE))
    store = make_store(tmp_path, clock)
    errors = store._validate_for_profile(record)
    assert any(FIELD in e and "written to a newer minor version (spec 1.1)" in e for e in errors), errors
    _migrate(store, "1.1")
    assert Store(store.root)._validate_for_profile(record) == []


def test_restore_refuses_a_newer_field_into_an_older_store(tmp_path, clock, spec11, at_terminal):
    from tendmemory import restore as rs
    from tendmemory.export import bundle_from_files

    bundle = bundle_from_files([NEWER_FIXTURE], scope=("project", "infra"))
    older = make_store(tmp_path / "a", clock, scope_level="project", scope_name="infra")
    with pytest.raises(StoreError) as exc:
        rs.plan(bundle, older.config, "2026-12-07T12:00:00Z")
    assert FIELD in str(exc.value) and "1.1" in str(exc.value)
    newer = make_store(tmp_path / "b", clock, scope_level="project", scope_name="infra")
    _migrate(newer, "1.1")
    planned = rs.plan(bundle, Store(newer.root).config, "2026-12-07T12:00:00Z")
    assert len(planned) == 1 and "staging-deploy-command" in repr(planned[0])


# ------------------------------------------------------------ hand edits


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


def test_without_a_counted_receipt_a_known_version_can_be_accepted(tmp_path, clock, spec11, at_terminal):
    store = make_store(tmp_path, clock)
    _migrate(store, "1.1")
    _break_receipts(store)
    store = Store(store.root, clock=clock)
    # The safest preset carries the shipped SPEC_VERSION, not the store's.
    assert store.config_warning and store.config["spec_version"] == SPEC_VERSION
    store.accept_hand_edit(confirm_as_person=True)
    assert _version(store) == "1.1"


@pytest.mark.parametrize("value,needle", [
    (None, "no spec_version"), ("'1.0.0'", "major.minor"), ("1.1", "major.minor"),
    ("'1.7'", "newer minor version"), ("'2.0'", "different major"),
])
def test_without_a_counted_receipt_a_bad_version_is_refused(tmp_path, clock, spec11, at_terminal, value, needle):
    store = make_store(tmp_path, clock)
    path = store.root / "config.yaml"
    text = path.read_text(encoding="utf-8")
    line = "spec_version: '1.0'\n"
    assert line in text
    path.write_text(text.replace(line, "" if value is None else "spec_version: %s\n" % value), encoding="utf-8")
    _git(store.root, "commit", "-qam", "hand edit")
    _break_receipts(store)
    store = Store(store.root, clock=clock)
    assert store.config_warning
    with pytest.raises(StoreError, match=needle):
        store.accept_hand_edit(confirm_as_person=True)


def test_without_a_counted_receipt_the_older_version_is_checked_against_committed_records(tmp_path, clock,
                                                                                         spec11, at_terminal):
    # The accept commit holds config.yaml and its receipt; the records it
    # leaves are HEAD's, so an uncommitted removal of the field must not pass.
    store = make_store(tmp_path, clock)
    _migrate(store, "1.1")
    _seed(store, [(NEWER_FIXTURE, "records")])
    path = store.root / "config.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("spec_version: '1.1'", "spec_version: '1.0'"),
                    encoding="utf-8")
    _git(store.root, "commit", "-qam", "hand edit down")
    _break_receipts(store)
    rec = store.root / "records" / NEWER_FIXTURE.name
    rec.write_text("".join(l for l in read_text(rec).splitlines(True) if not l.startswith(FIELD + ":")),
                   encoding="utf-8", newline="")
    store = Store(store.root, clock=clock)
    with pytest.raises(StoreError) as exc:
        store.accept_hand_edit(confirm_as_person=True)
    assert FIELD in str(exc.value)


def test_renewal_checks_the_declared_version(tmp_path, clock, spec11, at_terminal):
    # The shipped schema is 1.0. A record using the 1.1 field is renewable in
    # a store declared 1.1, and in a store declared 1.0 the refusal names
    # the field and the version that added it.
    rid = NEWER_FIXTURE.stem
    older = make_store(tmp_path / "a", clock)
    path = older.root / "records" / NEWER_FIXTURE.name
    shutil.copyfile(NEWER_FIXTURE, path)
    got = older._renewable(rid, path)
    assert got[0] is None and got[2].startswith("the record fails the core schema ("), got
    assert FIELD in got[2] and "spec 1.1" in got[2], got[2]
    newer = make_store(tmp_path / "b", clock)
    _migrate(newer, "1.1")
    newer = Store(newer.root, clock=clock)
    path = newer.root / "records" / NEWER_FIXTURE.name
    shutil.copyfile(NEWER_FIXTURE, path)
    got = newer._renewable(rid, path)
    assert got[2] is None and got[0]["id"] == rid, got


def _held(record):
    from tendmemory.export import claim_digest

    return {record["id"]: {"claim_sha256": claim_digest(record.get("claim")),
                           "confirmation": {"by": "owner", "at": "2026-12-07T12:00:00Z"}}}


def test_restore_confirm_checks_the_declared_version(tmp_path, clock, spec11, monkeypatch):
    record, _ = split_record_file(read_text(NEWER_FIXTURE))
    older = make_store(tmp_path / "a", clock)
    _seed(older, [(NEWER_FIXTURE, "records")])
    older = Store(older.root, clock=clock)
    # Scoped, so the autouse git identity from conftest stays in place.
    with monkeypatch.context() as m:
        m.setattr(Store, "_held_confirmations", lambda self: _held(record))
        with pytest.raises(StoreError) as exc:
            older.confirm_restored(record["id"], confirm_as_person=True)
    assert "fails the core schema" in str(exc.value) and FIELD in str(exc.value) and "1.1" in str(exc.value)
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", _type)
    newer = make_store(tmp_path / "b", clock)
    _migrate(newer, "1.1")
    _seed(newer, [(NEWER_FIXTURE, "records")])
    newer = Store(newer.root, clock=clock)
    monkeypatch.setattr(Store, "_held_confirmations", lambda self: _held(record))
    # Past the schema check, the person check is next.
    with pytest.raises(PersonRequired):
        newer.confirm_restored(record["id"], confirm_as_person=False)


def test_entries_under_a_bound_directory_that_are_not_records_or_drafts_refuse(tmp_path, clock, spec11):
    for n, rel in enumerate(("records/UPPER.MD", "inbox/draft.txt", "records/sub/x.md")):
        store = make_store(tmp_path / str(n), clock)
        dest = store.root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(EXAMPLE, dest)
        _git(store.root, "add", "-A")
        _git(store.root, "commit", "-qm", "odd entry")
        with pytest.raises(mg.MigrateError, match="not record files") as exc:
            mg.plan(store, "1.1")
        assert rel in str(exc.value)


def test_apply_takes_the_version_and_config_from_the_committed_config(tmp_path, clock, spec11, at_terminal,
                                                                    monkeypatch):
    # A separate read of the configuration that disagrees with HEAD's bytes
    # must decide neither the source version nor the config written.
    store = make_store(tmp_path, clock)
    plan = mg.plan(store, "1.1")
    real = Store._load_config

    def other_read(self):
        config, warning = real(self)
        return dict(config, spec_version="1.1", principal="not-the-committed-one"), warning

    with monkeypatch.context() as m:
        m.setattr(Store, "_load_config", other_read)
        result = mg.apply(store, plan["run"], plan["batch_sha256"], confirm_as_person=True)
    assert result["from"] == "1.0" and result["to"] == "1.1"
    saved = Store(store.root).config
    assert saved["spec_version"] == "1.1" and saved["principal"] != "not-the-committed-one"
    assert store._read_receipt(result["receipt"])["by"] == saved["principal"]


def test_without_a_counted_receipt_an_older_version_is_checked_against_the_records(tmp_path, clock, spec11,
                                                                                   at_terminal):
    store = make_store(tmp_path, clock)
    _migrate(store, "1.1")
    _seed(store, [(NEWER_FIXTURE, "records")])
    path = store.root / "config.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("spec_version: '1.1'", "spec_version: '1.0'"),
                    encoding="utf-8")
    _git(store.root, "commit", "-qam", "hand edit down")
    _break_receipts(store)
    store = Store(store.root, clock=clock)
    with pytest.raises(StoreError) as exc:
        store.accept_hand_edit(confirm_as_person=True)
    assert "staging-deploy-command" in str(exc.value) and FIELD in str(exc.value)


# ------------------------------------------------------------ the command


def test_cli_status_plan_and_apply(tmp_path, clock, spec11, capsys):
    from tendmemory import cli

    store = make_store(tmp_path, clock)
    root = str(store.root)
    assert cli.main(["--store", root, "migrate"]) == 0
    assert "spec 1.0" in capsys.readouterr().out
    (store.root / "inbox" / "d.json").write_text("{}", encoding="utf-8")
    _git(store.root, "add", "-A")
    _git(store.root, "commit", "-qm", "a draft")
    assert cli.main(["--store", root, "migrate", "plan", "--to", "1.1"]) == 0
    out = capsys.readouterr().out
    assert "0 records and 1 inbox drafts" in out, out
    run = next(line.split()[-1] for line in out.splitlines() if line.startswith("run "))
    digest = next(line.split()[-1] for line in out.splitlines() if line.startswith("batch digest "))
    assert cli.main(["--store", root, "migrate", "show", run]) == 0
    assert "migrate-001" in capsys.readouterr().out
    assert cli.main(["--store", root, "migrate", "apply", run, "--confirm", digest]) == cli.EXIT_PERSON
    assert Store(root).config["spec_version"] == "1.0"


# ------------------------------------------------------------ review fixes


def test_show_refuses_a_deeply_nested_batch_without_echoing_it(tmp_path, clock, spec11, capsys):
    from tendmemory import cli

    store = make_store(tmp_path, clock)
    run = mg.plan(store, "1.1")["run"]
    path = store.root / "proposals" / run / "proposals.json"
    path.write_bytes(b"[" * 50000 + b'"private payload"' + b"]" * 50000)
    _git(store.root, "commit", "-qam", "nested batch")
    head = _git(store.root, "rev-parse", "HEAD")
    assert cli.main(["--store", str(store.root), "migrate", "show", run]) == cli.EXIT_REFUSED
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == "refused: no readable migrate run " + run
    assert _git(store.root, "rev-parse", "HEAD") == head
    assert not _git(store.root, "status", "--porcelain")


@pytest.mark.parametrize("where,key", [
    ("run", "from"), ("run", "to"),
    ("draft", "id"), ("draft", "action"), ("draft", "path"), ("draft", "base_sha256"),
    ("config", "id"), ("config", "action"), ("config", "from"), ("config", "to"),
])
def test_show_keeps_every_stored_field_on_its_line(tmp_path, clock, spec11, where, key):
    # Issue #38: a stored proposal field with a line feed must not print a
    # line that looks like a review entry the kernel wrote.
    store = make_store(tmp_path, clock)
    (store.root / "inbox" / "d.json").write_text("{}", encoding="utf-8")
    _git(store.root, "add", "-A")
    _git(store.root, "commit", "-qm", "a draft")
    plan = mg.plan(store, "1.1")
    path = store.root / "proposals" / plan["run"] / "proposals.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    forged = "x\nitem migrate-999 record records/forged.md unchanged (000000000000)"
    if where == "run":
        data[key] = forged
    else:
        action = mg.CONFIG_ACTION if where == "config" else mg.INBOX_ACTION
        item = next(i for i in data["items"] if i["action"] == action)
        item[key] = forged
    path.write_text(json.dumps(data), encoding="utf-8")
    out = mg.show(store, plan["run"])
    lines = out.splitlines()
    assert len(lines) == 1 + len(data["items"]), out
    assert not any(l.startswith("item migrate-999") for l in lines), out
    assert "\\u000a" in out, out


def test_a_hand_edit_cannot_commit_to_a_newer_spec_store(tmp_path, clock, monkeypatch):
    # Issue #39: with a counted receipt at a newer spec and the hand edit
    # keeping it, the refusal comes before the person is asked.
    asked = []
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: asked.append(prompt) or _type(prompt))
    _register(monkeypatch)
    store = make_store(tmp_path, clock)
    _migrate(store, "1.1")
    _only_10(monkeypatch)
    asked.clear()
    path = store.root / "config.yaml"
    text = path.read_text(encoding="utf-8")
    assert "profile: standard" in text and "spec_version: '1.1'" in text
    path.write_text(text.replace("profile: standard", "profile: minimal"), encoding="utf-8", newline="\n")
    head = _git(store.root, "rev-parse", "HEAD")
    receipts = sorted(p.name for p in (store.root / "receipts").glob("*"))
    store = Store(store.root, clock=clock)
    assert store.config_warning
    with pytest.raises(StoreError, match="newer minor version"):
        store.accept_hand_edit(confirm_as_person=True)
    assert asked == []
    assert _git(store.root, "rev-parse", "HEAD") == head
    assert sorted(p.name for p in (store.root / "receipts").glob("*")) == receipts


def _git_in(root, stdin_text, *args):
    out = subprocess.run(
        ["git", *args], cwd=root, input=stdin_text.encode("utf-8"), check=True, capture_output=True
    ).stdout
    return out.decode("utf-8")


def _commit_empty_subtrees(root, parent_dir, names):
    """Attach forged empty tree objects under ``parent_dir`` in a new HEAD
    commit. Each item in ``names`` may be a single segment or nested
    ``a/b`` path relative to ``parent_dir``."""
    empty_tree = _git_in(root, "", "mktree").strip()
    top_entries = {}
    nested = {}
    for name in names:
        if "/" in name:
            head, tail = name.split("/", 1)
            nested.setdefault(head, []).append(tail)
        else:
            top_entries[name] = empty_tree
    for head, tails in nested.items():
        lines = []
        for tail in tails:
            child_name = tail.split("/", 1)[0]
            child_oid = empty_tree
            for part in reversed(tail.split("/")[1:]):
                child_oid = _git_in(root, "040000 tree %s\t%s\n" % (child_oid, part), "mktree").strip()
            lines.append("040000 tree %s\t%s\n" % (child_oid, child_name))
        top_entries[head] = _git_in(root, "".join(lines), "mktree").strip()
    parent_ls = _git(root, "ls-tree", "HEAD:" + parent_dir).replace("\r\n", "\n")
    for name, oid in sorted(top_entries.items()):
        parent_ls += "040000 tree %s\t%s\n" % (oid, name)
    new_parent = _git_in(root, parent_ls, "mktree").strip()
    root_lines = []
    for line in _git(root, "ls-tree", "HEAD").replace("\r\n", "\n").splitlines(True):
        _, _, rel = line.partition("\t")
        if rel.strip() == parent_dir:
            root_lines.append("040000 tree %s\t%s\n" % (new_parent, parent_dir))
        else:
            root_lines.append(line)
    new_root = _git_in(root, "".join(root_lines), "mktree").strip()
    head = _git(root, "rev-parse", "HEAD").strip()
    commit = _git_in(root, "forged empty subtree\n", "commit-tree", new_root, "-p", head).strip()
    _git(root, "update-ref", "HEAD", commit)


def test_bound_path_refusals_report_every_invalid_path(tmp_path, clock, spec11):
    # Issue #37: refusals for invalid, dirty, or ignored bound paths name
    # every offending path, not only the first ten.
    # 1. Committed invalid filenames under a bound directory (_bound_files).
    store_invalid = make_store(tmp_path / "invalid", clock)
    invalid_paths = ["records/bad-%02d.txt" % i for i in range(12)]
    for rel in invalid_paths:
        (store_invalid.root / rel).write_text("x\n", encoding="utf-8")
    _git(store_invalid.root, "add", "-A")
    _git(store_invalid.root, "commit", "-qm", "twelve invalid files")
    with pytest.raises(mg.MigrateError, match="not record files") as exc:
        mg.plan(store_invalid, "1.1")
    for rel in invalid_paths:
        assert rel in str(exc.value), (rel, str(exc.value))

    # 2. Untracked dirty paths under a bound directory (_require_clean).
    store_dirty = make_store(tmp_path / "dirty", clock)
    dirty_paths = ["records/dirty-%02d.md" % i for i in range(12)]
    for rel in dirty_paths:
        shutil.copyfile(EXAMPLE, store_dirty.root / rel)
    with pytest.raises(mg.MigrateError, match="last commit") as exc:
        mg.plan(store_dirty, "1.1")
    for rel in dirty_paths:
        assert rel in str(exc.value), (rel, str(exc.value))

    # 3. Ignored files under a bound directory (_head_files extra).
    store_ignored = make_store(tmp_path / "ignored", clock)
    exclude = store_ignored.root / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with open(exclude, "a", encoding="utf-8") as fh:
        fh.write("\ninbox/hidden-*.json\n")
    ignored_paths = ["inbox/hidden-%02d.json" % i for i in range(12)]
    for rel in ignored_paths:
        (store_ignored.root / rel).write_text("{}", encoding="utf-8")
    assert _git(store_ignored.root, "status", "--porcelain").strip() == ""
    with pytest.raises(mg.MigrateError, match="working tree") as exc:
        mg.plan(store_ignored, "1.1")
    for rel in ignored_paths:
        assert rel in str(exc.value), (rel, str(exc.value))


def test_forged_empty_subtrees_under_bound_directories_refuse_the_plan(tmp_path, clock, spec11):
    # Issue #37: git ls-tree -r omits tree entries, so a hand-made empty
    # subtree under a bound directory must still be caught and reported,
    # including nested ones and more than ten at once.
    store = make_store(tmp_path / "single", clock)
    _commit_empty_subtrees(store.root, "records", ["empty"])
    assert _git(store.root, "status", "--porcelain").strip() == ""
    with pytest.raises(mg.MigrateError, match="not regular files") as exc:
        mg.plan(store, "1.1")
    assert "records/empty" in str(exc.value), str(exc.value)

    store_nested = make_store(tmp_path / "nested", clock)
    _commit_empty_subtrees(store_nested.root, "inbox", ["sub/empty"])
    assert _git(store_nested.root, "status", "--porcelain").strip() == ""
    with pytest.raises(mg.MigrateError, match="not regular files") as exc:
        mg.plan(store_nested, "1.1")
    assert "inbox/sub/empty" in str(exc.value), str(exc.value)

    store_many = make_store(tmp_path / "many", clock)
    names = ["empty-%02d" % i for i in range(12)]
    _commit_empty_subtrees(store_many.root, "records", names)
    assert _git(store_many.root, "status", "--porcelain").strip() == ""
    with pytest.raises(mg.MigrateError, match="not regular files") as exc:
        mg.plan(store_many, "1.1")
    for name in names:
        assert "records/" + name in str(exc.value), (name, str(exc.value))


def test_plan_checks_config_before_bound_paths(tmp_path, clock, monkeypatch, at_terminal):
    # Issue #37: plan checks whether the config permits a write before
    # checking bound paths, so a newer-spec store or hand-edited config
    # reports that error first even when bound paths are dirty.
    _register(monkeypatch)
    store = make_store(tmp_path / "newer", clock)
    _migrate(store, "1.1")
    _only_10(monkeypatch)
    shutil.copyfile(EXAMPLE, store.root / "records" / "dirty.md")
    store = Store(store.root, clock=clock)
    with pytest.raises(StoreError) as exc:
        mg.plan(store, "1.0")
    assert "written to a newer minor version" in str(exc.value) and "1.1" in str(exc.value)

    _register(monkeypatch)
    store_edited = make_store(tmp_path / "edited", clock)
    cfg_path = store_edited.root / "config.yaml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8").replace("profile: standard", "profile: minimal"),
        encoding="utf-8",
        newline="\n",
    )
    store_edited = Store(store_edited.root, clock=clock)
    with pytest.raises(StoreError, match="does not match the last config receipt"):
        mg.plan(store_edited, "1.1")

