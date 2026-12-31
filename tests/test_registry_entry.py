"""server.json, the MCP registry entry, matches the package it points at."""
import json
import re
from pathlib import Path

from tendmemory import __version__
from tendmemory.cli import build_parser

REPO = Path(__file__).resolve().parents[1]
ENTRY = json.loads((REPO / "server.json").read_text(encoding="utf-8"))


def test_versions_match_the_package():
    package, = ENTRY["packages"]
    assert (ENTRY["version"], package["version"]) == (__version__, __version__)


def test_the_package_page_carries_the_ownership_line():
    page = (REPO / "PYPI.md").read_text(encoding="utf-8")
    assert re.findall(r"^<!-- mcp-name: (\S+) -->$", page, re.M) == [ENTRY["name"]]


def test_the_package_name_is_a_command():
    # A client runs `uvx IDENTIFIER ARGS`, which needs a script of that name.
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    scripts = text.split("[project.scripts]", 1)[1].split("\n[", 1)[0]
    package, = ENTRY["packages"]
    assert '%s = "tendmemory.cli:main"' % package["identifier"] in scripts.splitlines()


def test_the_listed_arguments_start_the_server():
    argv = []
    package, = ENTRY["packages"]
    for arg in package["packageArguments"]:
        argv += [arg["name"], "/a/store"] if arg["type"] == "named" else [arg["value"]]
    args = build_parser().parse_args(argv)
    assert (args.store, args.cmd) == ("/a/store", "mcp")
