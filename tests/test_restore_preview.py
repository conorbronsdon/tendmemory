"""A dry run must use the ordinary restore checks without publishing anything."""
import json

import pytest

from conftest import basic_input, selected_input
from test_export_restore import person_at_terminal, project_store, snapshot  # noqa: F401
from tendmemory import cli, person, reader, restore, sdk


def test_round_trip_without_source_reads(sstore, tmp_path, monkeypatch, capsys):
    rid = sstore.capture(selected_input()).id
    bundle = tmp_path / "copy.json"
    raw = sstore.export(bundle)
    dest = project_store(tmp_path / "destination")
    before = snapshot(dest)
    cmd = ["--store", str(dest.root), "restore", str(bundle)]
    with monkeypatch.context() as offline:
        offline.setattr(reader.SourceRoot, "read", lambda *_: pytest.fail("preview opened live evidence"))
        offline.setattr(person, "ask", lambda *_: pytest.fail("preview asked for confirmation"))
        capsys.readouterr()
        assert cli.main(cmd + ["--preview", "--json"]) == 0
        output = capsys.readouterr().out
        assert rid not in output and "Acme" not in output and str(tmp_path) not in output
        report = json.loads(output)
        assert report == dest.preview_restore(raw) == sdk.Memory(dest.root).preview_restore(bundle)
        assert report["records"] == report["different_scope"] == 1
        assert report["evidence_checked"] == 0  # A selector alone carries no bundled quote.
        assert report["sensitive_stubs"] == report["history"] == report["held_confirmations"] == 0
        assert cli.main(cmd + ["--preview"]) == 0
        assert "--expect " + report["preview_sha256"] in capsys.readouterr().out
        assert snapshot(dest) == before
    assert cli.main(cmd + ["--expect", report["preview_sha256"], "--confirm-as-person"]) == 0
    assert dest.load(rid)[1]["scope"] == sstore.config["scope"]
    with pytest.raises(restore.RestoreRefused, match="empty store"):
        dest.preview_restore(bundle)


@pytest.mark.parametrize("change", ["bundle", "destination", "config", "head"])
def test_binding_checked_before_prompt(sstore, tmp_path, monkeypatch, change):
    sstore.capture(basic_input())
    raw = sstore.export()
    dest = project_store(tmp_path / "destination")
    expected = dest.preview_restore(raw)["preview_sha256"]
    if change == "bundle":
        sstore.capture(basic_input(subject="project/other", claim="This is another claim."))
        raw = sstore.export()
    if change == "destination":
        dest = project_store(tmp_path / "other")
    if change == "config":
        dest.config_change("modules.ui", False)
    if change == "head":
        path = dest.root / "notes.md"
        path.write_text("Change HEAD.", encoding="utf-8")
        dest._commit([path], "New commit")
    before = snapshot(dest)
    monkeypatch.setattr(person, "ask", lambda *_: pytest.fail("changed preview asked for confirmation"))
    with pytest.raises(restore.RestoreRefused, match="changed since preview"):
        sdk.Memory(dest.root).restore(raw, expect=expected, confirm_as_person=True)
    assert snapshot(dest) == before


def test_prompt_cannot_overwrite_new_work(sstore, tmp_path, monkeypatch):
    sstore.capture(basic_input())
    dest = project_store(tmp_path / "destination")
    raw = sstore.export()
    path = dest.root / "records" / "new-work.md"

    def edit(prompt):
        path.write_text("Work in progress", encoding="utf-8")
        return "restore"

    monkeypatch.setattr(person, "ask", edit)
    with pytest.raises(restore.RestoreRefused, match="destination changed"):
        dest.restore(raw, confirm_as_person=True)
    assert path.read_text(encoding="utf-8") == "Work in progress"
    assert list(path.parent.glob("*.md")) == [path]


def test_preview_refuses_ambiguous_or_unreadable_bundles(sstore, tmp_path):
    raw = sstore.export()
    dest = project_store(tmp_path / "destination")
    before = snapshot(dest)
    for broken in (raw[:-2], b'{"format":null,' + raw[1:], b"[" * 2000 + b"]" * 2000):
        with pytest.raises(restore.RestoreRefused):
            dest.preview_restore(broken)
    assert snapshot(dest) == before


def test_preview_and_mutation_are_separate(sstore, tmp_path, monkeypatch):
    sstore.capture(basic_input())
    path = tmp_path / "export.json"
    sstore.export(path)
    dest = project_store(tmp_path / "destination")
    before = snapshot(dest)
    monkeypatch.setattr(person, "ask", lambda *_: pytest.fail("unexpected prompt"))
    cmd = ["--store", str(dest.root), "restore", str(path)]
    for args in (["--preview", "--confirm-as-person"], ["--preview", "--expect", "abc"],
                 ["--json", "--confirm-as-person"]):
        assert cli.main(cmd + args) == 1
    assert cli.main(cmd + ["--expect", dest.preview_restore(path)["preview_sha256"]]) != 0
    assert snapshot(dest) == before


def test_destination_config_disappearing_during_prompt_is_refused(sstore, tmp_path, monkeypatch):
    sstore.capture(basic_input())
    dest = project_store(tmp_path / "destination")
    raw = sstore.export()

    def move(prompt):
        (dest.root / "config.yaml").rename(dest.root / "moved.yaml")
        return "restore"

    monkeypatch.setattr(person, "ask", move)
    with pytest.raises(restore.RestoreRefused, match="confirmation"):
        dest.restore(raw, confirm_as_person=True)
    assert not list((dest.root / "records").glob("*.md"))
