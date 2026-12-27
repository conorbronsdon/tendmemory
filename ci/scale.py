"""Offline file-store CLI benchmark for the stage 8 gate. See docs/SCALE.md."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tendmemory import __version__  # noqa: E402
from tendmemory.recordfile import render_record_file, write_text_lf  # noqa: E402
from tendmemory.spans import span_digest  # noqa: E402
from tendmemory.store import CaptureInput, SourceInput, Store, StoreError, _git  # noqa: E402

WORKLOAD = "local-table-v1"
HISTORY_WORKLOAD = "local-table-history-v1"
TARGET = 10_000
ROWS = 8
OPERATIONS = ("recall", "check_since", "lint")


def service(i):
    return f"service{i:05d}"


def ref(i):
    return f"schedule-{i // ROWS:04d}.md"


def row(i):
    return f"| {service(i)} | weekly |"


def bury(store, first, texts, stamp):
    """Commit each of these records alone, except the first, which commit
    `first` holds. Then renew them all, up to ROWS at a time, each renewal
    with its receipt, as everyday writes do. The objects stay loose, as they
    are until Git next collects them."""
    out, mark = [], 0

    def commit(message, files):
        nonlocal mark
        mark += 1
        raw = message.encode()
        out.append(b"commit refs/heads/history\nmark :%d\ncommitter Scale <scale@example.invalid> %d +0000\ndata %d\n%s\n"
                   % (mark, stamp + mark, len(raw), raw))
        if mark == 1:
            out.append(b"from %s\n" % first.encode())
        for name, data in files:
            out.append(b"M 100644 inline %s\ndata %d\n%s\n" % (name.encode(), len(data), data))
        out.append(b"\n")

    renewed = []
    for name, record in texts:
        if renewed:
            text = render_record_file(record).encode()
            commit("tendmem capture: %s\n\nrecords: 1\nfile-sha256: %s\n" % (name, hashlib.sha256(text).hexdigest()),
                   [("records/%s.md" % name, text)])
        review = dict(record["review"], next_review="2999-01-01")
        renewed.append((name, render_record_file(dict(record, review=review)).encode()))
    at = datetime.fromtimestamp(stamp, timezone.utc)
    for seq, start in enumerate(range(0, len(renewed), ROWS), 2):
        batch = [("records/%s.md" % name, name, text) for name, text in renewed[start:start + ROWS]]
        receipt = {"at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "by": "kernel", "ids": [name for _, name, _ in batch],
                   "files": {path: hashlib.sha256(text).hexdigest() for path, _, text in batch},
                   "kind": "renew", "seq": seq, "tier": 0}
        commit("tendmem renew: %d records\n\nids: %s\n" % (len(batch), ", ".join(receipt["ids"])),
               [(path, text) for path, _, text in batch] +
               [("receipts/%06d-%s-renew.json" % (seq, at.strftime("%Y%m%dT%H%M%SZ")),
                 (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode())])
    subprocess.run(["git", "-C", str(store.root), "-c", "fastimport.unpackLimit=%d" % (100 * len(out)),
                    "fast-import", "--quiet"], input=b"".join(out), check=True, capture_output=True)
    _git(store.root, "reset", "-q", "--hard", "refs/heads/history")
    _git(store.root, "update-ref", "-d", "refs/heads/history")


def prepare(root, count, now, history=False):
    """Build two disposable Git repositories and change one selected row.
    history gives each record a commit of its own and a later renewal."""
    src = root / "schedule"
    src.mkdir()
    empty = root / "empty"
    empty.mkdir()
    _git(src, "init", "-q", "--template=" + str(empty))
    store, _ = Store.init(root / "store", runtime="scale", clock=lambda: now,
                          profile="standard", source_root="../schedule")
    for repo in (src, store.root):
        for key in ("maintenance.autoDetach", "gc.autoDetach", "core.autocrlf"):
            _git(repo, "config", key, "false")
    for start in range(0, count, ROWS):
        rows = [row(i) for i in range(start, min(count, start + ROWS))]
        write_text_lf(src / ref(start), "| Service | Cadence |\n|---|---|\n" + "\n".join(rows) + "\n")
    _git(src, "add", "--", ".")
    _git(src, "commit", "-qm", "Initial release schedule")
    base = _git(src, "rev-parse", "HEAD").stdout.strip()

    # Capture the first record normally. Vary only synthetic keys, quotes and
    # their digests for the rest. One bulk commit keeps setup out of O(n²)
    # ID/subject scans and avoids a command line with 10,000 paths.
    first = store.capture(CaptureInput(
        id=service(0), subject="release/" + service(0), claim=f"Release {service(0)} weekly.",
        sources=[SourceInput(ref(0), quote=row(0), select={
            "kind": "table_row", "key_column": "Service", "key": service(0)})],
        invalidated_if=[{"kind": "source_changed", "detail": "The release schedule changes."}],
    ))
    _, record, _ = store.load(first.id)
    source = record["sources"][0]
    texts = [(first.id, copy.deepcopy(record))]
    for i in range(1, count):
        name = service(i)
        record.update(id=name, subject="release/" + name, claim=f"Release {name} weekly.")
        source.update(ref=ref(i), quote=row(i), sha256=span_digest(row(i)))
        source["select"]["key"] = name
        record["invalidated_if"][0]["ref"] = ref(i)
        if history:
            texts.append((name, copy.deepcopy(record)))
        else:
            write_text_lf(store.root / "records" / (name + ".md"), render_record_file(record))
    if history:
        bury(store, _git(store.root, "rev-parse", "HEAD").stdout.strip(), texts, int(now.timestamp()))
    else:
        store._commit(["records"], "Synthetic release schedules")
    changed = src / ref(0)
    write_text_lf(changed, changed.read_text(encoding="utf-8").replace("weekly", "daily", 1))
    _git(src, "commit", "-qam", "Switch first service to daily")
    return store.root, base


def validate(name, output, count):
    """A shortcut that returns fewer records must not win on time."""
    if name == "lint":
        if "lint: 0 errors, 0 warnings" not in output.splitlines():
            raise ValueError("expected clean lint output")
        return
    report = json.loads(output)
    if name == "check_since":
        counts = {"candidates": min(count, ROWS), "affected": 1, "unreadable": 0}
        affected = [(item["id"], item["state"]) for item in report["affected"]]
        if report["counts"] != counts or affected != [(service(0), "source changed")]:
            raise ValueError("check --since did not isolate the changed row")
        return
    results = report["results"]
    if (not isinstance(results, list) or type(report["omitted"]) is not int or report["omitted"] < 0
            or len(results) < min(count, 10) or len(results) + report["omitted"] != count):
        raise ValueError("recall did not account for all matching records")
    for i, item in enumerate(results):
        state = "source changed" if i == 0 else "verified" if i < 10 else "never checked"
        if (item["id"], item["read_state"]) != (service(i), state):
            raise ValueError(f"unexpected recall result at rank {i + 1}")


def measure(root, count, samples, now, history=False):
    store, base = prepare(root, count, now, history)
    head = _git(store, "rev-parse", "HEAD").stdout
    commands = {
        "recall": ["recall", "release", "--budget", "2000", "--read-budget", "10", "--json"],
        "check_since": ["check", "--since", base, "--json"],
        "lint": ["lint"],
    }
    prefix = [sys.executable, "-m", "tendmemory.cli", "--store", str(store)]
    times = {name: [] for name in commands}
    for iteration in range(samples + 1):
        for name, args in commands.items():
            start = time.perf_counter_ns()
            run = subprocess.run(prefix + args, cwd=root, capture_output=True, text=True,
                                 encoding="utf-8", stdin=subprocess.DEVNULL, timeout=900)
            elapsed = time.perf_counter_ns() - start
            if run.returncode or run.stderr:
                raise ValueError(f"{name} failed (exit {run.returncode}): {(run.stderr or run.stdout)[-750:]}")
            validate(name, run.stdout, count)
            if iteration:
                times[name].append(elapsed / 1_000_000)
    if (_git(store, "rev-parse", "HEAD").stdout != head
            or _git(store, "status", "--porcelain", "--untracked-files=all").stdout):
        raise ValueError("read commands changed the store's commit or working tree")
    return times


def unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate budget key")
    return obj


def budgets(path, profile):
    document = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    if not isinstance(document, dict) or set(document) != {*profile, "median_ms"}:
        raise ValueError("expected workload, records, samples and median_ms")
    if any(document[k] != v or type(document[k]) is not type(v) for k, v in profile.items()):
        raise ValueError("budget must match the measured workload, record count and samples")
    limits = document["median_ms"]
    if not isinstance(limits, dict) or set(limits) != set(OPERATIONS):
        raise ValueError("median_ms must cover recall, check_since and lint")
    for value in limits.values():
        if type(value) not in (int, float) or not 0 < value <= 900_000:
            raise ValueError("each budget must be positive and within the 900-second timeout")
    return limits


def summarize(times, limits):
    medians = {key: statistics.median(values) for key, values in times.items()}
    over = [key for key in OPERATIONS if limits and medians[key] > limits[key]]
    return {
        "samples_ms": times, "median_ms": medians, "budget_ms": limits,
        "over_budget": over,
        "status": "measured" if limits is None else "failed" if over else "passed",
    }


def kernel_digest():
    # Include dirty source and separate this from the benchmark's own version.
    root = ROOT / "src" / "tendmemory"
    files = sorted([*root.rglob("*.py"), *(root / "schemas").glob("*.json")])
    manifest = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=int, default=32, help="2 to 10000, default 32")
    parser.add_argument("--samples", type=int, default=3, help="1 to 9 timed rounds after one warmup")
    parser.add_argument("--budget", type=Path, help="enforce median limits from this JSON file")
    parser.add_argument("--history", action="store_true",
                        help="commit every record on its own and renew it, as a store in daily use does")
    parser.add_argument("--gate", action="store_true", help="require a budgeted 10,000-record run")
    args = parser.parse_args()
    if not 2 <= args.records <= TARGET or not 1 <= args.samples <= 9:
        parser.error("choose 2 to 10000 records and 1 to 9 samples")
    if args.gate and (args.history or args.records != TARGET or args.samples < 3 or args.budget is None):
        parser.error("--gate requires --records 10000, at least 3 samples and --budget, without --history")
    profile = {"workload": HISTORY_WORKLOAD if args.history else WORKLOAD, "records": args.records, "samples": args.samples}
    try:
        limits = budgets(args.budget, profile) if args.budget else None
    except (ValueError, OSError, RecursionError) as exc:
        parser.error(f"invalid budget: {exc}")

    # Only this process and its disposable children see the synthetic identity.
    for key in tuple(os.environ):
        if key.startswith(("TENDMEM_", "GIT_")) or key == "CODEX_THREAD_ID":
            del os.environ[key]
    os.environ.update(PYTHONPATH=str(ROOT / "src"), PYTHONHASHSEED="0", TENDMEM_REMOTE_OFFLINE="1",
                      GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="maintenance.autoDetach", GIT_CONFIG_VALUE_0="false",
                      GIT_CONFIG_KEY_1="gc.autoDetach", GIT_CONFIG_VALUE_1="false",
                      GIT_AUTHOR_NAME="Scale", GIT_COMMITTER_NAME="Scale",
                      GIT_AUTHOR_EMAIL="scale@example.invalid", GIT_COMMITTER_EMAIL="scale@example.invalid")
    now = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        kernel = kernel_digest()
        with tempfile.TemporaryDirectory(prefix="tend-scale-") as tmp:
            os.environ.update(TENDMEM_KEYS="dir", TENDMEM_KEY_DIR=str(Path(tmp) / "keys"))
            times = measure(Path(tmp).resolve(), args.records, args.samples, now, args.history)
        if kernel != kernel_digest():
            raise ValueError("kernel sources changed during measurement")
        git = subprocess.check_output(["git", "--version"], text=True).strip()
    except (StoreError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"Scale check failed: {exc}", file=sys.stderr)
        return 1
    report = {
        **profile, "warmup_rounds": 1, "gate": args.gate,
        "date_utc": now.date().isoformat(), "python": platform.python_version(),
        "os": platform.system(), "machine": platform.machine(), "git": git, "tendmemory": __version__,
        "kernel_sha256": kernel, "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        **summarize(times, limits),
    }
    print(json.dumps(report, indent=2))
    return int(bool(report["over_budget"]))


if __name__ == "__main__":
    sys.exit(main())
