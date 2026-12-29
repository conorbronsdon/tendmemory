"""Check generated MCP settings without a Gateway, network or real store."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tendmemory import mcp

SCRIPT = Path(__file__).resolve().parents[1] / "adapters/openclaw/snippet.py"


def generate(tmp_path, executable, store):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--executable", executable, "--store", store],
        cwd=tmp_path, check=False, capture_output=True, text=True, timeout=15,
    )


@pytest.mark.parametrize("executable,store", [
    (r"C:\Program Files\bin\tendmem.exe", r"D:\Demo User\store"),
    ("/opt/my tools/tendmem", "/mnt/c/Demo User/store"),
    ("/usr/bin/tendmem", "/home/用户/notes"),
])
def test_snippet_keeps_arguments_separate(tmp_path, executable, store):
    result = generate(tmp_path, executable, store)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"mcp": {"servers": {"tendmemory": {
        "command": executable,
        "args": ["--store", store, "mcp"],
        "env": {"TENDMEM_REMOTE_OFFLINE": "1"},
        "toolFilter": {"include": ["recall", "get", "why", "history"]},
    }}}}
    for name in ("recall", "get", "why", "history"):
        assert mcp.TOOLS[name]["annotations"]["readOnlyHint"] is True
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("executable,store", [
    ("tendmem", "/store"),
    ("/opt/tendmem", "~/store"),
    ("C:tendmem.exe", r"C:\store"),
    (r"C:\bin\tendmem.exe", "/mnt/d/store"),
    ("/bin/tendmem", "/bad\npath"),
    ("/bin/tendmem", "/store/../other"),
    ("/bin/tendmem", "/store/${NAME}"),
    (r"\\server\share\tendmem.exe", r"C:\store"),
    (r"\/server\share\tendmem.exe", r"C:\store"),
    (r"C:\bin\tendmem.exe", r"\/server\share\store"),
    (r"/\server\share\tendmem.exe", r"/\server\share\store"),
    (r"C:\bin\.", r"C:\store"),
    ("/opt/bin/.", "/store"),
    (r"C:\bin\tendmem.cmd", r"C:\store"),
    ("/bin/", "/store"),
])
def test_invalid_arguments_emit_no_config(tmp_path, executable, store):
    result = generate(tmp_path, executable, store)
    assert result.returncode == 2
    assert not result.stdout
    assert "error:" in result.stderr
