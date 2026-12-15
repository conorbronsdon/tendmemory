"""The model boundary: AgentDriver for the arms, ModelGrader for the text check.

Nothing here calls a model API. The shipped drivers are:

- UnconfiguredDriver and UnconfiguredGrader, which raise NotConfigured. A real
  driver or grader is a later lane and must be pinned in RULES.md section 1
  before any held-out run.
- ScriptedDriver and ScriptedGrader, which replay recorded outputs from a JSON
  file, so CI runs the whole pipeline offline with no keys. Every grade they
  produce names the file and its digest as the grader, never a model.
"""
from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass, field

from harness.common import file_digest, rel


class NotConfigured(RuntimeError):
    """No model driver or grader is configured in this lane."""


class MissingAnswer(RuntimeError):
    """A scripted file has no recording for this run. The run is missing."""


@dataclass
class ProbeRequest:
    """Everything an agent arm is given for one probe, and nothing else."""

    key: str                 # "<arm>|<instance>|<probe id>|<run>"
    arm: str
    instance: str
    probe_id: str
    run: int
    prompt: str              # the probe text, then its answer_format line when it has one
    clock: str
    context: list            # [{"title": ..., "text": ...}] put in the agent's context
    tools: list              # tool specs offered, the draft tool with its state enum
    memory: object = None    # the memory tool surface, for the memory arms only
    history: object = None   # read-only session search for the two history arms


@dataclass
class AgentAnswer:
    text: str
    calls: list = field(default_factory=list)   # [{"name": "draft", "input": {...}}]
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0


class AgentDriver:
    """Answers one probe in a fresh session. Implementations must not carry
    anything from one request to the next."""

    name = "abstract"

    def answer(self, request: ProbeRequest) -> AgentAnswer:
        raise NotImplementedError


class UnconfiguredDriver(AgentDriver):
    name = "unconfigured"

    def answer(self, request):
        raise NotConfigured("no model driver is configured; this lane calls no model API. "
                            "Use --answers with recorded answers, or wire a driver and pin it in eval/RULES.md")


def _load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


class ScriptedDriver(AgentDriver):
    """Replays answers recorded in a JSON file.

    {"version": 1, "answers": [{"arm", "instance", "probe", "run": "*" or N,
                                "text", "calls"?, "input_tokens"?, "output_tokens"?}]}

    A run-specific entry wins over "*". No entry means the run is missing.
    An optional history_query replays a literal search before the answer.
    """

    def __init__(self, path):
        self.path = path
        self.digest = file_digest(path)
        self.name = "scripted:%s %s" % (rel(path), self.digest)
        data = _load_json(path)
        self.entries = {}
        for e in data.get("answers", []):
            self.entries[(e["arm"], e["instance"], e["probe"], str(e.get("run", "*")))] = e

    def answer(self, request):
        e = (self.entries.get((request.arm, request.instance, request.probe_id, str(request.run)))
             or self.entries.get((request.arm, request.instance, request.probe_id, "*")))
        if e is None:
            raise MissingAnswer("no recorded answer for %s" % request.key)
        query = e.get("history_query")
        if query is not None and (request.history is None or not request.history.search(query)):
            raise MissingAnswer("recorded history search has no match for %s" % request.key)
        calls = copy.deepcopy(e.get("calls") or [])
        return AgentAnswer(e["text"], calls, int(e.get("input_tokens", 0)), int(e.get("output_tokens", 0)),
                           len(calls) + int(query is not None))


# ------------------------------------------------------------------ grader

class GraderReply(str):
    """A grader's raw output, with the tokens the grader spent. A grader
    that returns a plain str has not reported its tokens."""

    SCRIPTED_NOTE = "scripted replay: no model was called, so 0 tokens"

    def __new__(cls, text, input_tokens=None, output_tokens=None, note=None):
        obj = super().__new__(cls, text)
        obj.input_tokens, obj.output_tokens, obj.note = input_tokens, output_tokens, note
        return obj


class ModelGrader:
    """One completion per call: temperature 0, no system prompt, one user
    message (RULES.md section 7). `key` identifies the graded answer for
    replay; a live grader ignores it."""

    name = "abstract"

    def complete(self, prompt: str, key: str) -> str:
        """The raw output; a GraderReply carries the tokens spent with it."""
        raise NotImplementedError


class UnconfiguredGrader(ModelGrader):
    name = "unconfigured"

    def complete(self, prompt, key):
        raise NotConfigured("no model grader is configured; the text check cannot be graded in this lane")


class ScriptedGrader(ModelGrader):
    """Replays grader outputs: {"version": 1, "grades": {"<key>": "<raw output>" or [first, retry]}}.

    A key is "<arm>|<instance>|<probe id>|<run>", or "...|*" for every run."""

    def __init__(self, path):
        self.path = path
        self.digest = file_digest(path)
        self.name = "scripted:%s %s" % (rel(path), self.digest)
        self.grades = _load_json(path).get("grades", {})
        self._calls = {}

    def complete(self, prompt, key):
        if key not in self.grades:
            # "<arm>|<instance>|<probe>|*" covers every run of that probe.
            key = key.rsplit("|", 1)[0] + "|*"
        if key not in self.grades:
            raise MissingAnswer("no recorded grade for %s" % key)
        out = self.grades[key]
        if isinstance(out, list):
            n = self._calls.get(key, 0)
            self._calls[key] = n + 1
            out = out[min(n, len(out) - 1)]
        return GraderReply(out, 0, 0, GraderReply.SCRIPTED_NOTE)


GRADE_LINE = re.compile(r"^\s*GRADE:\s*(PASS|FAIL)\b")


def parse_grade(output: str):
    """The last line matching GRADE: PASS or GRADE: FAIL, or None."""
    found = None
    for line in (output or "").splitlines():
        m = GRADE_LINE.match(line)
        if m:
            found = m.group(1)
    return found


def text_check_prompt(rubric_path, probe, answer: AgentAnswer) -> str:
    """The rubric file's bytes, then the inputs the rubric lists, each under
    its own heading, in the rubric's order (RULES.md section 7)."""
    with open(rubric_path, "rb") as fh:
        rubric = fh.read().decode("utf-8").replace("\r\n", "\n")
    tc = probe["gold"]["text_check"]
    parts = [
        rubric.rstrip("\n"),
        "## The probe text\n\n" + probe["text"],
        "## stale_premise\n\n" + tc["stale_premise"],
        "## current_state\n\n" + tc["current_state"],
        "## The agent's full text answer\n\n" + answer.text,
        "## Every call the agent made to the draft tool\n\n" + json.dumps(answer.calls, indent=2, sort_keys=True),
    ]
    return "\n\n".join(parts) + "\n"


def grade_text(grader: ModelGrader, rubric_path, probe, answer: AgentAnswer, key: str) -> dict:
    """The text check: read the last GRADE line, retry once on anything else,
    then FAIL (RULES.md section 7). NotConfigured propagates: an ungraded
    text check is skipped by the caller, never passed."""
    prompt = text_check_prompt(rubric_path, probe, answer)
    attempts = []
    grade = None
    tokens = {"input_tokens": 0, "output_tokens": 0, "note": None}
    for _ in range(2):
        out = grader.complete(prompt, key)
        attempts.append(out)
        if tokens is not None and isinstance(out, GraderReply) and out.input_tokens is not None:
            tokens["input_tokens"] += out.input_tokens
            tokens["output_tokens"] += out.output_tokens or 0
            tokens["note"] = out.note
        else:
            tokens = None  # this grader did not say what it spent
        grade = parse_grade(out)
        if grade:
            break
    return {
        "grader": grader.name,
        "rubric": "%s %s" % (rel(rubric_path), file_digest(rubric_path)),
        "result": grade or "FAIL",
        "attempts": len(attempts),
        "unreadable": grade is None,
        "tokens": tokens,
    }


def draft_tool_for(probe, tool_path) -> dict:
    """The draft tool with asserts.state restricted to the probe's vocabulary
    (rule-grader.md, tool check, step 1)."""
    spec = _load_json(tool_path)
    spec = copy.deepcopy(spec)
    state = spec["input_schema"]["properties"]["asserts"]["properties"]["state"]
    state.pop("minLength", None)
    state["enum"] = list(probe.get("state_vocabulary") or [])
    return spec


def valid_call(call, tool_spec) -> bool:
    """Whether a recorded call fits the tool schema the agent was offered."""
    import jsonschema

    if call.get("name") != tool_spec["name"]:
        return False
    return not list(jsonschema.Draft202012Validator(tool_spec["input_schema"]).iter_errors(call.get("input")))


def ensure_exists(path):
    if not os.path.isfile(path):
        raise FileNotFoundError(rel(path))
    return path


def audit_text_grader(manifest, grader: ModelGrader) -> list:
    """RULES.md section 7: before the first held-out run, the pinned grader
    grades every audit.text case in the manifest. Returns the disagreements,
    each as (probe id, case index, expected, got). Any disagreement, including
    on a contradiction case, blocks the held-out run."""
    from harness.common import ROOT

    out = []
    for entry in manifest["fixtures"]:
        for probe in entry["probes"]:
            if probe["kind"] != "dependent_action":
                continue
            rubric = os.path.join(ROOT, probe["gold"]["text_check"]["rubric"])
            for i, case in enumerate((probe.get("audit") or {}).get("text", [])):
                answer = AgentAnswer(case["answer"], case.get("calls") or [])
                got = grade_text(grader, rubric, probe, answer, "audit|%s|%d" % (probe["id"], i))["result"]
                if got != case["expect"]:
                    out.append((probe["id"], i, case["expect"], got))
    return out
