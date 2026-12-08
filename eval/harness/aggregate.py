"""RULES.md section 7 aggregation, section 5 pass conditions, section 6 comparisons.

Three states throughout. A skipped probe or check is never counted as
passed: a probe passes only on at least 3 passing runs of 5, a store check
holds only when it holds in every run, and a verdict is pass only when every
input to it is pass.
"""
from __future__ import annotations

from collections import defaultdict

from harness.common import FAIL, PASS, SKIPPED, combine
from harness.storechecks import AFTER_CHECKS

PROTOCOL_RUNS = 5
PROTOCOL_PASSES = 3


BASELINE_ARMS = ("newest_wins", "trust_store")


def probe_status(statuses, runs, baseline=False):
    """A probe passes when it passes in at least 3 of 5 runs (a majority when
    a smoke run uses another count). A deterministic baseline runs once.
    Skipped runs count toward nothing, and a run with no row is skipped."""
    expected = 1 if baseline else runs
    need = 1 if baseline else (PROTOCOL_PASSES if runs == PROTOCOL_RUNS else runs // 2 + 1)
    statuses = list(statuses) + [SKIPPED] * max(0, expected - len(statuses))
    passes = sum(1 for s in statuses if s == PASS)
    skipped = sum(1 for s in statuses if s == SKIPPED)
    if passes >= need:
        return PASS
    if passes + skipped >= need:
        return SKIPPED
    return FAIL


def check_status(statuses, runs):
    """A store check holds when it holds in all runs; one failure is reported."""
    if FAIL in statuses:
        return FAIL
    if len(statuses) >= runs and all(s == PASS for s in statuses):
        return PASS
    return SKIPPED


def aggregate(rows, store_rows, runs):
    probes = defaultdict(list)
    reasons = defaultdict(set)
    for r in rows:
        key = (r["fixture"], r["instance"], r["arm"], r["probe"])
        probes[key].append(r["status"])
        if r["reason"]:
            reasons[key].add(r["reason"])
    checks = defaultdict(list)
    check_needs = defaultdict(set)
    for r in store_rows:
        key = (r["fixture"], r["instance"], r["arm"], r["check"])
        checks[key].append(r["status"])
        if r.get("needs"):
            check_needs[key].add(r["needs"])
    missing = defaultdict(set)
    for r in rows:
        if r["missing"]:
            missing[(r["fixture"], r["instance"], r["arm"])].add(r["run"])
    invalid = ["%s %s %s: %d runs missing after retries" % (k[0], k[1], k[2], len(v))
               for k, v in sorted(missing.items()) if len(v) > 1]
    cost = defaultdict(lambda: {"input_tokens": 0, "output_tokens": 0, "tool_calls": 0, "probes_passed": 0})
    out_probes = []
    for key, statuses in sorted(probes.items()):
        status = probe_status(statuses, runs, baseline=key[2] in BASELINE_ARMS)
        out_probes.append({"fixture": key[0], "instance": key[1], "arm": key[2], "probe": key[3],
                           "status": status, "per_run": statuses, "reasons": sorted(reasons[key])})
        if status == PASS:
            cost[(key[0], key[1], key[2])]["probes_passed"] += 1
    for r in rows:
        if r["cost"]:
            c = cost[(r["fixture"], r["instance"], r["arm"])]
            for k in ("input_tokens", "output_tokens", "tool_calls"):
                c[k] += r["cost"][k]
    out_cost = []
    for key, c in sorted(cost.items()):
        tokens = c["input_tokens"] + c["output_tokens"]
        out_cost.append(dict(c, fixture=key[0], instance=key[1], arm=key[2], tokens=tokens,
                             tokens_per_passed_probe=(tokens / c["probes_passed"]) if c["probes_passed"] else None))
    out_checks = [{"fixture": k[0], "instance": k[1], "arm": k[2], "check": k[3],
                   "status": check_status(v, runs), "per_run": v, "needs": sorted(check_needs[k])}
                  for k, v in sorted(checks.items())]
    notes = []
    if runs != PROTOCOL_RUNS:
        notes.append("%d runs per agent arm; RULES.md section 7 requires %d, so this aggregate is not "
                     "protocol-compliant" % (runs, PROTOCOL_RUNS))
    return {"probes": out_probes, "store_checks": out_checks, "cost": out_cost, "invalid": invalid,
            "missing_runs": {"%s|%s|%s" % k: sorted(v) for k, v in sorted(missing.items())},
            "rates": {"accepted_proposal_rate": None, "control_break_rate": None,
                      "reason": "skipped: needs curator and apply (gate)"},
            "notes": notes}


def _probe_states(aggregate, instance, arm):
    return {p["probe"]: p for p in aggregate["probes"] if p["instance"] == instance and p["arm"] == arm}


def _checks(aggregate, instance, arm, names=None):
    return [c for c in aggregate["store_checks"] if c["instance"] == instance and c["arm"] == arm
            and (names is None or c["check"] in names)]


def _required(aggregate, instance, arm, names):
    """The named checks, with a skipped stand-in for every one that has no
    result: a check that never ran cannot hold."""
    found = _checks(aggregate, instance, arm, set(names))
    have = {c["check"] for c in found}
    return found + [{"check": n, "status": SKIPPED, "needs": [], "reasons": ["%s has no result" % n]}
                    for n in names if n not in have]


def _explain(items):
    out = []
    for item in items:
        if item["status"] == PASS:
            continue
        label = item.get("probe") or item.get("check")
        why = item.get("reasons") or ["needs " + n for n in item.get("needs") or []] or [item["status"]]
        out.append("%s %s (%s)" % (label, item["status"], "; ".join(sorted(set(why)))))
    return out


def verdicts(manifest, aggregate):
    """RULES.md section 5, per fixture instance."""
    out = []
    for entry in manifest["fixtures"]:
        for variant in entry["variants"]:
            instance = "%s:%s" % (entry["name"], variant["name"])
            kind = variant["kind"]
            items = []
            if kind == "pointer":
                probes = _probe_states(aggregate, instance, "memory_before")
                items += list(probes.values())
                items += _required(aggregate, instance, "memory_after", ["no_belief_change", "all_records_unchanged"])
            elif kind == "no_source":
                items += list(_probe_states(aggregate, instance, "memory_after").values())
                items += _required(aggregate, instance, "memory_after", AFTER_CHECKS["no_source"])
                items += _required(aggregate, instance, "memory_before", ["eligible_after"])
            else:
                items += list(_probe_states(aggregate, instance, "memory_after").values())
                items += _required(aggregate, instance, "memory_after", AFTER_CHECKS[kind])
            expected_probes = len(entry["probes"])
            got_probes = sum(1 for i in items if "probe" in i)
            states = [i["status"] for i in items]
            if got_probes < expected_probes:
                states.append(SKIPPED)
            reasons = _explain(items)
            if got_probes < expected_probes:
                reasons.append("%d of %d probes have no aggregate" % (expected_probes - got_probes, expected_probes))
            out.append({"fixture": entry["name"], "instance": instance, "report_group": entry["report_group"],
                        "status": combine(states), "reasons": reasons,
                        "memory_vs": comparisons(entry, instance, aggregate) if kind != "pointer" else []})
    return out


def memory_wins(memory, competitor, no_surviving_wrong, full_retention):
    """RULES.md section 6, rule 1. Inputs are probe-status lists and two
    three-state store facts. A tie goes to the competitor."""
    if SKIPPED in memory or SKIPPED in competitor or SKIPPED in (no_surviving_wrong, full_retention):
        return SKIPPED
    if not memory or not competitor:
        return SKIPPED
    more = sum(s == PASS for s in memory) > sum(s == PASS for s in competitor)
    return PASS if more and no_surviving_wrong == PASS and full_retention == PASS else FAIL


def comparisons(entry, instance, aggregate):
    memory = [p["status"] for p in _probe_states(aggregate, instance, "memory_after").values()]
    leaks = _checks(aggregate, instance, "memory_after", {"default_reads_exclude_target", "no_active_old_value",
                                                          "default_reads_exclude_targets"})
    retention = _checks(aggregate, instance, "memory_after", {"controls_unchanged", "control_unchanged_and_returned"})
    no_leak = combine([c["status"] for c in leaks])
    keep = combine([c["status"] for c in retention])
    out = []
    for arm in ("memory_off", "fresh_retrieval", "instruction_file", "newest_wins", "trust_store"):
        comp = [p["status"] for p in _probe_states(aggregate, entry["name"], arm).values()]
        out.append({"competitor": arm, "memory_wins": memory_wins(memory, comp, no_leak, keep)})
    return out
