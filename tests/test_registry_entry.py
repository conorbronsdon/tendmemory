"""server.json, the MCP registry entry, matches the package it points at."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from tendmemory import __version__

from test_mcp import INIT, READY, request, wire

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


def test_the_listed_arguments_start_the_server(standard):
    # As a client would: the listed arguments and variables, over stdio.
    package, = ENTRY["packages"]
    argv = []
    for arg in package["packageArguments"]:
        argv += [arg["name"], str(standard.root)] if arg["type"] == "named" else [arg["value"]]
    env = {**os.environ, **{v["name"]: v["default"] for v in package["environmentVariables"]}}
    proc = subprocess.run([sys.executable, "-m", "tendmemory.cli", *argv], env=env,
                          input=wire(INIT, READY, request("tools/list")),
                          capture_output=True, check=True, timeout=60)
    started, listed = [json.loads(row)["result"] for row in proc.stdout.splitlines()]
    assert started["serverInfo"] == {"name": "tendmemory", "version": __version__}
    assert [tool["name"] for tool in listed["tools"]] == ["recall", "get", "why", "history"]
