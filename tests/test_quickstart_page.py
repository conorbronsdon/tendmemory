"""The quickstart page shows real answers: run its commands and compare."""
import html
import os
import re
import subprocess
from pathlib import Path

import pytest

from test_ci_module import bash, tendmem_on_path

PAGE = Path(__file__).resolve().parents[1] / "site" / "pages" / "quickstart.html"


def blocks(kind):
    text = PAGE.read_text(encoding="utf-8")
    return {name: html.unescape(code)
            for name, code in re.findall(r'<code data-%s="([a-z]+)">(.*?)</code>' % kind, text, re.S)}


def test_quickstart_shows_what_the_commands_answer(tmp_path):
    if bash() is None:
        pytest.skip("no bash on this machine")
    run, shown = blocks("run"), blocks("output")
    assert list(run) == ["store", "save", "change"] and list(shown) == ["save", "change"]
    for name, script in run.items():
        proc = subprocess.run([bash(), "-e", "-c", script], cwd=str(tmp_path), env=tendmem_on_path(os.environ),
                              capture_output=True, text=True, encoding="utf-8", timeout=600)
        assert proc.returncode == 0, proc.stderr
        for line in shown.get(name, "").splitlines():
            assert line in proc.stdout.splitlines()
    assert "Build with make." not in proc.stdout
