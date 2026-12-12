"""The command directory is presentation only. The parser still owns usage and dispatch."""
import argparse
import re
from pathlib import Path

import pytest

from tendmemory import cli


@pytest.mark.parametrize("columns", [36, 55, 56, 80, 120])
def test_grouped_help_lists_every_command_once(columns, monkeypatch):
    monkeypatch.setenv("COLUMNS", str(columns))
    monkeypatch.setenv("NO_COLOR", "1")
    registered = []
    original = argparse.ArgumentParser.add_subparsers

    def track(parser, **kwargs):
        commands = original(parser, **kwargs)
        if commands.dest == "cmd":
            registered.append(commands)
        return commands

    monkeypatch.setattr(argparse.ArgumentParser, "add_subparsers", track)
    parser = cli.build_parser()
    help_text = parser.format_help()
    assert help_text == parser.format_help()
    assert help_text.startswith(parser.format_usage().rstrip())
    assert max(map(len, help_text.splitlines())) <= columns
    for example in ("tendmem ui --demo", "tendmem --store PATH status", "tendmem COMMAND --help"):
        assert example in help_text.split("Get started:")[0]
    for option in ("--store STORE", "--runtime RUNTIME", "--version", "-h, --help"):
        assert option in help_text
    assert "Other commands" not in help_text
    assert "Get started:\n    init" in help_text
    assert "Add memories:\n    capture" in help_text
    assert "Find and inspect:\n    recall" in help_text
    names = re.findall(r"^    ([a-z][a-z-]*)\b", help_text, re.MULTILINE)
    commands, = registered
    assert sorted(names) == sorted(commands.choices)


@pytest.mark.parametrize("args,option", [
    (["ui"], "--demo"),
    (["recall"], "--read-budget"),
    (["ci", "report"], "--with-text"),
    (["inbox", "apply"], "--confirm-as-person"),
])
def test_subcommand_help_stays_local(args, option, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([*args, "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "tendmem " + " ".join(args) in out
    assert option in out and "Get started:" not in out


def test_global_flags_dispatch_and_errors(capsys):
    parser = cli.build_parser()
    args = parser.parse_args(["--store", "example", "--runtime", "cli", "recall", "build"])
    assert (args.store, args.runtime, args.func, args.query) == ("example", "cli", cli.cmd_recall, ["build"])
    with pytest.raises(SystemExit) as exc:
        parser.parse_args([])
    assert exc.value.code == 2
    assert "COMMAND" in capsys.readouterr().err


def test_command_guide_lists_each_public_command_once(monkeypatch):
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("NO_COLOR", "1")
    guide = Path(__file__).resolve().parents[1] / "docs" / "COMMANDS.md"
    documented = re.findall(r"^\| `([^`]+)` \|", guide.read_text(encoding="utf-8"), re.MULTILINE)
    public = re.findall(r"^    ([a-z][a-z-]*)\b", cli.build_parser().format_help(), re.MULTILINE)
    assert sorted(documented) == sorted(public)
