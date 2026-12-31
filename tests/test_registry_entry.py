"""server.json, the MCP registry entry, matches the package it points at."""
import json
import os
import re
import shutil
import subprocess
import sysconfig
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
    # As a client would: the installed command, listed arguments and variables, over stdio.
    package, = ENTRY["packages"]
    command = shutil.which(package["identifier"], path=sysconfig.get_path("scripts"))
    assert command, "install the package first: pip install -e .[test]"
    argv = [command]
    for arg in package["packageArguments"]:
        argv += [arg["name"], str(standard.root)] if arg["type"] == "named" else [arg["value"]]
    env = {**os.environ, **{v["name"]: v["default"] for v in package["environmentVariables"]}}
    proc = subprocess.run(argv, env=env,
                          input=wire(INIT, READY, request("tools/list")),
                          capture_output=True, check=True, timeout=60)
    started, listed = map(json.loads, proc.stdout.splitlines())
    assert (started["id"], started["result"]["protocolVersion"]) == (INIT["id"], INIT["params"]["protocolVersion"])
    assert started["result"]["serverInfo"] == {"name": "tendmemory", "version": __version__}
    assert [tool["name"] for tool in listed["result"]["tools"]] == ["recall", "get", "why", "history"]
