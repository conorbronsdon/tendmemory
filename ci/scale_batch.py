"""Compare eight independent CLI lookups with one batch on Linux. See docs/SCALE.md."""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing
import os
import platform
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import scale
from tendmemory.sdk import Memory

LOOKUPS = 8
TOKENS = 800
READS = 2


def workload(count):
    pairs = [[scale.service(start), scale.service(start + 1)]
             for start in (i * (count - 3) // (LOOKUPS - 1) for i in range(LOOKUPS))]
    queries = [" ".join(reversed(pair)) for pair in pairs]
    queries[-1] += " " + scale.service(count - 1)  # Due for review, so ineligible.
    return queries, pairs


def validate(results, count):
    queries, pairs = workload(count)
    if [r["query"] for r in results] != queries:
        raise ValueError("missing or reordered queries")
    for report, pair in zip(results, pairs):
        rows = report["results"]
        if report["omitted"] != 0 or [row["id"] for row in rows] != pair:
            raise ValueError("rank, eligibility or omissions differ from the generated records")
        for row in rows:
            expected = "source changed" if row["id"] == scale.service(0) else "verified"
            if row["read_state"] != expected or row["class"] != "agent_report" or row["section"] != "main":
                raise ValueError("unexpected source state, authority or section")


def measure_group(store, count, batch):
    """Run in a fresh supervisor so earlier child RSS peaks cannot leak across arms."""
    import resource

    queries, _ = workload(count)
    n = LOOKUPS if batch else 1
    prefix = [sys.executable, "-m", "tendmemory.cli", "--store", str(store), "recall", "--json",
              "--budget", str(n * TOKENS), "--read-budget", str(n * READS)]
    payload = json.dumps(queries) if batch else ""
    commands = [prefix + ["--batch"]] if batch else [prefix + [q] for q in queries]
    outputs = []
    start = time.perf_counter_ns()
    for cmd in commands:
        run = subprocess.run(cmd, cwd=store.parent, capture_output=True, encoding="utf-8",
                             input=payload, timeout=120)
        if run.returncode or run.stderr:
            raise ValueError(f"recall failed (exit {run.returncode}): {run.stderr[-500:]}")
        outputs.append(run.stdout)
    elapsed = time.perf_counter_ns() - start
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    validate(json.loads(outputs[0]) if batch else [json.loads(s) for s in outputs], count)
    return {"wall_ms": elapsed / 1_000_000, "peak_child_kib": peak}


def compare(root, count, now, hybrid):
    store_path, _ = scale.prepare(root, count, now)
    store = scale.Store(store_path, clock=lambda: now, runtime="scale")
    rid = scale.service(count - 1)
    folder, record, body = store.load(rid)
    record["review"]["next_review"] = now.date().isoformat()
    path = store_path / folder / (rid + ".md")
    scale.write_text_lf(path, scale.render_record_file(record, body))
    store._commit([path], "Mark one service due for review")
    store.config_change("modules.hybrid-index", hybrid)
    if scale.Store(store_path).config["modules"].get("hybrid-index") is not hybrid:
        raise ValueError("unexpected hybrid-index configuration")
    head = scale._git(store_path, "rev-parse", "HEAD").stdout
    queries, _ = workload(count)
    warm = Memory(store_path).recall_many(queries, token_budget=TOKENS * LOOKUPS, read_budget=READS * LOOKUPS)
    validate([result.as_json() for result in warm], count)
    metrics = {}
    for batch in (hybrid, not hybrid):  # Alternate order between modes.
        with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as worker:
            metrics["batch" if batch else "independent"] = worker.submit(measure_group, store_path, count, batch).result()
    if (scale._git(store_path, "rev-parse", "HEAD").stdout != head
            or scale._git(store_path, "status", "--porcelain", "--untracked-files=all").stdout):
        raise ValueError("benchmark changed store files or commits")
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=int, default=1000, help="17 to 1000, default 1000")
    args = parser.parse_args()
    if sys.platform != "linux" or not 17 <= args.records <= 1000:
        parser.error("use Linux and 17 to 1000 records")
    for key in tuple(os.environ):
        if key.startswith(("TENDMEM_", "GIT_")) or key == "CODEX_THREAD_ID":
            del os.environ[key]
    os.environ.update(PYTHONPATH=str(scale.ROOT / "src"), PYTHONHASHSEED="0", TENDMEM_REMOTE_OFFLINE="1",
                      GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="maintenance.autoDetach", GIT_CONFIG_VALUE_0="false",
                      GIT_CONFIG_KEY_1="gc.autoDetach", GIT_CONFIG_VALUE_1="false",
                      GIT_AUTHOR_NAME="Scale", GIT_COMMITTER_NAME="Scale",
                      GIT_AUTHOR_EMAIL="scale@example.invalid", GIT_COMMITTER_EMAIL="scale@example.invalid")
    now = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    digest = scale.kernel_digest()
    timings = {}
    for hybrid in (False, True):
        with tempfile.TemporaryDirectory(prefix="tend-batch-") as tmp:
            root = Path(tmp).resolve()
            os.environ.update(TENDMEM_KEYS="dir", TENDMEM_KEY_DIR=str(root / "keys"))
            timings["hybrid_on" if hybrid else "hybrid_off"] = compare(root, args.records, now, hybrid)
    if digest != scale.kernel_digest():
        raise ValueError("kernel sources changed during measurement")
    print(json.dumps({
        "workload": "eight-pairs-v1", "records": args.records, "date_utc": now.date().isoformat(),
        "queries": workload(args.records)[0], "tokens": LOOKUPS * TOKENS, "reads": LOOKUPS * READS,
        "python": platform.python_version(), "machine": platform.machine(), "os": platform.system(),
        "git": subprocess.check_output(["git", "--version"], text=True).strip(),
        "kernel_sha256": digest, "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "scale_sha256": hashlib.sha256(Path(scale.__file__).read_bytes()).hexdigest(),
        "rank_and_eligibility": "passed", "timings": timings,
    }, indent=2))


if __name__ == "__main__":
    main()
