"""The 1.0 checklist checks evidence structure, never supplies actual reports."""
import hashlib
import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("release", Path(__file__).parents[1] / "ci" / "release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)

REV = "b" * 40
TODAY = date(2024, 3, 1)


def inspect(packet, root):
    return release.check(packet, root, REV, TODAY)


@pytest.fixture
def packet(tmp_path):
    report = tmp_path / "summary.txt"
    report.write_bytes(b"fixture only")
    ref = {"file": report.name, "sha256": hashlib.sha256(report.read_bytes()).hexdigest()}
    result = release.template(REV)
    result["gates"] = dict.fromkeys(release.GATE_IDS, ref)
    result["participants"] = [
        {"alias": f"member-{n}", "outside": True, "backend": "file" if n else "db-backend",
         "start": "2024-02-02", "through": TODAY.isoformat(), "report": ref,
         "issues": [{"breaking": False, "triage": ref}]}
        for n in range(5)
    ]
    return result


def test_template_and_status_have_no_claims(monkeypatch, capsys):
    monkeypatch.setattr(release.subprocess, "check_output", lambda *a, **k: REV)
    assert release.main(["--template"]) == 0
    template = json.loads(capsys.readouterr().out)
    assert template == release.template(REV)
    assert not template["participants"] and not any(template["gates"].values())
    assert release.main(["--json"]) == 1
    status = json.loads(capsys.readouterr().out)
    assert not status["packet_complete"]
    assert set(status["missing_or_invalid_reports"]) == set(template["gates"])
    assert status["qualifying_participants"] == 0


def test_elapsed_days_including_leap_day(packet, tmp_path):
    assert inspect(packet, tmp_path)["packet_complete"]
    packet["participants"][0]["start"] = "2024-02-03"
    result = inspect(packet, tmp_path)
    assert not result["packet_complete"]
    assert result["qualifying_participants"] == 4 and result["qualifying_db_participants"] == 0


@pytest.mark.parametrize("update", [
    {"outside": False}, {"outside": 1}, {"alias": "member-1"}, {"alias": "Member-1"},
    {"backend": "file"}, {"backend": "unknown"}, {"start": "2024-02-30"},
    {"start": "20240201"}, {"through": "2024-03-02"}, {"through": "2024-01-02"},
    {"issues": None}, {"report": {}}, {"issues": [{"breaking": 0}]},
])
def test_invalid_participant_or_missing_database_blocks(packet, tmp_path, update):
    packet["participants"][0].update(update)
    result = inspect(packet, tmp_path)
    assert result["blockers"] and not result["packet_complete"]
    assert "member-" not in json.dumps(result)


def test_breaking_change_requires_change_and_migration_even_for_new_participant(packet, tmp_path):
    member = dict(packet["participants"][0], start=TODAY.isoformat(), alias="late")
    packet["participants"].append(member)
    member["issues"] = [{"breaking": True}]
    result = inspect(packet, tmp_path)
    assert result["qualifying_participants"] == 5
    assert len(result["blockers"]) == 3
    member["issues"][0].update(triage=member["report"], change=member["report"])
    assert "migration" in inspect(packet, tmp_path)["blockers"][0]
    member["issues"][0]["migration"] = member["report"]
    assert inspect(packet, tmp_path)["packet_complete"]


def test_candidate_and_all_gates_required(packet, tmp_path):
    packet["revision"] = "a" * 40
    del packet["gates"]["0.1/private-shadow"]
    packet["gates"]["0.4/scale"] = True
    result = inspect(packet, tmp_path)
    assert "revision" in result["blockers"][0]
    assert result["missing_or_invalid_reports"] == ["0.1/private-shadow", "0.4/scale"]
    (tmp_path / "summary.txt").write_bytes(b"other content")
    assert inspect(packet, tmp_path)["reports_checked"] == 0


@pytest.mark.parametrize("name", ["../summary.txt", "/tmp/report", "sub\\file", "report.txt", ".", ""])
def test_reject_unavailable_or_unsafe_reference(tmp_path, name):
    assert not release.checked_report({"file": name, "sha256": "a" * 64}, tmp_path)


def test_invalid_packet_is_not_echoed(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(release.subprocess, "check_output", lambda *a, **k: REV)
    path = tmp_path / "private.json"
    path.write_text('{"internal":"redacted","internal":1}', encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        release.main([str(path)])
    assert exc.value.code == 2
    assert "internal" not in capsys.readouterr().err


def test_cli_packet_paths_relative_to_packet(tmp_path, capsys, monkeypatch, packet):
    monkeypatch.setattr(release.subprocess, "check_output", lambda *a, **k: REV)
    path = tmp_path / "private.json"
    path.write_text(json.dumps(packet), encoding="utf-8")
    assert release.main([str(path)]) == 0
    report = capsys.readouterr().out
    assert "Review the evidence" in report and "member-" not in report
