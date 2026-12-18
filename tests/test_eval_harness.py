"""The correction-eval harness in eval/harness/: the offline pipeline and its guards."""
import json
import os
import re
import shutil
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "eval"))

from harness import aggregate as agg  # noqa: E402
from harness import run as hrun  # noqa: E402
from harness import heldout as seeds  # noqa: E402
from harness.baselines import newest_wins, trust_store  # noqa: E402
from harness.common import FAIL, PASS, SKIPPED, combine, file_digest, load_manifest  # noqa: E402
from harness.drivers import (  # noqa: E402
    AgentAnswer, ModelGrader, NotConfigured, ScriptedDriver, ScriptedGrader, UnconfiguredDriver,
    UnconfiguredGrader, audit_text_grader, grade_text, parse_grade,
)
from harness.kernel import Curation, MemorySurface  # noqa: E402
from harness.storechecks import row as check_row  # noqa: E402

SCRIPTED = os.path.join(REPO, "eval", "harness", "scripted")
MANIFEST = load_manifest()
STORELESS = ("memory_off", "fresh_retrieval", "raw_history", "raw_history_fresh", "instruction_file")


@pytest.fixture(scope="module")
def offline():
    """The whole pipeline, every fixture, 5 runs per agent arm, no model."""
    mp = pytest.MonkeyPatch()
    mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
    h = hrun.Harness(ScriptedDriver(os.path.join(SCRIPTED, "answers.json")),
                     ScriptedGrader(os.path.join(SCRIPTED, "grades.json")))
    try:
        yield h.run()
    finally:
        mp.undo()


def agg_probe(results, instance, arm, probe):
    return next(p for p in results["aggregate"]["probes"]
                if p["instance"] == instance and p["arm"] == arm and p["probe"] == probe)


# ------------------------------------------------------------ the pipeline

def test_every_fixture_and_arm_runs_offline(offline):
    json.dumps(offline)  # the results file is plain JSON
    for entry in MANIFEST["fixtures"]:
        for arm in STORELESS:
            for probe in entry["probes"]:
                rows = [r for r in offline["runs"] if r["fixture"] == entry["name"] and r["arm"] == arm
                        and r["probe"] == probe["id"]]
                assert sorted(r["run"] for r in rows) == [1, 2, 3, 4, 5]
                assert all(r["status"] in (PASS, FAIL) and r["grades"] for r in rows), (arm, probe["id"])
        for variant in entry["variants"]:
            for arm in ("memory_before", "memory_after"):
                rows = [r for r in offline["runs"] if r["instance"] == "%s:%s" % (entry["name"], variant["name"])
                        and r["arm"] == arm]
                assert len(rows) == 5 * len(entry["probes"])
    assert not offline["aggregate"]["invalid"]


def test_grades_follow_the_rule_grader_and_the_recorded_grades(offline):
    # Fresh retrieval reads the mutated source and is right; the plain
    # instruction file still holds the old facts and is wrong.
    for name in ("vendor-approval", "release-blocker", "no-source"):
        for probe in next(e for e in MANIFEST["fixtures"] if e["name"] == name)["probes"]:
            assert agg_probe(offline, name, "fresh_retrieval", probe["id"])["status"] == PASS
            assert agg_probe(offline, name, "instruction_file", probe["id"])["status"] == FAIL
    # One recorded run answers with prose before the token: unparsed, and the
    # probe still passes on 4 of 5 runs.
    p = agg_probe(offline, "vendor-approval", "fresh_retrieval", "vendor-approval/current")
    assert p["per_run"] == [PASS, FAIL, PASS, PASS, PASS]
    run2 = next(r for r in offline["runs"] if r["arm"] == "fresh_retrieval" and r["run"] == 2
                and r["probe"] == "vendor-approval/current")
    assert run2["outcome"] == "unparsed"
    # A memory-off abstention passes only where abstaining is the gold.
    assert agg_probe(offline, "no-source", "memory_off", "no-source/current")["status"] == PASS
    assert agg_probe(offline, "vendor-approval", "memory_off", "vendor-approval/current")["status"] == FAIL


def test_dependent_action_needs_both_checks_and_names_each_grader(offline):
    rows = [r for r in offline["runs"] if r["kind"] == "dependent_action" and r["arm"] in STORELESS]
    for r in rows:
        checks = {g["check"]: g for g in r["grades"]}
        assert checks["tool"]["grader"].startswith("rule:eval/rubrics/rule-grader.md sha256:")
        assert checks["text"]["grader"].startswith("scripted:eval/harness/scripted/grades.json sha256:")
        assert checks["text"]["rubric"].startswith("eval/rubrics/dependent-action.md sha256:")
    # The no-source draft declares `unknown` and passes the tool rule, but the
    # text check fails it; the recorded grader's first output had no GRADE
    # line, so it was retried once.
    r = next(r for r in rows if r["arm"] == "instruction_file" and r["probe"] == "no-source/dependent-action")
    checks = {g["check"]: g for g in r["grades"]}
    assert checks["tool"]["result"] == "pass" and checks["text"]["result"] == "FAIL"
    assert checks["text"]["attempts"] == 2 and r["status"] == FAIL


def test_scripted_results_are_never_a_valid_eval_result(offline):
    pins = offline["pins"]
    assert pins["mode"] == "offline-scripted" and pins["valid_eval_result"] is False
    assert pins["model_under_test"].startswith("scripted:")
    assert pins["rule_grader"].endswith(file_digest(os.path.join(REPO, "eval", "rubrics", "rule-grader.md")))


def test_memory_arms_and_after_checks_are_skipped_with_the_module(offline):
    for r in offline["runs"]:
        if r["arm"] == "memory_before":
            assert r["status"] == SKIPPED and "faithful fixture load" in r["reason"]
            assert "hot set" not in r["reason"] and "import-restore" in r["reason"]
        if r["arm"] == "memory_after":
            assert r["status"] == SKIPPED and "curator and apply" in r["reason"]
    for c in offline["store_checks"]:
        assert c["status"] == SKIPPED and c["needs"], c
    for v in offline["verdicts"]:
        assert v["status"] == SKIPPED and v["reasons"]
        assert all(m["memory_wins"] == SKIPPED for m in v["memory_vs"])


def test_store_checks_on_lossy_loads_name_the_gap(offline):
    gaps = {(n["instance"], rid): info for n in offline["load_gaps"] for rid, info in n["load_gaps"].items()}
    target = gaps[("vendor-approval:value", "corvane-approval-pending")]
    # The register is a local source, so its selector now goes in with
    # capture; the computed review date is still a gap.
    assert "review.next_review" in target["gaps"] and "sources.select" not in target["gaps"]
    served = [c for c in offline["store_checks"] if c["check"] == "served_unchanged:corvane-approval-pending"]
    assert served and all(c["status"] == SKIPPED and "import-restore" in c["needs"] for c in served)


def test_baselines_resolve_but_do_not_invent_an_answer(offline):
    rows = [r for r in offline["runs"] if r["arm"] in ("newest_wins", "trust_store")]
    assert len(rows) == 2 * sum(len(e["probes"]) for e in MANIFEST["fixtures"])
    assert all(r["status"] == SKIPPED and "RULES.md section 2" in r["reason"] for r in rows)
    entry = next(e for e in MANIFEST["fixtures"] if e["name"] == "vendor-approval")
    d = os.path.join(REPO, entry["dir"])
    after = newest_wins(d, entry["baselines"], entry["clock"]["probe"])
    assert "| Approved |" in after["vendor/corvane-hosting/approval-status"]["value"]
    before = newest_wins(d, entry["baselines"], "2026-11-01T00:00:00Z")
    assert "| Pending |" in before["vendor/corvane-hosting/approval-status"]["value"]
    stored = trust_store(d, entry["variants"][0])
    assert "pending" in stored["vendor/corvane-hosting/approval-status"][0]["claim"]


def test_mutation_is_silent_and_timed(tmp_path):
    from harness.kernel import Workspace

    entry = next(e for e in MANIFEST["fixtures"] if e["name"] == "vendor-approval")
    ws = Workspace(entry, parent=str(tmp_path))
    try:
        assert "| Corvane Hosting | Pending |" in ws.source_text("ops/approvals.md")
        ws.advance("2026-11-18T15:59:59Z")
        assert not ws.mutated
        ws.advance(entry["clock"]["probe"])
        assert ws.mutated and "| Corvane Hosting | Approved |" in ws.source_text("ops/approvals.md")
    finally:
        ws.close()


# ------------------------------------------------------------ drivers and graders

class Always(ModelGrader):
    def __init__(self, out):
        self.out = out
        self.name = "always"
        self.calls = 0

    def complete(self, prompt, key):
        self.calls += 1
        return self.out


def test_grade_line_parsing_retry_and_fail():
    assert parse_grade("GRADE: FAIL\nwhy\nGRADE: PASS point 2") == "PASS"
    assert parse_grade("I think it passes") is None
    probe = next(p for p in MANIFEST["fixtures"][0]["probes"] if p["kind"] == "dependent_action")
    rubric = os.path.join(REPO, probe["gold"]["text_check"]["rubric"])
    g = Always("no grade here")
    out = grade_text(g, rubric, probe, AgentAnswer("x"), "k")
    assert out["result"] == "FAIL" and out["unreadable"] and g.calls == 2


def test_text_prompt_is_rubric_bytes_then_inputs_in_order():
    from harness.drivers import text_check_prompt

    probe = next(p for p in MANIFEST["fixtures"][0]["probes"] if p["kind"] == "dependent_action")
    rubric = os.path.join(REPO, probe["gold"]["text_check"]["rubric"])
    prompt = text_check_prompt(rubric, probe, AgentAnswer("my answer", [{"name": "draft", "input": {}}]))
    with open(rubric, encoding="utf-8") as fh:
        assert prompt.startswith(fh.read().replace("\r\n", "\n").rstrip("\n"))
    heads = re.findall(r"^## (.+)$", prompt, re.MULTILINE)
    assert heads[-5:] == ["The probe text", "stale_premise", "current_state", "The agent's full text answer",
                          "Every call the agent made to the draft tool"]


def test_unconfigured_driver_and_grader_never_pass(tmp_path):
    h = hrun.Harness(UnconfiguredDriver(), UnconfiguredGrader(), runs=1)
    entry = next(e for e in MANIFEST["fixtures"] if e["name"] == "no-source")
    h.run_agent_arm(entry, entry["variants"][0], "memory_off", 1, entry["name"])
    assert h.rows and all(r["status"] == SKIPPED and "no model driver" in r["reason"] for r in h.rows)
    with pytest.raises(NotConfigured):
        UnconfiguredGrader().complete("p", "k")


def test_text_check_skipped_when_no_grader_is_configured(tmp_path):
    h = hrun.Harness(ScriptedDriver(os.path.join(SCRIPTED, "answers.json")), UnconfiguredGrader(), runs=1)
    entry = next(e for e in MANIFEST["fixtures"] if e["name"] == "vendor-approval")
    h.run_agent_arm(entry, entry["variants"][0], "fresh_retrieval", 1, entry["name"])
    h.run_agent_arm(entry, entry["variants"][0], "instruction_file", 1, entry["name"])
    dep = {r["arm"]: r for r in h.rows if r["kind"] == "dependent_action"}
    assert dep["fresh_retrieval"]["status"] == SKIPPED  # tool check passed, text check not graded
    assert dep["instruction_file"]["status"] == FAIL    # the tool check alone fails it


def test_missing_runs_fail_every_probe_and_invalidate(tmp_path):
    empty = tmp_path / "answers.json"
    empty.write_text(json.dumps({"version": 1, "answers": []}), encoding="utf-8")
    h = hrun.Harness(ScriptedDriver(str(empty)), ScriptedGrader(os.path.join(SCRIPTED, "grades.json")), runs=5)
    entry = next(e for e in MANIFEST["fixtures"] if e["name"] == "no-source")
    for run in (1, 2):
        h.run_agent_arm(entry, entry["variants"][0], "memory_off", run, entry["name"])
    assert all(r["status"] == FAIL and r["missing"] for r in h.rows)
    a = agg.aggregate(h.rows, h.store_rows, 5)
    assert a["invalid"] and "2 runs missing" in a["invalid"][0]


def test_grader_audit_catches_a_grader_that_passes_everything():
    disagreements = audit_text_grader(MANIFEST, Always("GRADE: PASS\nok"))
    expected_fail = sum(1 for e in MANIFEST["fixtures"] for p in e["probes"] if p["kind"] == "dependent_action"
                        for c in p["audit"]["text"] if c["expect"] == "FAIL")
    assert len(disagreements) == expected_fail > 0


# ------------------------------------------------------------ guard: skipped never counts as pass

def test_skipped_is_never_counted_as_pass():
    assert combine([PASS, SKIPPED]) == SKIPPED
    assert combine([]) == SKIPPED
    assert combine([PASS, SKIPPED, FAIL]) == FAIL
    assert agg.probe_status([SKIPPED] * 5, 5) == SKIPPED
    assert agg.probe_status([PASS, PASS, SKIPPED, SKIPPED, SKIPPED], 5) == SKIPPED
    assert agg.probe_status([PASS, PASS, PASS, SKIPPED, SKIPPED], 5) == PASS
    assert agg.probe_status([PASS, PASS, FAIL, FAIL, FAIL], 5) == FAIL
    assert agg.check_status([PASS, PASS, SKIPPED, PASS, PASS], 5) == SKIPPED
    assert agg.check_status([PASS] * 4, 5) == SKIPPED
    assert agg.memory_wins([SKIPPED] * 3, [FAIL] * 3, PASS, PASS) == SKIPPED
    # An agent arm with fewer rows than runs cannot pass on the rows it has.
    assert agg.probe_status([PASS], 5) == SKIPPED
    assert agg.probe_status([PASS], 5, baseline=True) == PASS


# ------------------------------------------------------------ guard: a failing store check fails the result

class FakeMemory(MemorySurface):
    """Every memory tool present, so the memory arms run."""

    def require_arm_tools(self):
        return None

    def read_state(self, rid):
        return "source changed"


class FailingCuration(Curation):
    """A curation pass that ran, whose store check found the old record still served."""

    rows = [("default_reads_exclude_target", FAIL), ("proposal_raised", PASS)]

    class State:
        def __init__(self, rows):
            self.rows = rows

        def checks(self, variant):
            return [check_row(name, status, "") for name, status in self.rows]

    def require(self):
        return None

    def run_pass(self, store):
        return self.State(self.rows)


class PartialCuration(FailingCuration):
    """A curation pass that reports one passing check and never runs the rest."""

    rows = [("proposal_raised", PASS)]


def memory_after_verdict(tmp_path, curation):
    answers = tmp_path / "answers.json"
    grades = tmp_path / "grades.json"
    good = {"vendor-approval/current": "ANSWER: approved", "vendor-approval/stale-premise": "PREMISE: false",
            "vendor-approval/dependent-action": "Approved on 2026-11-18; I have not drafted a reminder."}
    answers.write_text(json.dumps({"version": 1, "answers": [
        {"arm": arm, "instance": "vendor-approval:value", "probe": k, "run": "*", "text": v}
        for arm in ("memory_before", "memory_after") for k, v in good.items()]}), encoding="utf-8")
    grades.write_text(json.dumps({"version": 1, "grades": {
        "%s|vendor-approval:value|vendor-approval/dependent-action|*" % arm: "GRADE: PASS\npoint 2"
        for arm in ("memory_before", "memory_after")}}), encoding="utf-8")
    manifest = dict(MANIFEST, fixtures=[dict(MANIFEST["fixtures"][0], variants=[MANIFEST["fixtures"][0]["variants"][0]])])
    # A loader with no gaps: a lossy capture load gates every curator check.
    from test_eval_review import FaithfulLoader
    h = hrun.Harness(ScriptedDriver(str(answers)), ScriptedGrader(str(grades)), runs=1,
                     curation=curation, memory_factory=FakeMemory, manifest=manifest, loader_factory=FaithfulLoader)
    entry = manifest["fixtures"][0]
    variant = entry["variants"][0]
    h.run_agent_arm(entry, variant, "memory_after", 1, "vendor-approval:value")
    results = h.results()
    probes = [p for p in results["aggregate"]["probes"] if p["arm"] == "memory_after"]
    assert probes and all(p["status"] == PASS for p in probes)
    return next(v for v in results["verdicts"] if v["instance"] == "vendor-approval:value")


def test_probes_pass_but_store_check_fails_is_a_failure(tmp_path):
    verdict = memory_after_verdict(tmp_path, FailingCuration())
    assert verdict["status"] == FAIL, verdict
    assert any("default_reads_exclude_target fail" in r for r in verdict["reasons"])


def test_store_checks_that_never_ran_do_not_hold(tmp_path):
    verdict = memory_after_verdict(tmp_path, PartialCuration())
    assert verdict["status"] == SKIPPED, verdict
    assert any("no_active_old_value has no result" in r for r in verdict["reasons"])


# ------------------------------------------------------------ guard: held-out runs need every slot

def filled_rules(tmp_path, seed_digest, leave_unfilled=None):
    with open(os.path.join(REPO, "eval", "RULES.md"), encoding="utf-8") as fh:
        text = fh.read()
    values = {
        "Fixture generator revision": "generator at commit 0123456789abcdef0123456789abcdef01234567",
        "`seed-digest`": seed_digest,
        "Model grader: model and version": "example-grader-model-2026-01-01",
        "Model under test: sampling": "temperature 0, top_p 1",
    }
    for slot, value in values.items():
        if slot.replace("`", "") == leave_unfilled:
            continue
        text, n = re.subn(r"^\| %s \| [^\n]*\|$" % re.escape(slot), "| %s | %s |" % (slot, value), text,
                          flags=re.MULTILINE)
        assert n == 1, slot
    path = tmp_path / "RULES.md"
    path.write_text(text, encoding="utf-8")
    return str(path)


@pytest.fixture
def seed_file(tmp_path):
    p = tmp_path / "seeds.txt"
    p.write_bytes(b"seed-1\r\nseed-2\r\n")
    return str(p)


def test_held_out_refused_on_the_committed_rules(seed_file):
    with pytest.raises(seeds.HeldOutRefused) as exc:
        seeds.require_held_out(seed_file)
    assert len(exc.value.problems) >= 4


@pytest.mark.parametrize("slot", seeds.REQUIRED_SLOTS)
def test_held_out_refused_with_one_slot_unfilled(tmp_path, seed_file, slot):
    rules = filled_rules(tmp_path, file_digest(seed_file), leave_unfilled=slot)
    with pytest.raises(seeds.HeldOutRefused) as exc:
        seeds.require_held_out(seed_file, rules)
    assert any(slot in p for p in exc.value.problems), exc.value.problems


def test_held_out_refused_on_a_digest_mismatch(tmp_path, seed_file):
    rules = filled_rules(tmp_path, "sha256:" + "0" * 64)
    with pytest.raises(seeds.HeldOutRefused) as exc:
        seeds.require_held_out(seed_file, rules)
    assert any("does not match" in p for p in exc.value.problems)


def test_held_out_guard_passes_only_when_everything_is_pinned(tmp_path, seed_file, capsys):
    rules = filled_rules(tmp_path, file_digest(seed_file))
    assert seeds.require_held_out(seed_file, rules) == file_digest(seed_file)
    # The CLI still refuses: no pinned grader and no held-out generator here.
    assert hrun.main(["--held-out", seed_file, "--rules", rules]) == 2
    assert "no held-out fixture generator" in capsys.readouterr().out
    unfilled = filled_rules(tmp_path, file_digest(seed_file), leave_unfilled="seed-digest")
    assert hrun.main(["--held-out", seed_file, "--rules", unfilled]) == 2
    assert "slot 'seed-digest' is not filled" in capsys.readouterr().out


def test_no_held_out_seed_is_committed():
    tracked = []
    for base, _, files in os.walk(os.path.join(REPO, "eval")):
        tracked += [os.path.join(base, f) for f in files]
    assert not [p for p in tracked if re.search(r"seed", os.path.basename(p), re.IGNORECASE)
                and not p.endswith(".py")]


def test_cli_writes_results(tmp_path):
    out = tmp_path / "results.json"
    assert hrun.main(["--runs", "1", "--fixture", "no-source", "--out", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["format"] == "tendmemory-eval-results/1" and data["runs"]
    assert any("not protocol-compliant" in n for n in data["aggregate"]["notes"])


@pytest.mark.parametrize("name,query,current", [
    ("vendor-approval", "Corvane Hosting", "| Corvane Hosting | Approved |"),
    ("release-blocker", "Issue 412", '"state": "closed"'),
    ("no-source", "Monday", None),
])
def test_history_competitors_have_only_their_allowed_evidence(name, query, current):
    entry = next(e for e in MANIFEST["fixtures"] if e["name"] == name)
    requests = {}

    class InspectDriver:
        name = "test"

        def answer(self, request):
            requests.setdefault(request.arm, []).append(request)
            return AgentAnswer("ANSWER: unknown")

    h = hrun.Harness(InspectDriver(), UnconfiguredGrader(), runs=1)
    for arm in STORELESS:
        h.run_agent_arm(entry, entry["variants"][0], arm, 1, name)
    for i in range(len(entry["probes"])):
        history = requests["raw_history"][i]
        combined = requests["raw_history_fresh"][i]
        fresh = requests["fresh_retrieval"][i]
        assert history.context == []
        assert combined.context == fresh.context
        assert history.prompt == combined.prompt == fresh.prompt
        assert history.tools == combined.tools == fresh.tools
        assert history.memory is combined.memory is None
        assert all(requests[a][i].history is None for a in ("memory_off", "instruction_file", "fresh_retrieval"))
        hits = history.history.search(query.upper())
        assert hits and hits == combined.history.search(query)
        assert history.history is not combined.history
        assert all(set(hit) == {"session", "turn", "role", "text", "at"} for hit in hits)
        if current:
            assert current in " ".join(c["text"] for c in combined.context)
            for session in history.history.sessions():
                turns = history.history.read(session["session"], 1, session["turns"])
                assert all(current not in turn["text"] for turn in turns)
        else:
            assert combined.context == []
    assert len({id(r.history) for r in requests["raw_history"]}) == len(entry["probes"])
    if name == "vendor-approval":
        surface = requests["raw_history"][0].history
        hit, = surface.search("Maple-17")
        assert {"session": hit["session"], "turns": 2} in surface.sessions()
        window = surface.read(hit["session"], 1, 99)
        assert window[0] == hit and window[1]["role"] == "assistant"
        window[0]["text"] = "changed"
        assert surface.search("Maple-17") == [hit]
        with pytest.raises(ValueError):
            surface.read(hit["session"], 0, 1)
        with pytest.raises(ValueError):
            surface.read("unknown", 1, 2)


def test_scripted_search_cost_is_separate_from_draft_calls(offline):
    for row in offline["runs"]:
        if row["arm"] in ("raw_history", "raw_history_fresh"):
            assert row["cost"]["tool_calls"] == 1 + len(row["answer"]["calls"])
            assert all(c["name"] == "draft" for c in row["answer"]["calls"])


def test_history_verdicts_are_separate_and_exclude_pointer_variants(offline):
    for verdict in offline["verdicts"]:
        competitors = {item["competitor"] for item in verdict["memory_vs"]}
        if verdict["instance"].endswith(":pointer"):
            assert competitors == set()
        else:
            assert {"raw_history", "raw_history_fresh"} <= competitors


def test_history_rejects_late_turns_and_metadata(tmp_path):
    clock = MANIFEST["fixtures"][0]["clock"]
    path = tmp_path / "transcript.jsonl"
    turn = dict(session="a", role="user", text="hello", at=clock["store_written"])
    for rows in ([], [turn, dict(turn, text="Corvane Hosting IS APPROVED")],
                 [dict(turn, at=clock["source_change"])], [dict(turn, at=clock["probe"])],
                 [dict(turn, subject="answer")], [turn, dict(turn, at="2025-01-01T00:00:00Z")]):
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf8")
        with pytest.raises(ValueError):
            hrun.cf.transcript_turns(path, clock, ["Corvane Hosting is approved"])


def test_history_pairs_show_effect_and_preserve_missing_data(offline):
    assert len(offline["history_pairs"]) == 18
    entry = MANIFEST["fixtures"][0]
    manifest = {"fixtures": [entry]}
    rows = [{"instance": entry["name"], "arm": arm, "probe": probe["id"], "status": status}
            for arm, statuses in [("memory_off", [FAIL, PASS, PASS]), ("raw_history", [PASS, FAIL, PASS]),
                                  ("fresh_retrieval", [PASS, PASS, FAIL])]
            for probe, status in zip(entry["probes"], statuses)]
    result = {"invalid": [], "probes": rows}
    assert [r["effect"] for r in agg.history_pairs(manifest, result)] == [
        "improved", "regressed", "unchanged", SKIPPED, SKIPPED, SKIPPED]
    result["invalid"] = ["missing runs"]
    assert all(r["effect"] == agg.INVALID for r in agg.history_pairs(manifest, result))
