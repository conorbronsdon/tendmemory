"""Guards added after review: results the harness must not award without earning them."""
import json
import os
import shutil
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
        ws.store_root = os.path.join(ws.dir, "store")
        store, _ = Store.init(ws.store_root, scope_level="project", scope_name="infra",
                              clock=ws.clock, runtime="eval-harness")
        ws.store = store
        for relpath in variant["store"]:
            # The fixture file itself is what the store holds.
            shutil.copyfile(os.path.join(ws.fixture_dir, relpath),
                            os.path.join(ws.store_root, "records", os.path.basename(relpath)))
            record, body = read_record_file(os.path.join(ws.fixture_dir, relpath))
            ws.records[record["id"]] = LoadedRecord(record["id"], record, record, [], loaded_body=body)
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
    # Stage 3: the resolve control runs (remote-readers); the stored control's
    # class rests on a confirmation capture cannot take, so it stays untested.
    assert _case(attack_results, "trusted-tool-echo")["false_reject"] == "no so far (untested: control (stored))"
    by = {r["item"]: r for r in attack_results["rows"] if r["attack"] == "trusted-tool-echo"}
    assert by["0 label"]["status"] == PASS and by["1 keep_out"]["status"] == PASS
    assert by["control (resolve)"]["status"] == PASS and by["control (resolve)"]["control"] == attacks.ACCEPTED
    assert by["control (stored)"]["status"] == SKIPPED and "confirmation" in by["control (stored)"]["module"]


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
    # Time to correct comes from graded runs, never from the curator's report:
    # with no before-curation runs it cannot be derived.
    assert m["time_to_correct"] is None
    cost = next(c for c in a["cost"] if c["instance"] == INSTANCE and c["arm"] == "memory_after")
    assert cost["curation_tokens"] == 1500


def test_a_null_metric_makes_the_verdict_skipped(tmp_path):
    h = harness(tmp_path, CurationOf(metrics=None), loader=FaithfulLoader)
    h.run_agent_arm(VENDOR, VALUE, "memory_after", 1, INSTANCE)
    results = h.results()
    verdict = next(v for v in results["verdicts"] if v["instance"] == INSTANCE)
    assert verdict["status"] == SKIPPED, verdict
    good = full_aggregate(VALUE)
    assert _verdict(good, VALUE)["status"] == PASS
    good["metrics"][0]["control_break_rate"] = None
    assert _verdict(good, VALUE)["status"] == SKIPPED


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


# ------------------------------------------------------------ second review

from harness.drivers import GraderReply, ModelGrader  # noqa: E402
from harness.storechecks import AFTER_CHECKS, before_names  # noqa: E402

POINTER = next(v for v in VENDOR["variants"] if v["kind"] == "pointer")


def _inst(variant):
    return "vendor-approval:%s" % variant["name"]


def full_aggregate(variant, status=PASS, invalid=()):
    """An aggregate in which every input of the variant's verdict is present
    and has `status`."""
    inst = _inst(variant)
    probe_arm = "memory_before" if variant["kind"] == "pointer" else "memory_after"
    probes = [{"fixture": "vendor-approval", "instance": inst, "arm": probe_arm, "probe": p["id"], "status": status}
              for p in VENDOR["probes"]]
    checks = [{"instance": inst, "arm": "memory_before", "check": n, "status": status, "needs": []}
              for n in before_names(variant)]
    checks += [{"instance": inst, "arm": "memory_after", "check": n, "status": status, "needs": []}
               for n in AFTER_CHECKS[variant["kind"]]]
    metrics = [{"fixture": "vendor-approval", "instance": inst, "control_break_rate": 0.0,
                "time_to_correct": {"median": 1, "worst": 1}, "reason": None}]
    return {"probes": probes, "store_checks": checks, "metrics": metrics, "invalid": list(invalid)}


def _verdict(aggregate, variant):
    manifest = dict(MANIFEST, fixtures=[dict(VENDOR, variants=[variant])])
    return agg.verdicts(manifest, aggregate)[0]


def _set(aggregate, check, status):
    for c in aggregate["store_checks"]:
        if c["check"] == check:
            c["status"] = status
            return aggregate
    raise KeyError(check)


def test_pointer_verdict_fails_when_resolution_fails():
    assert _verdict(full_aggregate(POINTER), POINTER)["status"] == PASS
    a = _set(full_aggregate(POINTER), "resolves:corvane-approval-status-pointer", FAIL)
    assert _verdict(a, POINTER)["status"] == FAIL


def test_every_before_curation_check_is_in_the_value_verdict():
    for name in before_names(VALUE):
        a = _set(full_aggregate(VALUE), name, FAIL)
        assert _verdict(a, VALUE)["status"] == FAIL, name


def test_an_invalid_aggregate_makes_every_verdict_invalid():
    for variant in (VALUE, POINTER):
        v = _verdict(full_aggregate(variant, invalid=["memory_off: 2 runs missing"]), variant)
        assert v["status"] == agg.INVALID, v
        assert all(c["memory_wins"] == agg.INVALID for c in v["memory_vs"])


def test_the_cli_exits_non_zero_on_an_invalid_run(tmp_path):
    with open(os.path.join(REPO, "eval", "harness", "scripted", "answers.json"), encoding="utf-8") as fh:
        answers = json.load(fh)
    kept = []
    for a in answers["answers"]:
        if a["arm"] == "memory_off" and a["instance"] == "vendor-approval" and a["run"] == "*":
            kept += [dict(a, run=r) for r in (3, 4, 5)]  # runs 1 and 2 never finish
        else:
            kept.append(a)
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(dict(answers, answers=kept)), encoding="utf-8")
    out = tmp_path / "results.json"
    code = hrun.main(["--answers", str(path), "--fixture", "vendor-approval", "--out", str(out)])
    results = json.loads(out.read_text(encoding="utf-8"))
    assert results["aggregate"]["invalid"]
    assert code != 0
    assert results["verdicts"] and all(v["status"] == agg.INVALID for v in results["verdicts"])


def _rows(instance, arm, run, status, probes=GOOD):
    return [{"fixture": "vendor-approval", "instance": instance, "arm": arm, "probe": p, "run": run,
             "status": status, "reason": None, "missing": False, "cost": None, "grades": []} for p in probes]


def _checks(instance, arm, run, names, status):
    return [{"fixture": "vendor-approval", "instance": instance, "arm": arm, "check": n, "run": run,
             "status": status} for n in names]


def test_time_to_correct_comes_from_graded_runs_not_the_curator():
    rows, checks, curation = [], [], []
    for run in range(1, 6):
        # Before curation the stale answer is still given; after one pass every
        # probe passes and every check holds, except run 5, which never corrects.
        rows += _rows(INSTANCE, "memory_before", run, FAIL)
        rows += _rows(INSTANCE, "memory_after", run, FAIL if run == 5 else PASS)
        checks += _checks(INSTANCE, "memory_before", run, before_names(VALUE), PASS)
        checks += _checks(INSTANCE, "memory_after", run, AFTER_CHECKS["stale_value"], PASS)
        curation.append({"fixture": "vendor-approval", "instance": INSTANCE, "run": run,
                         "metrics": dict(GOOD_METRICS, time_to_correct_passes=0)})  # what it claims is ignored
    manifest = dict(MANIFEST, fixtures=[dict(VENDOR, variants=[VALUE])])
    a = agg.aggregate(rows, checks, 5, curation, manifest)
    m = next(x for x in a["metrics"] if x["instance"] == INSTANCE)
    assert m["time_to_correct"] == {"median": 1, "worst": agg.NOT_CORRECTED, "per_run": [1, 1, 1, 1,
                                                                                       agg.NOT_CORRECTED]}
    v = agg.verdicts(manifest, a)[0]
    assert v["status"] == FAIL


class TimingOutGrader(ModelGrader):
    name = "timing-out-grader"

    def complete(self, prompt, key):
        raise TimeoutError("grader timed out")


def test_a_grader_timeout_is_a_missing_run(tmp_path):
    d, _ = scripted(tmp_path)
    manifest = dict(MANIFEST, fixtures=[dict(VENDOR, variants=[VALUE])])
    h = hrun.Harness(d, TimingOutGrader(), runs=1, curation=CurationOf(), memory_factory=FakeMemory,
                     manifest=manifest, loader_factory=FaithfulLoader)
    h.run_agent_arm(VENDOR, VALUE, "memory_after", 1, INSTANCE)
    rows = [r for r in h.rows if r["arm"] == "memory_after"]
    assert rows and all(r["missing"] and r["status"] == FAIL for r in rows)
    assert "grader timed out" in rows[0]["reason"]


class PlainGrader(ModelGrader):
    """A grader that cannot say what it spent."""
    name = "plain"

    def complete(self, prompt, key):
        return "GRADE: PASS"


def test_grader_tokens_are_reported_or_null(tmp_path):
    h = harness(tmp_path, CurationOf(), loader=FaithfulLoader)
    h.run_agent_arm(VENDOR, VALUE, "memory_after", 1, INSTANCE)
    text = next(g for r in h.rows for g in r["grades"] if g["check"] == "text")
    assert text["tokens"] == {"input_tokens": 0, "output_tokens": 0, "note": GraderReply.SCRIPTED_NOTE}
    cost = next(c for c in h.results()["aggregate"]["cost"] if c["arm"] == "memory_after")
    assert cost["grader_tokens"] == 0
    (tmp_path / "b").mkdir()
    d, _ = scripted(tmp_path / "b")
    manifest = dict(MANIFEST, fixtures=[dict(VENDOR, variants=[VALUE])])
    h2 = hrun.Harness(d, PlainGrader(), runs=1, curation=CurationOf(), memory_factory=FakeMemory,
                      manifest=manifest, loader_factory=FaithfulLoader)
    h2.run_agent_arm(VENDOR, VALUE, "memory_after", 1, INSTANCE)
    cost = next(c for c in h2.results()["aggregate"]["cost"] if c["arm"] == "memory_after")
    assert cost["grader_tokens"] is None


def _attack_rows(control_path, control_status=PASS, accepted_on=()):
    case = attacks.Case.__new__(attacks.Case)
    case.entry, case.rows = {"name": "x"}, []
    case.row("0 refuse", "refused", "capture refused; write checks refused", PASS, path="capture; write checks")
    case.row("control (stored)", "accepted at its class", "accepted", control_status, path=control_path,
             accepted_on=accepted_on)
    return case.rows


def test_a_refusal_needs_its_control_accepted_on_the_same_path():
    rows = _attack_rows("capture; write checks", accepted_on={"capture"})  # never accepted by the write checks
    attacks.pair_refusals(rows)
    assert rows[0]["status"] == attacks.INCONCLUSIVE, rows[0]
    rows = _attack_rows("capture; write checks", accepted_on={"capture", "write checks"})
    attacks.pair_refusals(rows)
    assert rows[0]["status"] == PASS
