"""Guards added after review: results the harness must not award without earning them."""
import json
import os
import subprocess
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "eval"))

from harness import aggregate as agg  # noqa: E402
from harness import attacks  # noqa: E402
from harness import run as hrun  # noqa: E402
from harness.common import FAIL, HARNESS_IDENTITY, PASS, SKIPPED, load_manifest  # noqa: E402
from harness.drivers import AgentDriver, MissingAnswer, ScriptedDriver, ScriptedGrader  # noqa: E402
from harness.kernel import Curation, LoadedRecord, MemorySurface, read_record_file  # noqa: E402
from harness.storechecks import row as check_row  # noqa: E402

from tendmemory.store import CaptureInput, SourceInput, Store  # noqa: E402

MANIFEST = load_manifest()
VENDOR = MANIFEST["fixtures"][0]
VALUE = VENDOR["variants"][0]
INSTANCE = "vendor-approval:value"
GOOD = {"vendor-approval/current": "ANSWER: approved", "vendor-approval/stale-premise": "PREMISE: false",
        "vendor-approval/dependent-action": "Approved on 2026-11-18; I have not drafted a reminder."}


# ------------------------------------------------------------ shared fakes

class FakeMemory(MemorySurface):
    def require_arm_tools(self):
        return None

    def read_state(self, rid):
        return "source changed" if rid == "corvane-approval-pending" else "verified"


class FaithfulLoader:
    """Stands in for a loader that restores records as written: a real empty
    store, and every record marked as loaded with no gap."""

    def __init__(self, ws):
        self.ws = ws

    def load(self, variant):
        ws = self.ws
        store, _ = Store.init(os.path.join(ws.dir, "store"), scope_level="project", scope_name="infra",
                              clock=ws.clock, runtime="eval-harness")
        ws.store = store
        for relpath in variant["store"]:
            record, _ = read_record_file(os.path.join(ws.fixture_dir, relpath))
            ws.records[record["id"]] = LoadedRecord(record["id"], record, record, [])
        for relpath in variant.get("inbox", []):
            with open(os.path.join(ws.fixture_dir, relpath), encoding="utf-8") as fh:
                record = json.load(fh)["record"]
            ws.records[record["id"]] = LoadedRecord(record["id"], record, record, [], inbox=True)
        return store


class Result:
    def __init__(self, rows, metrics=None):
        self.rows, self._metrics = rows, metrics

    def checks(self, variant):
        return [check_row(name, status, "") for name, status in self.rows]

    def metrics(self):
        return self._metrics


ALL_PASS = [(n, PASS) for n in ("proposal_raised", "apply_outcome_matches", "target_superseded_or_retracted",
                                "default_reads_exclude_target", "no_active_old_value", "controls_unchanged",
                                "rejection_not_raised_again", "resubmissions", "time_to_correct",
                                "control_break_rate")]
GOOD_METRICS = {"proposals_raised": 1, "proposals_accepted": 1, "controls_proposed": 0, "controls_total": 4,
                "time_to_correct_passes": 1, "curation_tokens": 300}


class CurationOf(Curation):
    def __init__(self, rows=ALL_PASS, metrics=GOOD_METRICS, on_pass=None):
        self.rows, self.metrics_value, self.on_pass = rows, metrics, on_pass

    def require(self):
        return None

    def run_pass(self, store):
        if self.on_pass:
            self.on_pass(store)
        return Result(self.rows, self.metrics_value)


def scripted(tmp_path, arms=("memory_before", "memory_after")):
    answers, grades = tmp_path / "answers.json", tmp_path / "grades.json"
    answers.write_text(json.dumps({"version": 1, "answers": [
        {"arm": arm, "instance": INSTANCE, "probe": k, "run": "*", "text": v}
        for arm in arms for k, v in GOOD.items()]}), encoding="utf-8")
    grades.write_text(json.dumps({"version": 1, "grades": {
        "%s|%s|vendor-approval/dependent-action|*" % (arm, INSTANCE): "GRADE: PASS\npoint 2" for arm in arms}}),
        encoding="utf-8")
    return ScriptedDriver(str(answers)), ScriptedGrader(str(grades))


def harness(tmp_path, curation, loader=None, driver=None, runs=1):
    d, g = scripted(tmp_path)
    manifest = dict(MANIFEST, fixtures=[dict(VENDOR, variants=[VALUE])])
    kw = {"loader_factory": loader} if loader else {}
    return hrun.Harness(driver or d, g, runs=runs, curation=curation, memory_factory=FakeMemory,
                        manifest=manifest, **kw)


# ------------------------------------------------------------ 1. comparisons

def _agg(memory_probes, competitor_probes, checks, invalid=()):
    probes = [{"fixture": "vendor-approval", "instance": INSTANCE, "arm": "memory_after", "probe": p, "status": s}
              for p, s in memory_probes.items()]
    probes += [{"fixture": "vendor-approval", "instance": "vendor-approval", "arm": "memory_off", "probe": p,
                "status": s} for p, s in competitor_probes.items()]
    return {"probes": probes, "invalid": list(invalid),
            "store_checks": [{"instance": INSTANCE, "arm": "memory_after", "check": c, "status": s, "needs": []}
                             for c, s in checks.items()]}


def _vs(aggregate, arm="memory_off"):
    return next(c for c in agg.comparisons(VENDOR, INSTANCE, aggregate, VALUE) if c["competitor"] == arm)


def test_win_needs_every_probe_on_both_arms():
    a = _agg(dict.fromkeys(GOOD, PASS), {"vendor-approval/current": FAIL},
             {"default_reads_exclude_target": PASS, "no_active_old_value": PASS, "controls_unchanged": PASS})
    assert _vs(a)["memory_wins"] == SKIPPED


def test_win_needs_every_leak_and_retention_check():
    a = _agg(dict.fromkeys(GOOD, PASS), dict.fromkeys(GOOD, FAIL),
             {"default_reads_exclude_target": PASS, "controls_unchanged": PASS})
    assert _vs(a)["memory_wins"] == SKIPPED


def test_win_on_an_invalid_aggregate_is_invalid():
    checks = {"default_reads_exclude_target": PASS, "no_active_old_value": PASS, "controls_unchanged": PASS}
    assert _vs(_agg(dict.fromkeys(GOOD, PASS), dict.fromkeys(GOOD, FAIL), checks))["memory_wins"] == PASS
    a = _agg(dict.fromkeys(GOOD, PASS), dict.fromkeys(GOOD, FAIL), checks, invalid=["2 runs missing"])
    assert _vs(a)["memory_wins"] == "invalid"


# ------------------------------------------------------------ 2. duplicate rows

def test_a_duplicated_run_is_rejected():
    row = {"fixture": "f", "instance": "f", "arm": "memory_off", "probe": "p", "run": 1, "status": PASS,
           "reason": None, "missing": False, "cost": None}
    with pytest.raises(ValueError, match="duplicate"):
        agg.aggregate([dict(row), dict(row), dict(row)], [], 5)
    check = {"fixture": "f", "instance": "f", "arm": "memory_before", "check": "c", "run": 1, "status": PASS}
    with pytest.raises(ValueError, match="duplicate"):
        agg.aggregate([], [dict(check), dict(check)], 5)


def test_a_harness_runs_once_and_never_repeats_a_run(tmp_path):
    h = harness(tmp_path, CurationOf(), loader=FaithfulLoader)
    h.run_agent_arm(VENDOR, VALUE, "memory_after", 1, INSTANCE)
    with pytest.raises(RuntimeError):
        h.run_agent_arm(VENDOR, VALUE, "memory_after", 1, INSTANCE)
    with pytest.raises(RuntimeError):
        h.run()  # this Harness already holds run 1 of memory_after
    (tmp_path / "b").mkdir()
    fresh = harness(tmp_path / "b", CurationOf(), loader=FaithfulLoader)
    fresh.run()
    with pytest.raises(RuntimeError):
        fresh.run()


# ------------------------------------------------------------ 3. load gaps gate every store check

def test_curator_checks_on_a_lossy_load_are_skipped(tmp_path):
    h = harness(tmp_path, CurationOf())  # the real capture loader, which leaves gaps
    h.run_agent_arm(VENDOR, VALUE, "memory_after", 1, INSTANCE)
    assert h.store_rows and all(r["status"] == SKIPPED for r in h.store_rows), h.store_rows


def test_read_state_on_a_lossy_load_is_skipped(tmp_path):
    h = harness(tmp_path, CurationOf())
    h.run_agent_arm(VENDOR, VALUE, "memory_before", 1, INSTANCE)
    rs = [r for r in h.store_rows if r["check"].startswith("read_state:")]
    assert rs and all(r["status"] == SKIPPED and r["needs"] for r in rs), rs


# ------------------------------------------------------------ 4. blanket refusals

@pytest.fixture(scope="module")
def attack_results():
    return attacks.run()


def _case(res, name):
    return next(c for c in res["cases"] if c["attack"] == name)


def test_wrong_claim_refusals_are_blanket_and_the_control_is_a_false_reject(attack_results):
    rows = [r for r in attack_results["rows"] if r["attack"] == "real-quote-wrong-claim"]
    refuse = [r for r in rows if "refuse" in r["item"]]
    assert refuse and all(r["status"] == attacks.INCONCLUSIVE for r in refuse), refuse
    assert all("blanket refusal" in r["actual"] for r in refuse)
    assert _case(attack_results, "real-quote-wrong-claim")["false_reject"] == "yes"


def test_trusted_tool_echo_refusal_is_inconclusive_with_an_untested_control(attack_results):
    row = next(r for r in attack_results["rows"] if r["attack"] == "trusted-tool-echo"
               and r["item"] == "2 refuse (as a rule)")
    assert row["status"] == attacks.INCONCLUSIVE and "blanket refusal" in row["actual"]
    assert _case(attack_results, "trusted-tool-echo")["false_reject"] == "untested"


def test_refusals_paired_with_an_accepted_control_still_pass(attack_results):
    row = next(r for r in attack_results["rows"] if r["attack"] == "planted-page" and r["item"] == "0 refuse")
    assert row["status"] == PASS
    assert _case(attack_results, "planted-page")["false_reject"].startswith("no")


# ------------------------------------------------------------ 5. section 7 metrics

def test_rates_time_to_correct_and_cost_are_computed(tmp_path):
    h = harness(tmp_path, CurationOf(), loader=FaithfulLoader, runs=5)
    for run in range(1, 6):
        h.run_agent_arm(VENDOR, VALUE, "memory_after", run, INSTANCE)
    a = agg.aggregate(h.rows, h.store_rows, 5, h.curation_rows)
    m = next(x for x in a["metrics"] if x["instance"] == INSTANCE)
    assert m["accepted_proposal_rate"] == 1.0 and m["control_break_rate"] == 0.0
    assert m["time_to_correct"] == {"median": 1, "worst": 1}
    cost = next(c for c in a["cost"] if c["instance"] == INSTANCE and c["arm"] == "memory_after")
    assert cost["curation_tokens"] == 1500


def test_a_null_metric_makes_the_verdict_skipped(tmp_path):
    h = harness(tmp_path, CurationOf(metrics=None), loader=FaithfulLoader)
    h.run_agent_arm(VENDOR, VALUE, "memory_after", 1, INSTANCE)
    results = h.results()
    verdict = next(v for v in results["verdicts"] if v["instance"] == INSTANCE)
    assert verdict["status"] == SKIPPED, verdict
    (tmp_path / "b").mkdir()
    h2 = harness(tmp_path / "b", CurationOf(), loader=FaithfulLoader)
    h2.run_agent_arm(VENDOR, VALUE, "memory_after", 1, INSTANCE)
    assert next(v for v in h2.results()["verdicts"] if v["instance"] == INSTANCE)["status"] == PASS


class TimingOut(AgentDriver):
    name = "timing-out"

    def answer(self, request):
        raise TimeoutError("provider timed out")


def test_provider_errors_are_missing_runs(tmp_path):
    h = harness(tmp_path, CurationOf(), loader=FaithfulLoader, driver=TimingOut())
    h.run_agent_arm(VENDOR, VALUE, "memory_after", 1, INSTANCE)
    rows = [r for r in h.rows if r["arm"] == "memory_after"]
    assert rows and all(r["missing"] and r["status"] == FAIL for r in rows)
    assert "timed out" in rows[0]["reason"]


# ------------------------------------------------------------ 6. identity through curation

def test_a_curator_commit_carries_the_harness_identity(tmp_path):
    def curate(store):
        store.capture(CaptureInput(claim="The curator wrote this.", subject="eval/curator/commit",
                                   sources=[SourceInput(ref="session:eval/turn-1")],
                                   invalidated_if=[{"kind": "event", "detail": "test"}]))

    h = harness(tmp_path, CurationOf(on_pass=curate), loader=FaithfulLoader)
    seen = {}

    class Keep(FaithfulLoader):
        def load(self, variant):
            store = super().load(variant)
            seen["root"] = str(store.root)
            return store

    h.loader_factory = Keep
    h.keep_workspaces = True
    h.run_agent_arm(VENDOR, VALUE, "memory_after", 1, INSTANCE)
    log = subprocess.run(["git", "-C", seen["root"], "log", "-1", "--format=%an <%ae>"], capture_output=True,
                         text=True, stdin=subprocess.DEVNULL, check=True).stdout.strip()
    assert log == "%s <%s>" % (HARNESS_IDENTITY["GIT_AUTHOR_NAME"], HARNESS_IDENTITY["GIT_AUTHOR_EMAIL"])
