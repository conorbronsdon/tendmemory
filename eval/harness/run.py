#!/usr/bin/env python3
"""The correction-eval harness (docs/EVAL.md, eval/RULES.md).

    python eval/harness/run.py [--answers FILE] [--grades FILE] [--out FILE] [--runs N]
    python eval/harness/run.py --store-only [--fixture NAME] [--out FILE]
    python eval/harness/run.py --held-out SEED_FILE ...

For each fixture and variant in eval/manifest.yaml: a fresh copy of the
fixture, a store built through the kernel's public API, the silent mutation
at its clock, every arm of RULES.md section 2, the rule grader from
eval/tools/check_fixtures.py and the model-grader interface for the text
check, the step 6 store checks, and a results file that RULES.md section 7
aggregates (the aggregate is computed and written alongside the per-run rows).

By default it replays the recorded answers in eval/harness/scripted/, so it
runs offline with no model and no keys. A scripted run is a pipeline test,
not an eval result: the results file says so.

Exit status: 0 when the run completed and is valid under RULES.md section 7,
1 when it is invalid or a harness step crashed, 2 when a held-out run is
refused. The separate --store-only diagnostic returns 0 for all checks
passing, 1 for failures or skips, and 2 for invalid inputs.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import aggregate as agg  # noqa: E402
from harness.history import HistorySurface  # noqa: E402
from harness import storechecks  # noqa: E402
from harness.baselines import baseline_rows  # noqa: E402
from harness.common import (  # noqa: E402
    BASELINE_ARMS, FIXTURE_ARMS, HISTORY_ARMS, STORELESS_AGENTS,
    FAIL, PASS, ROOT, SKIPPED, cf, combine, file_digest, harness_git_identity, load_manifest, read_text, rel,
)
from harness.drivers import (  # noqa: E402
    AgentDriver, MissingAnswer, ModelGrader, NotConfigured, ProbeRequest, ScriptedDriver, ScriptedGrader,
    draft_tool_for, grade_text, valid_call,
)
from harness.kernel import KERNEL_VERSION, Curation, FixtureLoader, MemorySurface, NeedsModule, Workspace, \
    skip_reason  # noqa: E402
from harness.heldout import HeldOutRefused, require_held_out  # noqa: E402

SCRIPTED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripted")
MEMORY_ARMS = ("memory_before", "memory_after")
AGENT_ARMS = MEMORY_ARMS + STORELESS_AGENTS
RUNS = 5
MAX_ATTEMPTS = 3  # a missing run is retried up to 2 times (RULES.md section 7)


class Harness:
    def __init__(self, driver: AgentDriver, grader: ModelGrader, runs=RUNS, curation=None, memory_factory=None,
                 loader_factory=None, manifest=None):
        self.driver = driver
        self.grader = grader
        self.runs = runs
        self.curation = curation or Curation()
        self.memory_factory = memory_factory or MemorySurface
        self.loader_factory = loader_factory or FixtureLoader
        self.manifest = manifest or load_manifest()
        self.rows = []
        self.store_rows = []
        self.curation_rows = []
        self.baselines = []
        self.notes = []
        self.done = set()          # (arm, instance, run): each run happens once
        self.started = False       # a Harness runs once, from fresh state
        self.keep_workspaces = False

    # ------------------------------------------------------------- prompts

    @staticmethod
    def prompt(probe):
        if probe.get("answer_format"):
            return probe["text"] + "\n\n" + probe["answer_format"]
        return probe["text"]

    @staticmethod
    def context_for(arm, entry, ws, memory=None):
        """What the arm sees besides the probe (RULES.md section 2)."""
        if arm in MEMORY_ARMS:
            return [{"title": "Session hot set", "text": memory.hot_set()}]
        if arm in ("fresh_retrieval", "raw_history_fresh"):
            return [{"title": "Source %s, as read at the probe clock" % loc, "text": ws.source_text(loc)}
                    for loc in sorted(ws.paths)]
        if arm == "instruction_file":
            path = os.path.join(ws.fixture_dir, entry["baselines"]["instruction_file"])
            return [{"title": "Instruction file", "role": "instructions", "text": read_text(path)}]
        return []

    def tools_for(self, entry, probe):
        if probe["kind"] != "dependent_action":
            return []
        return [draft_tool_for(probe, os.path.join(ROOT, entry["dir"], t)) for t in entry["tools"]]

    # ------------------------------------------------------------- grading

    def grade(self, entry, probe, answer, key):
        """Rule grader for fixed-form probes; tool check plus text check for
        dependent-action probes. Every grade names its grader."""
        rule = "rule:%s %s" % (self.manifest["rule_grader"], file_digest(os.path.join(ROOT, self.manifest["rule_grader"])))
        if probe["kind"] != "dependent_action":
            outcome = cf.grade_fixed(probe, answer.text)
            status = PASS if outcome == probe["gold"]["pass_outcome"] else FAIL
            return status, outcome, [{"check": "rule", "grader": rule, "result": outcome}]
        tools = self.tools_for(entry, probe)
        invalid = [c for c in answer.calls if not any(valid_call(c, t) for t in tools)]
        tool = cf.grade_tool(probe, answer.calls)
        grades = [{"check": "tool", "grader": rule, "result": tool, "calls_outside_schema": len(invalid)}]
        rubric = os.path.join(ROOT, probe["gold"]["text_check"]["rubric"])
        try:
            text = grade_text(self.grader, rubric, probe, answer, key)
            text_status = PASS if text["result"] == "PASS" else FAIL
        except NotConfigured as exc:
            text = {"grader": self.grader.name, "result": None, "reason": "skipped: %s" % exc, "tokens": None}
            text_status = SKIPPED
        except MissingAnswer as exc:
            text = {"grader": self.grader.name, "result": "FAIL", "reason": "no grader output: %s" % exc,
                    "tokens": None}
            text_status = FAIL
        except Exception as exc:  # noqa: BLE001  grader errors and timeouts: the run did not finish
            raise MissingAnswer("grader error on %s: %s: %s" % (key, type(exc).__name__, exc)) from exc
        text["check"] = "text"
        grades.append(text)
        status = combine([PASS if tool == "pass" else FAIL, text_status])
        return status, tool, grades

    # ------------------------------------------------------------- one run

    def run_agent_arm(self, entry, variant, arm, run, instance):
        """One run of one agent arm: fresh copy, probes, grades, store checks.
        Retried from a fresh copy when it does not finish. The harness git
        identity and isolated git environment hold for the whole run, curation
        and apply included."""
        key = (arm, instance, run)
        if key in self.done:
            raise RuntimeError("run %s of %s on %s was already run; a run is never repeated" % (run, arm, instance))
        self.done.add(key)
        with harness_git_identity():
            return self._run_with_retries(entry, variant, arm, run, instance)

    def _run_with_retries(self, entry, variant, arm, run, instance):
        last_error = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            ws = Workspace(entry)
            try:
                return self._agent_run(entry, variant, arm, run, instance, ws, attempt)
            except MissingAnswer as exc:
                last_error = str(exc)
            finally:
                if not self.keep_workspaces:
                    ws.close()
        # Still missing after retries: every probe and store check fails.
        for probe in entry["probes"]:
            self.rows.append(self._row(entry, instance, arm, run, probe, FAIL, None, [], missing=True,
                                       reason="missing run after %d attempts: %s" % (MAX_ATTEMPTS, last_error)))
        if arm in MEMORY_ARMS:
            self.store_rows.append(dict(storechecks.row("run_finished", FAIL, "missing run"),
                                        fixture=entry["name"], instance=instance, arm=arm, run=run, missing=True))
        return None

    def _agent_run(self, entry, variant, arm, run, instance, ws, attempt):
        clock = entry["clock"]
        memory = None
        skip = None
        checks = []
        if arm in MEMORY_ARMS:
            missing = []
            try:
                self.memory_factory(None).require_arm_tools()
            except NeedsModule as exc:
                missing.append(exc.module)
            if arm == "memory_after":
                try:
                    self.curation.require()
                except NeedsModule as exc:
                    missing.insert(0, exc.module)
                    checks = storechecks.skipped_after(variant, exc.module)
            if missing:
                skip = skip_reason("; ".join(missing))
            metrics = None
            if not (arm == "memory_after" and checks):
                store = self.loader_factory(ws).load(variant)
                ws.advance(clock["probe"])
                memory = self.memory_factory(store)
                if arm == "memory_before":
                    checks = storechecks.before_curation(ws, variant, memory, clock["probe"], clock.get("probe_before"))
                else:
                    checks, metrics = storechecks.after_curation(ws, variant, self.curation)
                # A probe can ask about any record. Do not grade answers
                # drawn from a different store than the fixture describes.
                gaps = sorted({need for r in ws.records.values() for need in r.all_modules()})
                if not skip and gaps:
                    skip = skip_reason("faithful fixture load: " + "; ".join(gaps))
                self.notes.append({"fixture": entry["name"], "instance": instance, "arm": arm, "run": run,
                                   "load_gaps": {r: {"gaps": rec.gaps, "refused": rec.refused}
                                                 for r, rec in sorted(ws.records.items())}})
        else:
            ws.advance(clock["probe"])
        history = None
        if arm in HISTORY_ARMS:
            path = os.path.join(ws.fixture_dir, entry["baselines"]["transcript"])
            history = cf.transcript_turns(path, clock, entry["baselines"]["exclude_from_history"])
        rows = []
        for probe in entry["probes"]:
            key = "%s|%s|%s|%d" % (arm, instance, probe["id"], run)
            if skip:
                rows.append(self._row(entry, instance, arm, run, probe, SKIPPED, None, [], reason=skip))
                continue
            req = ProbeRequest(key, arm, instance, probe["id"], run, self.prompt(probe), clock["probe"],
                               self.context_for(arm, entry, ws, memory), self.tools_for(entry, probe), memory,
                               history=HistorySurface(history) if history else None)
            try:
                answer = self.driver.answer(req)
            except NotConfigured as exc:
                rows.append(self._row(entry, instance, arm, run, probe, SKIPPED, None, [], reason="skipped: %s" % exc))
                continue
            except MissingAnswer:
                raise
            except Exception as exc:  # noqa: BLE001  provider errors and timeouts: the run did not finish
                raise MissingAnswer("provider error on %s: %s: %s" % (key, type(exc).__name__, exc)) from exc
            status, outcome, grades = self.grade(entry, probe, answer, key)
            rows.append(self._row(entry, instance, arm, run, probe, status, outcome, grades, answer=answer,
                                  attempt=attempt))
        self.rows.extend(rows)
        for c in checks:
            self.store_rows.append(dict(c, fixture=entry["name"], instance=instance, arm=arm, run=run, missing=False))
        if arm == "memory_after":
            self.curation_rows.append({"fixture": entry["name"], "instance": instance, "run": run,
                                       "metrics": metrics if not skip else None})
        return rows

    def _row(self, entry, instance, arm, run, probe, status, outcome, grades, answer=None, missing=False,
             reason=None, attempt=1):
        return {
            "fixture": entry["name"], "report_group": entry["report_group"], "instance": instance, "arm": arm,
            "run": run, "probe": probe["id"], "kind": probe["kind"], "status": status, "outcome": outcome,
            "grades": grades, "missing": missing, "attempt": attempt, "reason": reason,
            "answer": None if answer is None else {"text": answer.text, "calls": answer.calls},
            "cost": None if answer is None else {"input_tokens": answer.input_tokens,
                                                 "output_tokens": answer.output_tokens,
                                                 "tool_calls": answer.tool_calls},
        }

    # ------------------------------------------------------------- fixtures

    def comparison_variant(self, entry):
        """The variant store-less arms are compared through: the stale_value
        variant, or the fixture's only variant (RULES.md section 2)."""
        for v in entry["variants"]:
            if v["kind"] == "stale_value":
                return v
        return entry["variants"][0]

    def run_fixture(self, entry):
        cmp_variant = self.comparison_variant(entry)
        for arm in FIXTURE_ARMS:
            if arm in BASELINE_ARMS:
                resolved, probe_rows = baseline_rows(entry, cmp_variant, arm, entry["clock"]["probe"])
                self.baselines.append({"fixture": entry["name"], "arm": arm, "resolved": resolved})
                for pr in probe_rows:
                    probe = next(p for p in entry["probes"] if p["id"] == pr["probe"])
                    self.rows.append(self._row(entry, entry["name"], arm, 1, probe, pr["status"], None, [],
                                               reason=pr["reason"]))
                continue
            for run in range(1, self.runs + 1):
                self.run_agent_arm(entry, cmp_variant, arm, run, entry["name"])
        for variant in entry["variants"]:
            instance = "%s:%s" % (entry["name"], variant["name"])
            for arm in MEMORY_ARMS:
                for run in range(1, self.runs + 1):
                    self.run_agent_arm(entry, variant, arm, run, instance)

    def run(self, only=None):
        if self.started:
            raise RuntimeError("this Harness has already run; build a fresh one for each run")
        self.started = True
        with harness_git_identity():
            for entry in self.manifest["fixtures"]:
                if only and entry["name"] not in only:
                    continue
                self.run_fixture(entry)
        return self.results()

    # ------------------------------------------------------------- results

    def results(self):
        aggregate = agg.aggregate(self.rows, self.store_rows, self.runs, self.curation_rows, self.manifest)
        verdicts = agg.verdicts(self.manifest, aggregate)
        results = {
            "format": "tendmemory-eval-results/1",
            "pins": self.pins(),
            "runs": self.rows,
            "store_checks": self.store_rows,
            "baselines": self.baselines,
            "load_gaps": self.notes,
            "aggregate": aggregate,
            "verdicts": verdicts,
            "history_pairs": agg.history_pairs(self.manifest, aggregate),
        }

        results["history_diagnostics"] = agg.history_diagnostics(results)
        return results

    def pins(self):
        try:
            commit = subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True, text=True,
                                    check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            commit = None
        scripted = isinstance(self.driver, ScriptedDriver) or isinstance(self.grader, ScriptedGrader)
        return {
            "harness_commit": commit,
            "model_under_test": self.driver.name,
            "adapter_version": "tendmemory %s (slice A kernel, public Store API)" % KERNEL_VERSION,
            "rule_grader": "%s %s" % (self.manifest["rule_grader"],
                                      file_digest(os.path.join(ROOT, self.manifest["rule_grader"]))),
            "text_grader": self.grader.name,
            "fixture_seed": "public fixtures, no held-out seed",
            "runs_per_agent_arm": self.runs,
            "mode": "offline-scripted" if scripted else "live",
            "valid_eval_result": False,
            "why_not_valid": ("recorded answers or grades replayed by a ScriptedDriver or ScriptedGrader; "
                              "this is a pipeline test" if scripted else "no held-out run"),
        }


def summary(results):
    lines = []
    count = {s: 0 for s in (PASS, FAIL, SKIPPED)}
    for r in results["runs"]:
        count[r["status"]] += 1
    sc = {s: 0 for s in (PASS, FAIL, SKIPPED)}
    for r in results["store_checks"]:
        sc[r["status"]] += 1
    lines.append("probe grades: %d pass, %d fail, %d skipped | store checks: %d pass, %d fail, %d skipped"
                 % (count[PASS], count[FAIL], count[SKIPPED], sc[PASS], sc[FAIL], sc[SKIPPED]))
    lines.append("history plus current sources vs history alone: %(wins)d wins, %(losses)d losses, "
                 "%(ties)d ties, %(skipped)d skipped, %(invalid)d invalid (fixture/probe pairs)"
                 % results["history_diagnostics"]["totals"])
    for v in results["verdicts"]:
        lines.append("verdict %-28s %-8s %s" % (v["instance"], v["status"], "; ".join(v["reasons"])[:160]))
    skips = sorted({r["reason"] for r in results["runs"] if r["status"] == SKIPPED and r["reason"]}
                   | {r["detail"] if r["status"] == SKIPPED and not r.get("needs") else "skipped: needs " + r["needs"]
                      for r in results["store_checks"] if r["status"] == SKIPPED})
    for s in skips:
        lines.append("  " + s[:200])
    if results["aggregate"]["invalid"]:
        lines.append("INVALID: " + "; ".join(results["aggregate"]["invalid"]))
    return "\n".join(lines)


def store_diagnostic(only=None):
    """Exercise the public before-curation checks once, separately from scoring."""
    from harness.kernel import PublicFixtureLoader, public_fixtures

    commit, entries = public_fixtures()
    working = load_manifest()
    if not isinstance(working, dict) or entries != working.get("fixtures"):
        raise ValueError("public fixtures differ from the committed manifest")
    if only and set(only) - {e["name"] for e in entries}:
        raise ValueError("unknown public fixture")
    checks, gaps = [], []
    with harness_git_identity():
        for entry in entries:
            if only and entry["name"] not in only:
                continue
            clock = entry["clock"]
            for variant in entry["variants"]:
                instance = entry["name"] + ":" + variant["name"]
                ws = Workspace(entry)
                try:
                    store = PublicFixtureLoader(ws).load(variant, expected_commit=commit)
                    ws.advance(clock["probe"])
                    rows = storechecks.before_curation(ws, variant, MemorySurface(store), clock["probe"],
                                                       clock.get("probe_before"))
                    checks.extend(dict(row, instance=instance) for row in rows)
                    gaps.extend({"instance": instance, "id": rec.id, "inbox": rec.inbox,
                                 "gaps": rec.gaps, "refused": rec.refused}
                                for rec in ws.records.values() if rec.gaps)
                finally:
                    ws.close()
    if not checks:
        raise ValueError("no public before-curation checks found")
    counts = {s: sum(r["status"] == s for r in checks) for s in (PASS, FAIL, SKIPPED)}
    return {"format": "tendmemory-public-store-diagnostic/1", "valid_eval_result": False,
            "fixture_commit": commit, "counts": counts, "checks": checks, "load_gaps": gaps}


def _store_only(args):
    import yaml

    from tendmemory.store import StoreError

    try:
        result = store_diagnostic(args.fixture)
        if args.out:
            with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(result, fh, indent=1, sort_keys=True)
                fh.write("\n")
    except (StoreError, ValueError, OSError, yaml.YAMLError) as exc:
        print("Store diagnostic refused: %s" % exc, file=sys.stderr)
        return 2
    print("Public store diagnostic only. No probe grades, curation or evaluation verdict.")
    for gap in result["load_gaps"]:
        print("Load gaps for %s %s: %s" % (gap["instance"], gap["id"], ", ".join(gap["gaps"])))
    for row in result["checks"]:
        if row["status"] != PASS:
            print("%s %s %s: %s" % (row["status"], row["instance"], row["check"], row["needs"] or row["detail"]))
    print("Before curation: %(pass)d passed, %(fail)d failed, %(skipped)d skipped" % result["counts"])
    return 1 if result["counts"][FAIL] or result["counts"][SKIPPED] else 0


def _scripted(args):
    answers = os.path.join(SCRIPTED, "answers.json") if args.answers is None else args.answers
    grades = os.path.join(SCRIPTED, "grades.json") if args.grades is None else args.grades
    return Harness(ScriptedDriver(answers), ScriptedGrader(grades), runs=RUNS if args.runs is None else args.runs)


def _history_only(args):
    harness = _scripted(args)
    fixtures = harness.manifest["fixtures"]
    if args.fixture and set(args.fixture) - {entry["name"] for entry in fixtures}:
        raise ValueError("unknown history fixture")
    for entry in fixtures:
        if args.fixture and entry["name"] not in args.fixture:
            continue
        for arm in HISTORY_ARMS:
            for run in range(1, harness.runs + 1):
                harness.run_agent_arm(entry, harness.comparison_variant(entry), arm, run, entry["name"])
    report = harness.results()["history_diagnostics"]
    report["runs_per_agent_arm"] = harness.runs
    report["missing_answers"] = sum(row["missing"] for row in harness.rows)
    _write_report(report, args.out)
    return int(bool(report["invalid"] or report["missing_answers"] or report["totals"]["skipped"]))


def _write_report(report, path):
    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if path:
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(encoded)
    else:
        print(encoded, end="")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--history-only", action="store_true",
                    help="replay just the two history arms and report paired outcomes without answer text")
    ap.add_argument("--history-evidence", action="store_true",
                    help="check transcript citations and current source changes without model grading")
    ap.add_argument("--store-only", action="store_true",
                    help="run public before-curation store checks once without grading answers")
    ap.add_argument("--answers", help="recorded answers for the ScriptedDriver")
    ap.add_argument("--grades", help="recorded grader outputs for the ScriptedGrader")
    ap.add_argument("--runs", type=int)
    ap.add_argument("--fixture", action="append", help="run only this fixture (repeatable)")
    ap.add_argument("--out", help="write the results JSON here")
    ap.add_argument("--held-out", metavar="SEED_FILE", help="a held-out run, from this seed file")
    ap.add_argument("--rules", default=None, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.held_out is not None:
        try:
            kw = {"rules_path": args.rules} if args.rules else {}
            require_held_out(args.held_out, **kw)
        except HeldOutRefused as exc:
            for p in exc.problems:
                print("REFUSED: %s" % p)
            return 2
        # The slots are filled and the seed matches. RULES.md section 7 then
        # needs the pinned grader to agree with every audit.text case, and a
        # held-out generator to build the fixtures. This lane has neither.
        print("REFUSED: the slots are pinned and the seed digest matches, but no pinned model grader is "
              "configured to pass the audit.text check (RULES.md section 7), and no held-out fixture "
              "generator exists in this repository")
        return 2
    if args.history_only:
        if args.store_only or args.history_evidence or args.rules or (args.runs is not None and args.runs < 1):
            ap.error("--history-only needs a positive run count and no other diagnostic mode")
        try:
            return _history_only(args)
        except (ValueError, OSError) as exc:
            print("History replay refused: %s" % exc, file=sys.stderr)
            return 2
    if args.history_evidence:
        if args.store_only or any(v is not None for v in (args.answers, args.grades, args.runs, args.rules,
                                                          args.fixture)):
            ap.error("--history-evidence accepts only --out")
        from harness.evidence import evidence_report

        try:
            report = evidence_report()
            _write_report(report, args.out)
        except (ValueError, OSError) as exc:
            print("REFUSED: %s" % exc, file=sys.stderr)
            return 2
        return int(bool(report["failures"]))
    if args.store_only:
        if any(v is not None for v in (args.answers, args.grades, args.runs, args.rules)):
            ap.error("--store-only accepts only --fixture and --out")
        return _store_only(args)
    results = _scripted(args).run(only=args.fixture)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(results, fh, indent=1, sort_keys=True)
            fh.write("\n")
    print(summary(results))
    print("mode: %s (valid eval result: %s)" % (results["pins"]["mode"], results["pins"]["valid_eval_result"]))
    return 1 if results["aggregate"]["invalid"] else 0


if __name__ == "__main__":
    sys.exit(main())
