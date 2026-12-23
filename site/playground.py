"""Print what the real CLI answers in each state of the home page playground.

The playground in landing.html shows these frames as text; nothing runs in the
visitor's browser. tests/test_playground.py compares the page with this output,
so a change to the CLI's wording fails until the page is updated.
"""
from __future__ import annotations

import contextlib
import io
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROW = "| Corvane Hosting |"
ASKS = {
    "recall": ("store", ["recall", "corvane"]),
    "fresh": ("store", ["recall", "--fresh", "corvane"]),
    "pointer": ("pointer-store", ["recall", "corvane", "--resolve"]),
}


def command(ask: str) -> str:
    store, args = ASKS[ask]
    return " ".join(["tendmem --store", store, *args])


def edits(pending: str) -> dict[str, str]:
    """The register in each state. `pending` is the text both stores saved from."""
    lines = pending.splitlines(keepends=True)
    row = next(i for i, line in enumerate(lines) if line.startswith(ROW))
    other = next(i for i, line in enumerate(lines) if line.startswith("| Quoddy"))
    approved = lines[row].replace("Pending", "Approved").replace("2026-10-05", "2026-11-18")
    assert approved != lines[row] and "Declined" in lines[other]
    return {
        "same": pending,
        "approved": "".join([*lines[:row], approved, *lines[row + 1:]]),
        "other": "".join([*lines[:other], lines[other].replace("Declined", "Approved"), *lines[other + 1:]]),
        "removed": "".join([*lines[:row], *lines[row + 1:]]),
    }


def steady(text: str) -> str:
    """Drop what differs between two runs: the date and time of the check."""
    text = re.sub(r"((?:read|tried) )\d{4}-[0-9TZ:-]+", r"\1just now", text)
    text = re.sub(r" \| last check [a-z ]+ \d{4}-\d\d-\d\d", "", text)
    return text.strip()


def frames() -> dict[str, str]:
    from tendmemory import cli

    def run(args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(args)
        if code:
            raise RuntimeError("tendmem %s exited %s: %s" % (" ".join(args), code, out.getvalue()))
        return out.getvalue()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        demo = Path(tmp) / "demo"
        run(["init", "--demo", str(demo)])
        source = demo / "src"
        register = source / "ops" / "approvals.md"
        pending = subprocess.run(
            ["git", "-C", str(source), "show", "HEAD~1:ops/approvals.md"],
            check=True, capture_output=True).stdout.decode("utf-8").replace("\r\n", "\n")
        # The demo has already flagged the approval for review. The playground
        # starts before that, so drop the demo's proposal, not the CLI's words.
        for run_dir in (demo / "store" / "proposals").glob("*-rot-*"):
            shutil.rmtree(run_dir)
        found = {}
        for state, text in edits(pending).items():
            register.write_bytes(text.encode("utf-8"))
            for ask, (store, args) in ASKS.items():
                found[f"{state}-{ask}"] = steady(run(["--store", str(demo / store), *args]))
        return found


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for name, text in frames().items():
        print(f"=== {name}\n{text}\n")
