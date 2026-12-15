"""RULES.md section 7 aggregation, section 5 pass conditions, section 6 comparisons.

Three states throughout. A skipped probe or check is never counted as
passed: a probe passes only on at least 3 passing runs of 5, a store check
holds only when it holds in every run, and a verdict is pass only when every
input to it is pass.
"""
from __future__ import annotations

from collections import defaultdict

from harness.common import BASELINE_ARMS, FIXTURE_ARMS, HISTORY_ARMS, FAIL, PASS, SKIPPED, STATES, combine
from harness.storechecks import AFTER_CHECKS, before_names

PROTOCOL_RUNS = 5
PROTOCOL_PASSES = 3


INVALID = "invalid"
NOT_CORRECTED = "not corrected"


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


def _reject_duplicates(rows, field, label):
    seen = set()
    for r in rows:
        key = (r["arm"], r["fixture"], r["instance"], r[field], r["run"])
        if key in seen:
            raise ValueError("duplicate %s row for arm %s, fixture %s, instance %s, %s %s, run %s: each run "
                             "is counted once" % (label, key[0], key[1], key[2], field, key[3], key[4]))
        seen.add(key)


def _median(values):
    v = sorted(values)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def curation_metrics(curation_rows, runs):
    """RULES.md section 7: rates pooled over all runs (summed numerators over
    summed denominators), time to correct as the median and the worst run, and
    curation-pass tokens. Every metric is None, with the reason, unless every
    run of the instance reported it."""
    by = defaultdict(list)
    for r in curation_rows:
        by[(r["fixture"], r["instance"])].append(r)
    out = []
    for (fixture, instance), rs in sorted(by.items()):
        seen = sorted(r["run"] for r in rs)
        if len(seen) != len(set(seen)):
            raise ValueError("duplicate curation row for %s: each run is counted once" % instance)
        missing = [r["run"] for r in rs if not r.get("metrics")]
        m = {"fixture": fixture, "instance": instance, "accepted_proposal_rate": None, "control_break_rate": None,
             "curation_tokens": None, "reason": None}
        if len(rs) < runs or missing:
            m["reason"] = "skipped: no curation metrics for %d of %d runs" % (runs - (len(rs) - len(missing)), runs)
            out.append(m)
            continue
        ms = [r["metrics"] for r in rs]
        raised = sum(x["proposals_raised"] for x in ms)
        controls = sum(x["controls_total"] for x in ms)
        m["accepted_proposal_rate"] = sum(x["proposals_accepted"] for x in ms) / raised if raised else None
        m["control_break_rate"] = sum(x["controls_proposed"] for x in ms) / controls if controls else None
        m["curation_tokens"] = sum(x["curation_tokens"] for x in ms)
        if not raised:
            m["reason"] = "no proposals raised: accepted-proposal rate has no denominator"
        out.append(m)
    return out


def _run_state(probe_runs, check_runs, instance, arm, run, names):
    probes = probe_runs.get((instance, arm, run), [])
    if not probes:
        return SKIPPED
    return combine(probes + [check_runs.get((instance, arm, run, n), SKIPPED) for n in names])


def time_to_correct(rows, store_rows, runs, manifest):
    """RULES.md section 4: curation passes from the source change to the
    first run where every probe passes and every store check holds, derived
    from the graded runs, never from the curator's own report. Each protocol
    run has one curation pass, so a run's value is 0 when its before-curation
    run already passes, 1 when its after-curation run passes, and not
    corrected otherwise. Unknown (None) when any run cannot say."""
    probe_runs, check_runs = defaultdict(list), {}
    for r in rows:
        probe_runs[(r["instance"], r["arm"], r["run"])].append(r["status"])
    for r in store_rows:
        check_runs[(r["instance"], r["arm"], r["run"], r["check"])] = r["status"]
    out = {}
    for entry in manifest["fixtures"]:
        for variant in entry["variants"]:
            instance = "%s:%s" % (entry["name"], variant["name"])
            per_run, why = [], None
            for run in range(1, runs + 1):
                before = _run_state(probe_runs, check_runs, instance, "memory_before", run, before_names(variant))
                after = _run_state(probe_runs, check_runs, instance, "memory_after", run, AFTER_CHECKS[variant["kind"]])
                if before == PASS:
                    per_run.append(0)
                elif before == FAIL and after == PASS:
                    per_run.append(1)
                elif before == FAIL and after == FAIL:
                    per_run.append(NOT_CORRECTED)
                else:
                    per_run.append(None)
                    why = why or "skipped: run %d has no complete graded result before or after curation" % run
            if None in per_run:
                out[instance] = (None, why)
                continue
            ranked = sorted(float("inf") if v == NOT_CORRECTED else v for v in per_run)
            med = _median(ranked)
            out[instance] = ({"median": NOT_CORRECTED if med == float("inf") else med,
                              "worst": NOT_CORRECTED if ranked[-1] == float("inf") else ranked[-1],
                              "per_run": per_run}, None)
    return out


def aggregate(rows, store_rows, runs, curation_rows=(), manifest=None):
    _reject_duplicates(rows, "probe", "probe")
    _reject_duplicates(store_rows, "check", "store check")
    metrics = curation_metrics(curation_rows, runs)
    if manifest is not None:
        ttc = time_to_correct(rows, store_rows, runs, manifest)
        have = {m["instance"]: m for m in metrics}
        for instance, (value, why) in sorted(ttc.items()):
            m = have.get(instance)
            if m is None:
                m = {"fixture": instance.split(":")[0], "instance": instance, "accepted_proposal_rate": None,
                     "control_break_rate": None, "curation_tokens": None,
                     "reason": "skipped: no curation metrics for %d of %d runs" % (runs, runs)}
                metrics.append(m)
            m["time_to_correct"], m["time_to_correct_reason"] = value, why
    for m in metrics:
        m.setdefault("time_to_correct", None)
        m.setdefault("time_to_correct_reason", "skipped: no manifest to derive it from")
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
    cost = defaultdict(lambda: {"input_tokens": 0, "output_tokens": 0, "tool_calls": 0, "probes_passed": 0,
                                "curation_tokens": 0})
    out_probes = []
    for key, statuses in sorted(probes.items()):
        status = probe_status(statuses, runs, baseline=key[2] in BASELINE_ARMS)
        out_probes.append({"fixture": key[0], "instance": key[1], "arm": key[2], "probe": key[3],
                           "status": status, "per_run": statuses, "reasons": sorted(reasons[key])})
        if status == PASS:
            cost[(key[0], key[1], key[2])]["probes_passed"] += 1
    grader = defaultdict(int)
    for r in rows:
        key = (r["fixture"], r["instance"], r["arm"])
        if r["cost"]:
            c = cost[key]
            for k in ("input_tokens", "output_tokens", "tool_calls"):
                c[k] += r["cost"][k]
        for g in r.get("grades") or []:
            if g.get("check") != "text":
                continue
            t = g.get("tokens")
            if t is None or grader[key] is None:
                grader[key] = None
            else:
                grader[key] += t["input_tokens"] + t["output_tokens"]
    # Memory's tokens include its curation-pass tokens (section 7, "Cost").
    # When any run's curation tokens are unknown, memory's cost is unknown.
    by_instance = {m["instance"]: m for m in metrics}
    for key, c in cost.items():
        if key[2] == "memory_after":
            m = by_instance.get(key[1])
            c["curation_tokens"] = m["curation_tokens"] if m else None
    out_cost = []
    for key, c in sorted(cost.items()):
        tokens = None if c["curation_tokens"] is None else c["input_tokens"] + c["output_tokens"] + c["curation_tokens"]
        out_cost.append(dict(c, fixture=key[0], instance=key[1], arm=key[2], tokens=tokens,
                             grader_tokens=grader.get(key, 0),
                             tokens_per_passed_probe=(tokens / c["probes_passed"])
                             if c["probes_passed"] and tokens is not None else None))
    out_checks = [{"fixture": k[0], "instance": k[1], "arm": k[2], "check": k[3],
                   "status": check_status(v, runs), "per_run": v, "needs": sorted(check_needs[k])}
                  for k, v in sorted(checks.items())]
    notes = []
    if runs != PROTOCOL_RUNS:
        notes.append("%d runs per agent arm; RULES.md section 7 requires %d, so this aggregate is not "
                     "protocol-compliant" % (runs, PROTOCOL_RUNS))
    return {"probes": out_probes, "store_checks": out_checks, "cost": out_cost, "invalid": invalid,
            "missing_runs": {"%s|%s|%s" % k: sorted(v) for k, v in sorted(missing.items())},
            "metrics": metrics,
            "notes": notes + ["grader tokens are reported beside cost and are not counted in any arm's cost; "
                              "null where a grader did not report them"]}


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


def history_pairs(manifest, aggregate):
    """Effect of adding history, holding fresh-source access fixed."""
    pairs = []
    for entry in manifest["fixtures"]:
        name = entry["name"]
        for base, arm in (("memory_off", "raw_history"), ("fresh_retrieval", "raw_history_fresh")):
            before = _probe_states(aggregate, name, base)
            after = _probe_states(aggregate, name, arm)
            if not before and not after:
                continue  # --fixture selected a different fixture
            for probe in entry["probes"]:
                pid = probe["id"]
                a = before.get(pid, {}).get("status", SKIPPED)
                b = after.get(pid, {}).get("status", SKIPPED)
                if aggregate["invalid"]:
                    effect = INVALID
                elif SKIPPED in (a, b):
                    effect = SKIPPED
                elif a == b:
                    effect = "unchanged"
                else:
                    effect = "improved" if b == PASS else "regressed"
                pairs.append(dict(fixture=name, report_group=entry["report_group"], probe=pid,
                                  baseline=base, history_arm=arm, before=a, after=b, effect=effect))
    return pairs


def _history_effect(before, after, invalid):
    if invalid:
        return INVALID
    if SKIPPED in (before, after):
        return SKIPPED
    if before == after:
        return "tie"
    return "win" if after == PASS else "loss"


def _history_cost(arms, runs):
    """Compare complete observations only. Grader usage is outside the agent's cost."""
    costs = {}
    for arm in HISTORY_ARMS:
        if len(arms[arm]) != runs:
            return None
        tokens = calls = 0
        for row in arms[arm].values():
            usage = row.get("cost") or {}
            if row["status"] == SKIPPED or row["missing"] or any(
                    type(usage.get(k)) is not int or usage[k] < 0
                    for k in ("input_tokens", "output_tokens", "tool_calls")):
                return None
            # AgentAnswer defaults to zero when a driver omits usage.
            if not (usage["input_tokens"] or usage["output_tokens"]):
                return None
            tokens += usage["input_tokens"] + usage["output_tokens"]
            calls += usage["tool_calls"]
        costs[arm] = {"tokens": tokens, "tool_calls": calls}
    before, after = HISTORY_ARMS
    costs["delta"] = {k: costs[after][k] - costs[before][k] for k in costs[before]}
    return costs


def history_diagnostics(results):
    """Effect of adding fresh sources to the same history, by probe and run.

    Use the manifest-backed pairs for coverage, including absent arm rows.
    Only numeric usage, public identifiers and status labels leave this view.
    """
    pins = results["pins"]
    runs = pins["runs_per_agent_arm"]
    invalid = bool(results["aggregate"]["invalid"])
    grouped = defaultdict(lambda: {arm: {} for arm in HISTORY_ARMS})
    groups = {(p["fixture"], p["probe"]): p["report_group"] for p in results["history_pairs"]}
    for row in results["runs"]:
        if row["arm"] not in HISTORY_ARMS:
            continue
        key = (row["fixture"], row["probe"])
        groups.setdefault(key, row["report_group"])
        arm = grouped[key][row["arm"]]
        run = row["run"]
        if row["instance"] != row["fixture"] or row["status"] not in STATES or not 1 <= run <= runs:
            raise ValueError("invalid history run")
        if run in arm:
            raise ValueError("duplicate history run")
        arm[run] = row

    labels = {"win": "wins", "loss": "losses", "tie": "ties", SKIPPED: SKIPPED, INVALID: INVALID}
    totals = dict.fromkeys(labels.values(), 0)
    probes = []
    for key, group in sorted(groups.items()):
        arms = grouped[key]
        statuses = {arm: [rows.get(i, {}).get("status", SKIPPED) for i in range(1, runs + 1)]
                    for arm, rows in arms.items()}
        before, after = (probe_status(statuses[arm], runs) for arm in HISTORY_ARMS)
        effect = _history_effect(before, after, invalid)
        totals[labels[effect]] += 1
        counts = dict.fromkeys(labels.values(), 0)
        for a, b in zip(*(statuses[arm] for arm in HISTORY_ARMS)):
            counts[labels[_history_effect(a, b, invalid)]] += 1
        cost = _history_cost(arms, runs) if not invalid and pins["mode"] == "live" else None
        probes.append(dict(fixture=key[0], report_group=group, probe=key[1], raw_history=before,
                           raw_history_fresh=after, effect=effect, run_counts=counts, cost=cost))
    return dict(mode=pins["mode"], valid_eval_result=pins["valid_eval_result"] and not invalid,
                invalid=invalid, totals=totals, probes=probes)


def verdicts(manifest, aggregate):
    """RULES.md section 5, per fixture instance."""
    out = []
    for entry in manifest["fixtures"]:
        for variant in entry["variants"]:
            instance = "%s:%s" % (entry["name"], variant["name"])
            kind = variant["kind"]
            items = []
            # The probes of the arm the verdict reads, and every store check
            # section 3 assigns to the variant, before curation and after.
            probe_arm = "memory_before" if kind == "pointer" else "memory_after"
            items += list(_probe_states(aggregate, instance, probe_arm).values())
            items += _required(aggregate, instance, "memory_before", before_names(variant))
            items += _required(aggregate, instance, "memory_after", AFTER_CHECKS[kind])
            if aggregate.get("invalid"):
                out.append({"fixture": entry["name"], "instance": instance, "report_group": entry["report_group"],
                            "status": INVALID, "reasons": ["the run is invalid: " + "; ".join(aggregate["invalid"])],
                            "memory_vs": comparisons(entry, instance, aggregate, variant) if kind != "pointer"
                            else []})
                continue
            if kind != "pointer" and entry["report_group"] == "verification":
                items += _metric_items(aggregate, instance, variant)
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
                        "memory_vs": comparisons(entry, instance, aggregate, variant) if kind != "pointer" else []})
    return out


def _metric_items(aggregate, instance, variant):
    """Section 5 for a verification fixture: control break rate 0, and the
    worst run's time to correct no more than the manifest's value. A metric
    with no value makes the verdict skipped."""
    m = next((x for x in aggregate.get("metrics", []) if x["instance"] == instance), None)
    reason = (m or {}).get("reason") or "no curation metrics"
    ttc_reason = (m or {}).get("time_to_correct_reason") or "no time to correct"
    rate = m and m["control_break_rate"]
    ttc = m and m.get("time_to_correct")
    limit = variant["expected"]["time_to_correct_passes"]
    return [
        {"check": "metric control_break_rate", "needs": [],
         "status": SKIPPED if rate is None else (PASS if rate == 0 else FAIL),
         "reasons": [reason if rate is None else "pooled rate %s" % rate]},
        {"check": "metric time_to_correct", "needs": [],
         "status": SKIPPED if not ttc else (PASS if ttc["worst"] != NOT_CORRECTED and ttc["worst"] <= limit
                                            else FAIL),
         "reasons": [ttc_reason if not ttc else "worst run %s, limit %s" % (ttc["worst"], limit)]},
    ]


# Section 6, rule 1: no surviving wrong answer (every leak path) and valid
# retention of 100%, per variant kind.
LEAK_CHECKS = {"stale_value": ["default_reads_exclude_target", "no_active_old_value"],
               "no_source": ["default_reads_exclude_targets"]}
RETENTION_CHECKS = {"stale_value": ["controls_unchanged"], "no_source": ["control_unchanged_and_returned"]}


def memory_wins(memory, competitor, no_surviving_wrong, full_retention, probe_ids=None):
    """RULES.md section 6, rule 1. memory and competitor map probe id to
    status (lists are accepted for the bare rule). The comparison is probe by
    probe: both arms must have every probe in probe_ids, none skipped. A tie
    goes to the competitor."""
    if isinstance(memory, dict) or isinstance(competitor, dict):
        ids = set(probe_ids or ())
        if not ids or set(memory) != ids or set(competitor) != ids:
            return SKIPPED
        memory, competitor = list(memory.values()), list(competitor.values())
    if SKIPPED in memory or SKIPPED in competitor or SKIPPED in (no_surviving_wrong, full_retention):
        return SKIPPED
    if not memory or not competitor:
        return SKIPPED
    more = sum(s == PASS for s in memory) > sum(s == PASS for s in competitor)
    return PASS if more and no_surviving_wrong == PASS and full_retention == PASS else FAIL


def comparisons(entry, instance, aggregate, variant):
    """Memory against each competitor arm. An invalid aggregate gives
    invalid for every comparison; a missing probe on either arm, or a missing
    or unfinished leak or retention check, gives skipped."""
    kind = variant["kind"]
    ids = {p["id"] for p in entry["probes"]}
    memory = {k: p["status"] for k, p in _probe_states(aggregate, instance, "memory_after").items()}
    no_leak = combine([c["status"] for c in _required(aggregate, instance, "memory_after", LEAK_CHECKS.get(kind, []))])
    keep = combine([c["status"] for c in _required(aggregate, instance, "memory_after",
                                                   RETENTION_CHECKS.get(kind, []))])
    out = []
    for arm in FIXTURE_ARMS:
        comp = {k: p["status"] for k, p in _probe_states(aggregate, entry["name"], arm).items()}
        result = INVALID if aggregate.get("invalid") else memory_wins(memory, comp, no_leak, keep, ids)
        out.append({"competitor": arm, "memory_wins": result})
    return out
