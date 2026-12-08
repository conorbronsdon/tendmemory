"""Stand-in for uvx and pipx in the launcher tests.

It records which runner was called and the exact argument list, copies stdin
to stdout byte for byte, writes a fixed line to stderr, and exits with the
code in FAKE_EXIT. With FAKE_WAIT set, it prints "ready" and waits for a
signal, recording the signal it got before dying from it.
"""

import json
import os
import signal
import sys
import time


def name():
    explicit = os.environ.get("FAKE_NAME")
    if explicit:
        return explicit
    return os.path.splitext(os.path.basename(sys.argv[0]))[0]


def record(extra):
    entry = {
        "name": name(),
        "where": os.environ.get("FAKE_WHERE") or os.path.abspath(sys.argv[0]),
        "argv": sys.argv[1:],
    }
    entry.update(extra)
    with open(os.environ["FAKE_RECORD"], "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def on_signal(signum, _frame):
    record({"signal": signal.Signals(signum).name})
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def main():
    if os.environ.get("FAKE_WAIT"):
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(sig, on_signal)
        sys.stdout.write("ready\n")
        sys.stdout.flush()
        for _ in range(600):
            time.sleep(0.1)
        record({"signal": None})
        return 99

    data = sys.stdin.buffer.read()
    record({"stdin_len": len(data)})
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    sys.stderr.write("fake-runner-stderr\n")
    sys.stderr.flush()
    return int(os.environ.get("FAKE_EXIT", "0"))


if __name__ == "__main__":
    sys.exit(main())
