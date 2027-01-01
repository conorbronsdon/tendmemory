#!/usr/bin/env python3
"""Measure how recall ranks outside data as a store grows, with no model.

Reads the MemoryData archive you downloaded (eval/README.md, "Recall on
outside data"). Its retrieval scaling file is built from LoCoMo, CC BY-NC 4.0:
non-commercial use only, and never commit it or excerpts of it.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from tendmemory import __version__  # noqa: E402
from tendmemory.recall import _compile, _ranked  # noqa: E402

SOURCE = "https://zenodo.org/records/25313024"
ARCHIVE_SHA256 = "e05c4188f0ea88bf51e363d547742b4a518f1e5d27981aff013b3868a177868c"
MEMBER = "datasets/microbenchmarks/retrieval_scaling.jsonl"
TOP = 5


def load(path, sha256=ARCHIVE_SHA256):
    """The archive's rows. Each is one store: its records and its questions."""
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError("the file is not the pinned MemoryData-Evaluation.zip from " + SOURCE)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return [json.loads(line) for line in archive.read(MEMBER).splitlines()]


def opaque(record_id):
    """Recall breaks its last ties by ID, and the data's IDs name the
    conversation a record came from, so recall must not see them."""
    return "r" + hashlib.sha256(record_id.encode()).hexdigest()[:16]


def rank(records, question):
    """The opaque IDs of matching records, in the order recall lists them."""
    search = _compile(question, None, "any")
    matches = []
    for item in records:
        rid = opaque(item["record_id"])
        found = SimpleNamespace(record={"subject": rid, "claim": item["text"]}, authority="agent_report")
        matches.append((rid, found, search.score(found.record)))
    return [candidate[4] for candidate in _ranked(search, matches)]


def measure(rows):
    """Per store size, the mean share of a question's evidence in the top results."""
    shares = {}
    for row in rows:
        for question in row["questions"]:
            evidence = {opaque(rid) for rid in question["evidence_record_ids"]}
            top = rank(row["records"], question["question"])[:TOP]
            shares.setdefault(len(row["records"]), []).append(len(evidence.intersection(top)) / len(evidence))
    return [{"records": size, "questions": len(found), "recall_at_%d" % TOP: round(sum(found) / len(found), 4)}
            for size, found in sorted(shares.items())]


def commit():
    """The checkout's commit, marked when files differ from it."""
    run = subprocess.run(["git", "-C", str(ROOT), "describe", "--always", "--dirty", "--abbrev=40", "--exclude=*"],
                         capture_output=True, text=True)
    return run.stdout.strip() or None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("archive", help="path to the downloaded MemoryData-Evaluation.zip")
    args = parser.parse_args(argv)
    try:
        rows = load(args.archive)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps({
        "data": "MemoryData M3, retrieval scaling", "source": SOURCE, "archive_sha256": ARCHIVE_SHA256,
        "data_license": "CC BY-NC 4.0 (built from LoCoMo)",
        "tendmemory": __version__, "commit": commit(), "match": "any", "hybrid_index": False,
        "sizes": measure(rows),
    }, indent=2))


if __name__ == "__main__":
    main()
