"""`tendmem init --demo` (DESIGN section 10; ROADMAP stage 1 and 0.1 done
means): a scratch store built from the vendor-approval eval fixture, run end
to end here so it cannot drift."""
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tendmemory import demo as dm
from tendmemory import person
from tendmemory.recordfile import split_record_file

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / dm.FIXTURE_DIR


def at(iso):
    moment = datetime.fromisoformat(iso).replace(tzinfo=timezone.utc)
    return lambda: moment


def test_packaged_demo_data_is_the_fixture_byte_for_byte():
    """The package ships copies, since the wheel holds no eval/; they must
    not drift from the fixture."""
    shipped = sorted(p.relative_to(dm.DATA).as_posix() for p in dm.DATA.rglob("*") if p.is_file())
    assert shipped == sorted(dm.FILES)
    for packaged, fixture in dm.FILES.items():
        a = (dm.DATA / packaged).read_bytes().replace(b"\r\n", b"\n")
        b = (FIXTURE / fixture).read_bytes().replace(b"\r\n", b"\n")
        assert a == b, packaged


def _stored(store, rid):
    path = store.root / "records" / (rid + ".md")
    return split_record_file(path.read_text(encoding="utf-8"))[0]


def test_records_are_the_fixture_captures(tmp_path):
    demo = dm.build(tmp_path / "d")
    pairs = [(demo.store, rid, "records/%s.md" % rid) for rid in dm.VALUE_IDS]
    pairs.append((demo.pointer_store, dm.POINTER_ID, "pointer/%s.md" % dm.POINTER_ID))
    for store, rid, rel in pairs:
        fixture, _ = split_record_file(dm.data_text(rel))
        got = _stored(store, rid)
        assert " ".join(got["claim"].split()) == " ".join(fixture["claim"].split())
        for key in ("subject", "mode", "type", "stance", "invalidated_if", "entities", "pointer"):
            assert got.get(key) == fixture.get(key), (rid, key)
        assert got["scope"] == fixture["scope"]
        assert [(s["ref"], s.get("select"), s.get("quote")) for s in got["sources"]] == \
            [(s["ref"], s.get("select"), s.get("quote")) for s in fixture["sources"]]
        assert [s.get("sha256") for s in got["sources"]] == [s.get("sha256") for s in fixture["sources"]]
        assert bool((got.get("retrieval") or {}).get("hot")) == fixture["retrieval"]["hot"]
        # No person has approved or attested anything: the kernel stamped the class.
        assert got["authority"] == "agent_report" and "confirmation" not in got


def test_walkthrough_shows_hot_set_pointer_and_source_change(tmp_path):
    demo, results, text = dm.run(tmp_path / "d")
    assert "corvane-approval-pending" in results["hot"] and "agent_report" in results["hot"]
    assert "nimbrel-approval-approved" not in results["hot"]
    assert "| verified" in results["value_before"] and "source changed" not in results["value_before"]
    assert "Pending" in results["pointer_before"]
    assert "source changed" in results["value_after"]
    assert "Check the current source" in results["value_after"]
    assert "source changed" in results["fresh_after"]
    assert "pending" not in results["fresh_after"].lower()
    assert "Approved" in results["pointer_after"] and "Pending" not in results["pointer_after"]
    for line in dm.person_steps(demo):
        assert line in text
    # The printed command uses CLAIM, set the same way in either kind of shell.
    printed = text.index('--statement "')
    assert 0 < text.index("CLAIM='your wording'") < printed and 0 < text.index("$CLAIM = 'your wording'") < printed


def test_the_source_repository_gets_no_templates_or_hooks(tmp_path):
    """The demo's src repository is isolated like a store: an empty
    template (no hooks or other template files copied) and a hooks path
    where no hook can exist."""
    demo = dm.build(tmp_path / "d")
    git_dir = demo.src / ".git"
    assert not (git_dir / "hooks").exists() and not (git_dir / "description").exists()
    hooks_path = subprocess.run(["git", "-C", str(demo.src), "config", "--local", "core.hooksPath"],
                                capture_output=True, text=True).stdout.strip()
    assert hooks_path == str(git_dir / "HEAD" / "no-hooks")


def test_demo_runs_after_the_fixture_dates(tmp_path):
    """The fixture's own review dates pass in January 2027; the demo captures
    with today's dates, so it keeps working."""
    demo, results, _ = dm.run(tmp_path / "d", clock=at("2027-06-01T12:00:00"))
    assert "corvane-approval-pending" in results["hot"]
    assert "source changed" in results["value_after"]
    assert "Check the current source" in results["value_after"]
    assert "source changed" in results["fresh_after"]
    assert "pending" not in results["fresh_after"].lower()


def test_demo_refuses_a_directory_with_content(tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(dm.StoreError):
        dm.build(tmp_path / "d")
    assert (tmp_path / "d" / "keep.txt").read_text(encoding="utf-8") == "x"


@pytest.fixture
def person_at_terminal(monkeypatch):
    phrase = {"value": None}
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: phrase["value"])
    return phrase


def test_a_person_raises_the_demo_to_the_fixture_classes(tmp_path, person_at_terminal):
    """Stage 2: the person steps the demo prints, run through the public
    verbs, give each record the class the fixture carries."""
    demo = dm.build(tmp_path / "d")
    for store, ids in ((demo.store, dm.VALUE_IDS), (demo.pointer_store, (dm.POINTER_ID,))):
        req = store.registry_approve()["request_id"]
        person_at_terminal["value"] = req
        store.config_confirm(req, confirm_as_person=True)
        for rid in ids:
            person_at_terminal["value"] = rid
            store.attest(rid, confirm_as_person=True)
            fixture, _ = split_record_file(dm.data_text(
                ("records/%s.md" if store is demo.store else "pointer/%s.md") % rid))
            got = store.get(rid)
            assert got.authority == fixture["authority"], (rid, got.authority, got.reasons)


def test_the_demo_has_no_route_around_the_person_check():
    text = (Path(dm.__file__)).read_text(encoding="utf-8")
    for name in ("attest(", "config_confirm", "_attest_pinned", "_approve_registry_pinned",
                 "restore", "accept_hand_edit", "confirm_as_person=True"):
        assert name not in text, name


def test_cli_init_demo_end_to_end(tmp_path):
    """The command a new user runs, in a fresh process."""
    env = dict(os.environ)
    for k in ("TENDMEM_STORE", "TENDMEM_CAPTURE", "TENDMEM_SESSION"):
        env.pop(k, None)
    target = tmp_path / "My demo"
    proc = subprocess.run([sys.executable, "-m", "tendmemory.cli", "init", "--demo", str(target)],
                          capture_output=True, text=True, encoding="utf-8", env=env)
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "source changed" in out and "Approved" in out and "corvane-approval-pending" in out
    assert (target / "store" / "config.yaml").is_file()
    assert (target / "pointer-store" / "config.yaml").is_file()
    assert "corvane-approval-pending | agent_report | never verified |" in out
    assert "tendmem attest corvane-approval-pending" not in out
    assert "tendmem attest corvane-approval-status-pointer" in out
    assert out.count("From the store directory at ") == 2
    assert "tendmem --store " not in out
    hot = subprocess.run([sys.executable, "-m", "tendmemory.cli", "--store", str(target / "store"),
                          "recall", "--hot"], capture_output=True, text=True, encoding="utf-8", env=env)
    assert hot.returncode == 0, hot.stderr
    assert "corvane-approval-pending | agent_report | never verified |" in hot.stdout
    assert hot.stdout == (target / "store" / ".derived" / "INDEX.md").read_text(encoding="utf-8")
    lint = subprocess.run([sys.executable, "-m", "tendmemory.cli", "--store", str(target / "store"), "lint"],
                          capture_output=True, text=True, encoding="utf-8", env=env)
    assert lint.returncode == 0, lint.stdout + lint.stderr
    doctor = subprocess.run([sys.executable, "-m", "tendmemory.cli", "--store", str(target / "store"), "doctor"],
                            capture_output=True, text=True, encoding="utf-8", env=env)
    assert doctor.returncode == 0, doctor.stdout + doctor.stderr


def test_short_demo_never_uses_the_callers_store(standard, monkeypatch):
    from conftest import basic_input, git

    saved = standard.capture(basic_input(claim="Unrelated sample text."))
    before = saved.path.read_bytes(), git(standard.root, "rev-parse", "HEAD")
    monkeypatch.setenv("TENDMEM_STORE", str(standard.root))
    result = subprocess.run([sys.executable, "-m", "tendmemory.demo"],
                            capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert result.returncode == 0, result.stderr
    assert before == (saved.path.read_bytes(), git(standard.root, "rev-parse", "HEAD"))
    assert "Unrelated sample text" not in result.stdout and str(standard.root) not in result.stdout
    assert "pending approval" in result.stdout and "source changed" in result.stdout
    assert "Status: Approved" in result.stdout and "untrusted source data" in result.stdout
    assert "No message was sent" in result.stdout


def test_cli_init_demo_refuses_other_init_flags(tmp_path, capsys):
    from tendmemory.cli import main

    assert main(["init", "--demo", str(tmp_path / "d"), "--profile", "minimal"]) == 1
    assert "--demo" in capsys.readouterr().err
