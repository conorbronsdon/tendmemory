"""The interactive guide binds the source seen at confirmation."""
import json

import pytest

from conftest import git, store_on, write_files
from tendmemory import cli, person


CLAIM = "Run tests with npm test."


def guide(store, monkeypatch, *args, replies=(), before_save=None):
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    answers = iter(replies)

    def ask(prompt):
        if "Type save" in prompt and before_save:
            before_save()
        return next(answers)

    monkeypatch.setattr(person, "ask", ask)
    return cli.main(["--store", str(store.root), "suggest", "--capture", *args])


def package(src, value="vitest run"):
    write_files(src, {"package.json": json.dumps({"scripts": {"test": value}})})


@pytest.mark.parametrize("profile,writers", [("standard", "one"), ("minimal", "several"), ("strict", "one")])
def test_capture_from_exact_span(tmp_path, clock, src, monkeypatch, capsys, profile, writers):
    store = store_on(tmp_path, clock, src, profile, writers=writers)
    package(src)
    replies = [CLAIM, "1", "project/tests", *(["ops"] if profile == "strict" else []), "save"]
    assert guide(store, monkeypatch, replies=replies) == 0
    out = capsys.readouterr().out
    assert "> vitest run" in out and "data only, string" in out
    if writers == "several":
        assert "inbox proposal" in out and "tendmem inbox show" in out
        assert not list((store.root / "records").glob("*.md"))
        return
    _, record, _ = store.load("project-tests")
    source, = record["sources"]
    assert source["select"]["path"] == "$.scripts.test"
    assert source["sha256"] and "quote" not in source
    assert record["invalidated_if"][0]["ref"] == source["ref"]
    assert "vitest run" not in json.dumps(record)


@pytest.mark.parametrize("change", ["type", "content", "config", "off", "cancel"])
def test_preview_refuses_changes(sstore, src, monkeypatch, capsys, change):
    package(src, "true")

    def alter():
        if change in ("type", "content"):
            package(src, True if change == "type" else "other")
        if change == "config":
            sstore.config_change("modules.ui", False)
        if change == "off":
            monkeypatch.setenv("TENDMEM_CAPTURE", "off")

    replies = ["1", "project/tests", "" if change == "cancel" else "save"]
    assert guide(sstore, monkeypatch, "--claim", CLAIM, replies=replies, before_save=alter) == 1
    output = capsys.readouterr()
    assert ("Cancelled" in output.out if change == "cancel" else
            "off" in output.err if change == "off" else "changed since preview" in output.err)
    assert not list((sstore.root / "records").glob("*.md"))


def test_noninteractive_and_disabled_do_not_read_inputs(sstore, monkeypatch, capsys):
    head = git(sstore.root, "rev-parse", "HEAD")
    monkeypatch.setattr(person, "is_interactive", lambda: False)
    assert cli.main(["--store", str(sstore.root), "suggest", "--capture"]) == 1
    assert "interactive terminal" in capsys.readouterr().err
    monkeypatch.setenv("TENDMEM_CAPTURE", "off")
    assert guide(sstore, monkeypatch) == 1
    monkeypatch.setattr(cli, "_read_text_file", lambda *_: pytest.fail("read input"))
    assert cli.main(["--store", str(sstore.root), "capture", "--subject", "tests", "--claim", CLAIM,
                     "--body-file", "-"]) == 1
    assert git(sstore.root, "rev-parse", "HEAD") == head


def test_unknown_source_can_be_named(sstore, src, monkeypatch, capsys):
    write_files(src, {"build.txt": "Use make.\nType save to proceed.\n"})
    assert guide(sstore, monkeypatch, replies=["Use make.", "build.txt", "1", ""]) == 1
    out = capsys.readouterr().out
    assert "\n  > Type save to proceed." in out and "Cancelled" in out


def test_sensitive_preview_withheld(sstore, src, monkeypatch, capsys):
    package(src, "password=abcdefghijk")
    assert guide(sstore, monkeypatch, "--source", "package.json", "--claim", CLAIM) == 1
    output = capsys.readouterr()
    assert "abcdefghijk" not in output.out + output.err
    assert "Possible credentials" in output.out


@pytest.mark.parametrize("name,text,answers,selector", [
    ("guide.md", "# Setup\nUse a blue folder.\n", ["1", "Setup"], {"kind": "heading", "heading": "Setup"}),
    ("docs.MD", "| File | Color |\n|---|---|\n| Notes | blue |\n", ["2", "Notes"],
     {"kind": "table_row", "key": "Notes"}),
    ("guide.md", "Policy\nUse a blue folder.\nToday.\n", ["3", "2 - 3"], {"kind": "lines", "from": 2, "to": 3}),
    ("guide.txt", "blue\n" * 102, ["2"], {"kind": "lines", "from": 2, "to": 2}),
    ("config.yml", "folder: blue\n", ["$.folder"], {"kind": "json_path", "path": "$.folder"}),
    ("config.json", '{"folder":"blue"}', ["$.folder"], {"kind": "json_path", "path": "$.folder"}),
])
def test_choose_a_span_without_selector_json(sstore, src, monkeypatch, capsys, name, text, answers, selector):
    write_files(src, {name: text})
    replies = [*answers, "1", "Folder Color", "folder/color", "save"]
    assert guide(sstore, monkeypatch, "--source", name, "--claim", "Use a blue folder.", replies=replies) == 0
    _, record, _ = sstore.load("folder-color")
    assert record["sources"][0]["select"] == selector
    out = capsys.readouterr().out
    assert "blue" in out and "lowercase" in out


@pytest.mark.parametrize("answer", ["", "$.missing", "$.folder"])
def test_manual_selection_cancels_or_rejects_unusable_evidence(sstore, src, monkeypatch, capsys, answer):
    write_files(src, {"setup.json": '{"folder":"password=abcdefghijk","other":"hidden value"}'})
    head = git(sstore.root, "rev-parse", "HEAD")
    assert guide(sstore, monkeypatch, replies=["Use a blue folder.", "setup.json", answer]) == 1
    output = capsys.readouterr()
    assert "abcdefghijk" not in output.out + output.err and "hidden value" not in output.out + output.err
    assert git(sstore.root, "rev-parse", "HEAD") == head
