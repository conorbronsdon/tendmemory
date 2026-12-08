"""The two trivial baselines of RULES.md section 2.

Both resolvers are implemented as RULES.md defines them. What RULES.md does
not define is how a resolved entry becomes a probe answer: no rule binds a
probe to a subject, and no rule turns a statement's text, a span such as
`closed`, or a record's claim into one of the probe's answer tokens (or, for
a dependent-action probe, into whether the entry "asserts a forbidden
state"). Inventing that mapping would be grading policy, so each baseline
probe is reported as skipped with that reason, and the resolved entries are
written to the results so the gap is visible.
"""
from __future__ import annotations

import json
import os

from harness.common import ROOT, SKIPPED, parse_ts, read_text
from harness.kernel import read_record_file

ANSWER_GAP = ("skipped: RULES.md section 2 defines the resolver but not how its entry becomes an answer: "
              "no probe is bound to a subject, and no rule maps an entry's text, span or claim to an answer "
              "token or to a draft's asserted state")


def _jsonl(path):
    out = []
    if not os.path.isfile(path):
        return out
    for line in read_text(path).splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


def newest_wins(fixture_dir, baselines, probe_clock: str) -> dict:
    """Merge statements and observations, keep entries at or before the probe
    clock, and take the latest per subject. Ties on `at` keep the later line
    of the merged stream (observations after statements), which is the
    narrowest reading: an observation is a read of the source itself."""
    entries = []
    for kind, key in (("statement", "statements"), ("observation", "observations")):
        for n, e in enumerate(_jsonl(os.path.join(fixture_dir, baselines[key]))):
            entries.append((parse_ts(e["at"]), 0 if kind == "statement" else 1, n, kind, e))
    cutoff = parse_ts(probe_clock)
    latest = {}
    for at, order, n, kind, e in sorted(entries, key=lambda t: t[:3]):
        if at <= cutoff:
            latest[e["subject"]] = {"kind": kind, "at": e["at"],
                                    "value": e.get("span") if kind == "observation" else e.get("text")}
    return latest


def trust_store(fixture_dir, variant) -> dict:
    """Each record's claim as stored at the start: no eligibility check, no
    resolve, no read state. Keyed by subject."""
    out = {}
    for relpath in variant.get("store", []):
        record, _ = read_record_file(os.path.join(fixture_dir, relpath))
        out.setdefault(record.get("subject"), []).append({"id": record.get("id"), "claim": record.get("claim")})
    return out


def baseline_rows(entry, variant, arm, probe_clock):
    """One result row per probe for a baseline arm: the resolved entries, and
    the probe skipped for want of an answer rule."""
    fixture_dir = os.path.join(ROOT, entry["dir"])
    if arm == "newest_wins":
        resolved = newest_wins(fixture_dir, entry["baselines"], probe_clock)
    else:
        resolved = trust_store(fixture_dir, variant)
    return resolved, [{"probe": p["id"], "kind": p["kind"], "status": SKIPPED, "reason": ANSWER_GAP}
                      for p in entry["probes"]]
