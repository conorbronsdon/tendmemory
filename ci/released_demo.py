"""Run the published package's browser demo the way the README says to.

    python ci/released_demo.py

Runs `uvx tendmemory ui --demo`, opens the address it prints, reads the page
and the memories behind it, then stops it. Needs uv and a network."""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

# --isolated: a copy installed earlier with `uv tool install` is not used instead.
COMMAND = ["--isolated", "tendmemory", "ui", "--demo"]
WAIT = 300   # seconds, for a first download on a slow runner


def address(lines, wait=WAIT):
    """The URL the demo prints. None in the queue means its output ended."""
    end = time.monotonic() + wait
    while True:
        try:
            text = lines.get(timeout=max(0, end - time.monotonic()))
        except queue.Empty:
            raise SystemExit("the demo printed no address in %d seconds" % wait) from None
        if text is None:
            raise SystemExit("the demo stopped before it printed an address")
        print(text, end="", flush=True)
        found = re.search(r"Read-only explorer at (http://127\.0\.0\.1:\d+/)", text)
        if found:
            return found.group(1)


def check(base):
    """How many memories the page has to show."""
    with urllib.request.urlopen(base, timeout=30) as page:
        if b"app.js" not in page.read():
            raise SystemExit("the page is not the explorer")
    # The header the page itself sends, without which the server refuses.
    request = urllib.request.Request(base + "api/snapshot", headers={"X-Tendmem": "1"})
    with urllib.request.urlopen(request, timeout=60) as reply:
        shown = len(json.load(reply)["records"])
    if not shown:
        raise SystemExit("the demo has no memories")
    return shown


def stop(process):
    """Stop uvx and the demo it started. Only this process's own children."""
    if process.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
        else:
            os.killpg(process.pid, signal.SIGINT)
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()


def main() -> int:
    uvx = shutil.which("uvx")
    if uvx is None:
        raise SystemExit("install uv first")
    # Away from the checkout, so nothing here can stand in for the package.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as away:
        version = subprocess.run([uvx, "--isolated", "tendmemory", "--version"], cwd=away, capture_output=True, text=True,
                                 timeout=WAIT)
        if version.returncode:
            raise SystemExit("uvx tendmemory --version failed:\n" + version.stderr)
        print(version.stdout.strip(), flush=True)
        process = subprocess.Popen([uvx, *COMMAND], cwd=away, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, encoding="utf-8", errors="replace", start_new_session=os.name != "nt")
        lines = queue.Queue()

        def read():
            for text in process.stdout:
                lines.put(text)
            lines.put(None)

        threading.Thread(target=read, daemon=True).start()
        try:
            print("The demo runs and shows %d memories." % check(address(lines)))
        finally:
            stop(process)
    return 0


if __name__ == "__main__":
    sys.exit(main())
