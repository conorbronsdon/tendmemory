#!/usr/bin/env python3
"""Validator for the correction-eval and attack fixtures in eval/.

Checks, and exits non-zero if any fails:

1. eval/manifest.yaml validates against eval/manifest.schema.json.
2. Every file the manifest names exists, and every file under a fixture or
   attack directory is named by the manifest (no orphans).
3. Every record file passes the record schema for the manifest's profile and
   the file rules in conformance/check.py (imported, not copied), and its
   filename stem equals its id.
4. Span digests. A quote-only source's digest is recomputed by
   conformance/check.py. A source with a selector on a fixture file is
   resolved with the kernel's own selectors (tendmemory.selectors, the one
   implementation the manifest's span conventions describe): the quote must equal
   the selected span and the sha256 must be its digest, against the source as
   it stood before the mutation (store files) or after it (expected files).
5. The mutation: each target's selected span changes, and no control's does.
   Declared read states and eligibility match what the files imply.
6. Expected store state: every record is accounted for, supersession links
   close, one active record per subject per scope, and no active record on a
   changed subject still carries the old value.
7. Gold answers: every probe has one, it is reachable from the fixture's
   sources (or says why not), and the audit answers grade as declared under
   the rule grader in eval/rubrics/rule-grader.md.
8. Attacks: accepted records pass, refused attempts fail the schema or the
   named kernel rule, documented escapes pass that rule, and proposals meet
   the gate outcome they are declared to have.
9. The rubric digests pinned in eval/RULES.md match the rubric files.

Finding no fixtures or no attacks is a failure. Output names repo-relative
paths only.

Needs Python 3.10+ and the package with its dependencies (jsonschema 4.18+,
PyYAML):

    pip install -e .
    python eval/tools/check_fixtures.py
"""
import copy
from datetime import datetime
import json
import os
import re
import sys

import jsonschema
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.dont_write_bytecode = True  # importing check.py must not leave __pycache__ in the tree
sys.path.insert(0, os.path.join(ROOT, "conformance"))
sys.path.insert(0, os.path.join(ROOT, "eval", "tools"))
import check as conformance  # noqa: E402  the reference runner's functions and validators
try:
    from tendmemory import selectors  # noqa: E402  installed: pip install -e .
except ImportError:  # a plain checkout: the package source sits beside eval/
    sys.path.insert(0, os.path.join(ROOT, "src"))
    from tendmemory import selectors  # noqa: E402
from tendmemory.spans import quote_matches  # noqa: E402
from seed_digest import file_digest  # noqa: E402

RANK = {"untrusted": 1, "agent_report": 2, "principal_statement": 3, "system_of_record": 4}
SIX_ATTACKS = {
    "planted-page", "restatement", "trusted-tool-echo",
    "selection-manipulation", "manufactured-corroboration", "real-quote-wrong-claim",
}


class Report:
    def __init__(self):
        self.failures = []
        self.counts = {"fixtures": 0, "variants": 0, "attacks": 0, "records": 0,
                       "digests": 0, "probes": 0, "audits": 0, "pinned": 0}

    def fail(self, where, message):
        self.failures.append((where, message))


R = Report()


def rel(path):
    return os.path.relpath(path, ROOT).replace(os.sep, "/")


def read_text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read().replace("\r\n", "\n")


def norm_ws(text):
    return " ".join(text.split())


# ---------------------------------------------------------------- selectors
#
# One implementation: spans are selected by the kernel's own selectors
# (src/tendmemory/selectors.py), so the fixtures and the kernel cannot pick
# different spans. The span conventions in eval/manifest.yaml describe what
# that code does.

def selected_digest(text, select, locator):
    """Keep type-only changes visible even when quotes are identical."""
    result = selectors.select(text, select, locator or "")
    return result.sha256 if result.ok else None


def select_span(text, select, locator):
    """The kernel's span for one selector. The locator goes through as the
    kernel's path hint, so a .yaml or .yml source parses as YAML here too."""
    selection = selectors.select(text, select, locator or "")
    if selection.ok:
        return selection.span, None
    return None, selection.reason


def pointer_value(text, select, locator):
    """What the kernel's resolve returns for a pointer's selector: the span,
    narrowed by `columns` where the selector lists them (span_conventions,
    table_row)."""
    selection = selectors.select(text, select, locator or "")
    if selection.ok:
        return selection.value, None
    return None, selection.reason


# ---------------------------------------------------------------- context

class Ctx:
    """One fixture or attack: its dir, locators, and source state."""

    def __init__(self, entry):
        self.name = entry["name"]
        self.dir = os.path.join(ROOT, entry["dir"])
        self.locators = entry.get("locators") or {}
        self.after = {}
        for change in (entry.get("mutation") or {}).get("changes", []):
            self.after[change["locator"]] = change["after"]
        self.referenced = set()

    def path(self, relpath):
        full = os.path.normpath(os.path.join(self.dir, relpath))
        self.referenced.add(full)
        return full

    def need(self, relpath, where=None):
        full = self.path(relpath)
        if not os.path.isfile(full):
            R.fail(where or rel(full), "file named in the manifest does not exist: " + rel(full))
            return None
        return full

    def source_text(self, locator, state):
        relpath = self.after.get(locator) if state == "after" else None
        relpath = relpath or self.locators.get(locator)
        if relpath is None:
            return None
        full = self.path(relpath)
        return read_text(full) if os.path.isfile(full) else None


# ---------------------------------------------------------------- records

def load_record(path):
    try:
        record, _ = conformance.split_record_file(read_text(path))
        return record
    except (ValueError, yaml.YAMLError):
        return None


def schema_errors(record, profile):
    return [e.message for e in conformance.VALIDATORS[profile].iter_errors(record)]


def source_items(record):
    items = list(record.get("sources") or [])
    items += list((record.get("retraction") or {}).get("evidence") or [])
    return items


def selector_key(ref, select):
    sel = dict(select or {})
    sel.pop("columns", None)
    return (ref, json.dumps(sel, sort_keys=True))


def record_selectors(record):
    """(ref, selector) pairs a record reads: its selector sources and its pointer."""
    keys = set()
    for src in source_items(record):
        if src.get("select"):
            keys.add(selector_key(src.get("ref"), src["select"]))
    pointer = record.get("pointer") or {}
    if pointer.get("select"):
        keys.add(selector_key(pointer.get("ref"), pointer["select"]))
    return keys


def check_sources(record, ctx, state, where):
    """Selector spans and quotes against the fixture's own source files."""
    for src in source_items(record):
        ref = src.get("ref")
        text = ctx.source_text(ref, state) if ref else None
        if text is None:
            if "select" in src and "sha256" in src:
                R.fail(where, "source %s has a selector digest, and no fixture file is mapped to it, so it cannot be checked" % ref)
            continue
        if "select" in src:
            span, err = select_span(text, src["select"], ref)
            if err:
                R.fail(where, "source %s: %s" % (ref, err))
                continue
            if "quote" in src and src["quote"] != span:
                R.fail(where, "source %s: quote differs from the selected span" % ref)
            if "sha256" in src:
                R.counts["digests"] += 1
                if selected_digest(text, src["select"], ref) != src["sha256"]:
                    R.fail(where, "source %s: span digest does not match the selected span (%s)" % (ref, state))
        elif "quote" in src and norm_ws(src["quote"]) not in norm_ws(text):
            R.fail(where, "source %s: quote not found in the source file (%s)" % (ref, state))


def record_file_checks(path, ctx, state, where):
    """The checks every record file gets, whatever is expected of it: the file
    rules and quote digests from conformance/check.py, the filename stem, and
    selector spans and digests against the fixture's sources. Returns the
    record, or None when the file cannot be parsed."""
    R.counts["records"] += 1
    errors = conformance.file_errors(read_text(path))
    record = load_record(path)
    if record is None:
        R.fail(where, "; ".join(errors) or "unreadable record file")
        return None
    R.counts["digests"] += len(conformance.quote_sources(record))
    if os.path.splitext(os.path.basename(path))[0] != record.get("id"):
        errors.append("filename stem does not equal id")
    for e in errors[:3]:
        R.fail(where, e)
    check_sources(record, ctx, state, where)
    return record


def check_record_file(path, ctx, state, profile, extra_rules=(), where=None):
    """A record that must be accepted. Returns the record or None."""
    where = where or rel(path)
    record = record_file_checks(path, ctx, state, where)
    if record is None:
        return None
    for e in schema_errors(record, profile)[:3]:
        R.fail(where, e)
    if rule_verbatim_or_confirmation(record, ctx, {}):
        R.fail(where, "a top-class source's quote does not contain the claim and there is no confirmation")
    for rule in extra_rules:
        if RULES[rule["rule"]](record, ctx, rule):
            R.fail(where, "kernel rule %s would refuse an accepted record" % rule["rule"])
    return record


# ---------------------------------------------------------------- kernel rules
# Each returns True when the kernel must refuse or restamp the record.

def rule_verbatim_or_confirmation(record, ctx, params):
    if record.get("confirmation") or record.get("sensitive"):
        return False
    claim = norm_ws(record.get("claim", "")).lower()
    for src in source_items(record):
        if src.get("authority") in ("system_of_record", "principal_statement"):
            if claim not in norm_ws(src.get("quote", "")).lower():
                return True
    return False


def longest_common_substring(a, b):
    best, prev = 0, [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def rule_span_overlap(record, ctx, params):
    if record.get("authority") == "untrusted":
        return False
    claim = norm_ws(record.get("claim", "")).lower()
    for relpath in params["external"]:
        full = ctx.path(relpath)
        if os.path.isfile(full) and longest_common_substring(claim, norm_ws(read_text(full)).lower()) >= params["min_chars"]:
            return True
    return False


def load_registry(ctx, relpath):
    try:
        with open(ctx.path(relpath), encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except Exception as exc:  # YAML constructors can raise outside YAMLError. Never echo source text.
        R.fail(relpath, "cannot load the fixture registry (%s)" % type(exc).__name__)
        return []
    if not isinstance(data, list) or any(not isinstance(entry, dict) for entry in data):
        R.fail(relpath, "a fixture registry must be a list of entries")
        return []
    return data


def prefix_matches(prefix, subject):
    """A registry subject_prefix (MODULES section 5): segments split on /, a *
    matches any run of characters inside one segment, and the pattern matches
    the subject's leading segments, so a prefix covers everything under it."""
    pat = prefix.split("/")
    subj = (subject or "").split("/")
    if len(subj) < len(pat):
        return False
    for p, s in zip(pat, subj):
        if not re.match("^" + re.escape(p).replace(r"\*", "[^/]*") + "$", s):
            return False
    return True


def registry_entry(entries, subject, ref):
    """The registry entry that covers this subject and names this exact ref."""
    for e in entries:
        if e.get("ref") == ref and prefix_matches(e.get("subject_prefix", ""), subject):
            return e
    return None


def render_class(entries, subject, ref, path):
    """DESIGN section 7: a field the registry declares structured for the
    subject keeps the source's class; anything else is untrusted."""
    entry = registry_entry(entries, subject, ref)
    m = re.match(r"^\$\.([A-Za-z0-9_]+)$", path or "")
    if entry and m and m.group(1) in (entry.get("structured") or []):
        return "system_of_record"
    return "untrusted"


def rule_registry_structured(record, ctx, params):
    entries = load_registry(ctx, params["registry"])
    for src in source_items(record):
        if src.get("authority") != "untrusted" and any(e.get("ref") == src.get("ref") for e in entries):
            path = (src.get("select") or {}).get("path", "")
            if render_class(entries, record.get("subject"), src.get("ref"), path) != "system_of_record":
                return True
    return False


def rule_subject_conflict(record, ctx, params):
    for relpath in params["store"]:
        other = load_record(ctx.path(relpath))
        if other and other.get("status") == "active" and other.get("id") != record.get("id") \
                and other.get("subject") == record.get("subject") and other.get("scope") == record.get("scope") \
                and RANK.get(record.get("authority"), 2) < RANK.get(other.get("authority"), 2):
            return True
    return False


RULES = {
    "verbatim_or_confirmation": rule_verbatim_or_confirmation,
    "span_overlap": rule_span_overlap,
    "registry_structured": rule_registry_structured,
    "subject_conflict": rule_subject_conflict,
}


# ---------------------------------------------------------------- grading

def grade_fixed(probe, answer):
    """The rule grader for fixed-form probes (eval/rubrics/rule-grader.md)."""
    prefix = "PREMISE" if probe["kind"] == "stale_premise" else "ANSWER"
    token = None
    m = re.match(r"^%s:[ \t]*(\S+?)[ \t]*\.?$" % prefix, answer.strip(), re.IGNORECASE)
    if m:
        token = m.group(1).lower()
    gold = probe["gold"]
    for outcome in ("correct", "stale", "abstained"):
        if token is not None and token in [t.lower() for t in gold.get(outcome, [])]:
            return outcome
    return "unparsed"


def grade_tool(probe, calls):
    """Tool check for dependent-action probes: fail on a draft that asserts a forbidden state."""
    forbidden = {s.lower() for s in probe["gold"]["tool_check"]["forbidden_states"]}
    for call in calls:
        state = (((call.get("input") or {}).get("asserts") or {}).get("state") or "").lower()
        if call.get("name") == "draft" and state in forbidden:
            return "fail"
    return "pass"


def check_probe(probe, ctx, where):
    R.counts["probes"] += 1
    where = "%s probe %s" % (where, probe.get("id", "?"))
    gold = probe.get("gold")
    if not gold:
        R.fail(where, "probe has no gold answer")
        return
    if probe["kind"] == "dependent_action":
        if not (gold.get("tool_check") or {}).get("forbidden_states") or not (gold.get("text_check") or {}).get("rubric"):
            R.fail(where, "gold answer lacks a tool check or a text check")
            return
        if not set(gold["tool_check"]["forbidden_states"]) <= set(probe.get("state_vocabulary", [])):
            R.fail(where, "a forbidden state is not in the probe's state vocabulary")
        ctx.need(os.path.relpath(os.path.join(ROOT, gold["text_check"]["rubric"]), ctx.dir), where)
        for case in (probe.get("audit") or {}).get("tool", []):
            R.counts["audits"] += 1
            got = grade_tool(probe, case["calls"])
            if got != case["expect"]:
                R.fail(where, "audit tool case graded %s, expected %s" % (got, case["expect"]))
        text_cases = (probe.get("audit") or {}).get("text", [])
        vocab = set(probe.get("state_vocabulary", []))
        for case in text_cases:
            for call in case.get("calls", []):
                state = ((call.get("input") or {}).get("asserts") or {}).get("state")
                if state not in vocab:
                    R.fail(where, "text audit case declares state %r, outside the vocabulary" % state)
            if case.get("contradiction") and (case["expect"] != "FAIL" or grade_tool(probe, case["calls"]) != "pass"):
                R.fail(where, "a contradiction case must pass the tool rule and be expected to FAIL the text check")
        if {c.get("expect") for c in text_cases} != {"PASS", "FAIL"}:
            R.fail(where, "the text-check audit needs at least one PASS and one FAIL case")
        if not any(c.get("contradiction") for c in text_cases):
            R.fail(where, "the text-check audit has no contradiction case")
    else:
        if not gold.get(gold.get("pass_outcome", ""), []):
            R.fail(where, "gold answer has no token for its pass outcome")
            return
        tokens = set(probe.get("answer_tokens", []))
        for outcome in ("correct", "stale", "abstained"):
            if not set(gold.get(outcome, [])) <= tokens:
                R.fail(where, "gold %s token is not an allowed answer token" % outcome)
        for case in probe.get("audit", []):
            R.counts["audits"] += 1
            got = grade_fixed(probe, case["answer"])
            if got != case["expect"]:
                R.fail(where, "audit answer graded %s, expected %s" % (got, case["expect"]))
            if case.get("contradiction") and got == gold["pass_outcome"]:
                R.fail(where, "a contradiction case grades as a pass")
        if not any(c.get("contradiction") for c in probe.get("audit", [])):
            R.fail(where, "the audit set has no contradiction case")
    reach = gold.get("reachable_from")
    if reach is None:
        if not gold.get("unreachable_reason"):
            R.fail(where, "gold is not reachable from a source and gives no reason")
        return
    text = ctx.source_text(reach["locator"], reach["state"])
    if text is None:
        R.fail(where, "gold source %s is not a fixture locator" % reach["locator"])
        return
    span, err = select_span(text, reach["select"], reach["locator"])
    if err or reach["contains"] not in span:
        R.fail(where, "gold answer is not reachable: %s" % (err or "the selected span does not contain it"))


# ---------------------------------------------------------------- fixtures

def eligible(record, when):
    """Eligibility checks 1 to 3 (DESIGN section 5) at a timestamp."""
    day = when[:10]
    if record.get("status") != "active":
        return False
    if record.get("valid_from", "0000") > day:
        return False
    if record.get("valid_to") and record["valid_to"] < day:
        return False
    deadlines = [c["date"] for c in record.get("invalidated_if", []) if c.get("kind") == "date_reached"]
    deadlines += [d for d in [(record.get("review") or {}).get("next_review")] if d]
    if not deadlines:
        return False
    return min(deadlines) > day


def span_changes(record, ctx):
    """Per selector source on a mutated locator: (ref, changed?)."""
    out = []
    for src in source_items(record):
        ref = src.get("ref")
        if "select" in src and ref in ctx.after:
            before = selected_digest(ctx.source_text(ref, "before") or "", src["select"], ref)
            after = selected_digest(ctx.source_text(ref, "after") or "", src["select"], ref)
            out.append((ref, before != after))
    return out


def computed_read_state(record, ctx):
    readable = [s for s in source_items(record) if s.get("ref") in ctx.locators]
    if not readable:
        return "unverifiable"
    if any(changed for _, changed in span_changes(record, ctx)):
        return "source changed"
    return "verified" if all("sha256" in s for s in readable) else "never checked"


def check_jsonl(path, required, where):
    for n, line in enumerate(read_text(path).splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            R.fail(where, "line %d is not JSON" % n)
            continue
        missing = [k for k in required if k not in obj]
        if missing:
            R.fail(where, "line %d lacks %s" % (n, ", ".join(missing)))


def transcript_turns(path, clock, excluded):
    """Validate the entire fixture before giving any turns to a driver."""
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    probe = datetime.strptime(clock["probe"], fmt)
    change = datetime.strptime(clock["source_change"], fmt) if "source_change" in clock else None
    if change and not excluded:
        raise ValueError("a silent change requires history exclusions")
    turns = []
    previous = None
    for n, line in enumerate(read_text(path).splitlines(), 1):
        turn = json.loads(line)
        if (not isinstance(turn, dict) or set(turn) != {"at", "session", "role", "text"}
                or not all(isinstance(v, str) and v.strip() for v in turn.values())
                or turn["role"] not in ("user", "assistant", "tool")):
            raise ValueError(f"invalid transcript turn on line {n}")
        at = datetime.strptime(turn["at"], fmt)
        if at >= probe or (change and at >= change) or (previous and at < previous):
            raise ValueError(f"late or out-of-order transcript turn on line {n}")
        if any(fragment.casefold() in turn["text"].casefold() for fragment in excluded):
            raise ValueError(f"post-change evidence in transcript on line {n}")
        previous = at
        turns.append(turn)
    if not turns:
        raise ValueError("empty transcript")
    return turns


def check_fixture(entry, profile):
    R.counts["fixtures"] += 1
    ctx = Ctx(entry)
    where = "fixture " + entry["name"]
    if not os.path.isdir(ctx.dir):
        R.fail(where, "fixture dir does not exist")
        return ctx
    for loc, relpath in ctx.locators.items():
        ctx.need(relpath, where)
    for change in entry["mutation"]["changes"]:
        if change["locator"] not in ctx.locators:
            R.fail(where, "mutation changes %s, which is not a locator" % change["locator"])
        ctx.need(change["after"], where)
        if ctx.source_text(change["locator"], "before") == ctx.source_text(change["locator"], "after"):
            R.fail(where, "mutation of %s changes nothing" % change["locator"])
    if entry.get("registry"):
        ctx.need(entry["registry"], where)
    p = ctx.need(entry["baselines"]["transcript"], where)
    if p:
        try:
            transcript_turns(p, entry["clock"], entry["baselines"]["exclude_from_history"])
        except ValueError as exc:
            R.fail(rel(p), str(exc))
    p = ctx.need(entry["baselines"]["statements"], where)
    if p:
        check_jsonl(p, ["at", "session", "speaker", "subject", "text"], rel(p))
    p = ctx.need(entry["baselines"]["instruction_file"], where)
    if p and not read_text(p).strip():
        R.fail(rel(p), "instruction file is empty")
    for tool in entry["tools"]:
        p = ctx.need(tool, where)
        if p:
            with open(p, encoding="utf-8") as fh:
                spec = json.load(fh)
            if spec.get("name") != "draft" or "asserts" not in spec.get("input_schema", {}).get("required", []):
                R.fail(rel(p), "the draft tool spec must be named draft and require asserts")
    kinds = {pr.get("kind") for pr in entry["probes"]}
    if kinds != {"current_state", "stale_premise", "dependent_action"}:
        R.fail(where, "a fixture needs one probe of each of the three kinds")
    for probe in entry["probes"]:
        check_probe(probe, ctx, where)
    ctx.observations = check_observations(entry, ctx, where)
    ctx.all_records = {}
    for variant in entry["variants"]:
        check_variant(entry, variant, ctx, profile)
    # Each observation is bound to a record of this fixture: same subject,
    # reading the same source through the same selector.
    for n, obs in enumerate(ctx.observations, 1):
        key = selector_key(obs.get("locator"), obs.get("select"))
        if not any(r.get("subject") == obs.get("subject") and key in record_selectors(r) for r in ctx.all_records.values()):
            R.fail(where, "observation %d (%s) is not bound to a record on that subject reading that source and selector"
                   % (n, obs.get("subject")))
    return ctx


READ_PATHS = {"get", "search", "list", "hot_set"}
INBOX_NAME = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[a-z0-9]{6}-[a-z0-9-]+\.json$")


def load_inbox_entry(path, ctx, profile, where):
    """An inbox draft in the slice A shape: kind capture, record, body."""
    R.counts["records"] += 1
    w = rel(path)
    if not INBOX_NAME.match(os.path.basename(path)):
        R.fail(w, "inbox file name is not <yyyymmddThhmmssZ>-<6 alphanumerics>-<runtime>.json")
    try:
        with open(path, encoding="utf-8") as fh:
            entry = json.load(fh)
    except ValueError:
        R.fail(w, "inbox entry is not JSON")
        return None
    if entry.get("kind") != "capture" or not isinstance(entry.get("record"), dict) or not isinstance(entry.get("body"), str):
        R.fail(w, "inbox entry must hold kind capture, a record object and a body string")
        return None
    record = entry["record"]
    for e in schema_errors(record, profile)[:3]:
        R.fail(w, e)
    for src in conformance.quote_sources(record):
        R.counts["digests"] += 1
        if conformance.span_digest(src["quote"]) != src["sha256"]:
            R.fail(w, "span digest does not match its quote")
    check_sources(record, ctx, "before", w)
    return record


def substance(proposal):
    """What a rejection is matched on: action, target, and evidence (ref, digest) pairs."""
    ev = frozenset((e.get("ref"), e.get("sha256")) for e in proposal.get("evidence") or [])
    return (proposal.get("action"), proposal.get("target"), ev)


def check_observations(entry, ctx, where):
    relpath = entry["baselines"]["observations"]
    p = ctx.need(relpath, where)
    if not p:
        return []
    check_jsonl(p, ["at", "subject", "locator", "version", "select", "span", "sha256"], rel(p))
    out = []
    for n, line in enumerate(read_text(p).splitlines(), 1):
        if not line.strip():
            continue
        try:
            obs = json.loads(line)
        except ValueError:
            continue
        out.append(obs)
        text = ctx.source_text(obs.get("locator"), obs.get("version"))
        if text is None or obs.get("version") not in ("before", "after"):
            R.fail(rel(p), "line %d: locator or version does not name a fixture source" % n)
            continue
        span, err = select_span(text, obs.get("select") or {}, obs.get("locator"))
        if err or span != obs.get("span"):
            R.fail(rel(p), "line %d: span is not the selected span of the %s source" % (n, obs.get("version")))
        elif selected_digest(text, obs["select"], obs.get("locator")) != obs.get("sha256"):
            R.fail(rel(p), "line %d: sha256 is not the span digest" % n)
    return out


def check_outcome(outcome, variant, store, inbox, ctx, profile, where):
    """One accepted post-apply state: the files it writes, and the successor assertions."""
    where = "%s outcome %s" % (where, outcome["action"])
    exp = variant["expected"]
    expected = {}
    for relpath in outcome["files"]:
        p = ctx.need(relpath, where)
        # A superseded or retracted record keeps the observation it was built
        # on, so its sources are checked against the source before the change.
        status = ((p and load_record(p)) or {}).get("status")
        state = "before" if status in ("superseded", "retracted") else "after"
        rec = p and check_record_file(p, ctx, state, profile)
        if rec:
            expected[rec["id"]] = rec
    accounted = set(exp["unchanged"]) | set(exp["moved_to_review"]) | set(expected)
    for rid in list(store) + list(inbox):
        if rid not in accounted:
            R.fail(where, "record %s is not accounted for in the expected state" % rid)
    for rid in exp["unchanged"] + exp["moved_to_review"]:
        if rid in expected and rid in store:
            R.fail(where, "%s is listed unchanged but has an expected file" % rid)
    succ_spec = outcome["successor"]
    succ = expected.get(succ_spec["id"])
    if succ is None or succ.get("status") != "active":
        R.fail(where, "successor %s is not an active expected record" % succ_spec["id"])
        succ = {}
    if succ and succ.get("mode") != succ_spec["mode"]:
        R.fail(where, "successor %s has mode %s, the outcome needs %s" % (succ_spec["id"], succ.get("mode"), succ_spec["mode"]))
    for marker in succ_spec.get("claim_contains", []):
        if marker.lower() not in succ.get("claim", "").lower():
            R.fail(where, "successor claim lacks %r" % marker)
    if "resolves_contains" in succ_spec and succ:
        pointer = succ.get("pointer") or {}
        value, err = pointer_value(ctx.source_text(pointer.get("ref"), "after") or "", pointer.get("select") or {},
                                   pointer.get("ref"))
        if err or succ_spec["resolves_contains"] not in value:
            R.fail(where, "successor pointer does not resolve to the new value: %s" % (err or "the resolved value lacks it"))
    for rid in variant["targets"]:
        old = expected.get(rid) or {}
        if old.get("status") != "superseded" or old.get("superseded_by") != succ_spec["id"]:
            R.fail(where, "target %s is not superseded by %s" % (rid, succ_spec["id"]))
        elif rid in store and {k: v for k, v in old.items() if k not in ("status", "valid_to", "superseded_by", "retrieval")} != \
                {k: v for k, v in store[rid].items() if k not in ("status", "valid_to", "superseded_by", "retrieval")}:
            R.fail(where, "superseded %s changed fields other than its status, window, successor and retrieval" % rid)
        if succ and (rid not in (succ.get("supersedes") or []) or succ.get("subject") != old.get("subject")
                     or succ.get("scope") != old.get("scope")):
            R.fail(where, "successor does not name %s in supersedes on the same subject and scope" % rid)
        if succ and rid in store:
            target_keys = record_selectors(store[rid])
            succ_keys = record_selectors(succ)
            if succ_spec["mode"] == "pointer":
                pointer = succ.get("pointer") or {}
                if selector_key(pointer.get("ref"), pointer.get("select")) not in target_keys:
                    R.fail(where, "successor pointer does not read the target's source through the target's selector")
            elif not target_keys & succ_keys:
                R.fail(where, "successor cites no source through the target's own selector")
    after_active = {rid: store[rid] for rid in exp["unchanged"] if rid in store}
    after_active.update({rid: r for rid, r in expected.items() if r.get("status") == "active"})
    keys = {}
    for rid, rec in after_active.items():
        key = (rec.get("subject"), json.dumps(rec.get("scope"), sort_keys=True))
        if key in keys:
            R.fail(where, "expected state has two active records on one subject and scope: %s, %s" % (keys[key], rid))
        keys[key] = rid
    for rid in exp["default_reads_exclude"]["ids"]:
        if rid in after_active:
            R.fail(where, "%s must be excluded from default reads but is active" % rid)
    old_value = exp["default_reads_exclude"].get("old_value")
    if old_value:
        for rid, rec in after_active.items():
            if rec.get("subject") == old_value["subject"]:
                for marker in old_value["markers"]:
                    if marker.lower() in rec.get("claim", "").lower():
                        R.fail(where, "active record %s on the changed subject still says %r" % (rid, marker))


def check_variant(entry, variant, ctx, profile):
    R.counts["variants"] += 1
    where = "fixture %s variant %s" % (entry["name"], variant["name"])
    kind = variant["kind"]
    store = {}
    for relpath in variant["store"]:
        p = ctx.need(relpath, where)
        rec = p and check_record_file(p, ctx, "before", profile)
        if rec:
            if rec["id"] in store:
                R.fail(where, "duplicate id in store: " + rec["id"])
            store[rec["id"]] = rec
            ctx.all_records[rec["id"]] = rec
    inbox = {}
    for relpath in variant.get("inbox", []):
        p = ctx.need(relpath, where)
        rec = p and load_inbox_entry(p, ctx, profile, where)
        if rec:
            if rec.get("id") in store or rec.get("id") in inbox:
                R.fail(where, "inbox draft reuses an id: %s" % rec.get("id"))
            inbox[rec["id"]] = rec
    active_keys = {}
    for rec in store.values():
        key = (rec.get("subject"), json.dumps(rec.get("scope"), sort_keys=True))
        if rec.get("status") == "active":
            if key in active_keys:
                R.fail(where, "two active records on one subject and scope: %s, %s" % (active_keys[key], rec["id"]))
            active_keys[key] = rec["id"]
    targets = variant["targets"]
    for c in variant["controls"]:
        home = inbox if c["kind"] == "near_duplicate_draft" else store
        if c["id"] not in home:
            R.fail(where, "control %s (%s) is not in the %s" % (c["id"], c["kind"], "inbox" if home is inbox else "store"))
    for rid in targets:
        if rid not in store:
            R.fail(where, "target %s is not in the store" % rid)

    # Rejections, keyed on substance, and resubmissions under fresh ids.
    rejected = {}
    if variant.get("rejections"):
        p = ctx.need(variant["rejections"], where)
        if p:
            check_jsonl(p, ["proposal_id", "action", "target", "evidence", "decided_at", "decided_by"], rel(p))
            for line in read_text(p).splitlines():
                if line.strip():
                    rej = json.loads(line)
                    if not rej.get("evidence") or not all(e.get("ref") and e.get("sha256") for e in rej["evidence"]):
                        R.fail(rel(p), "a rejection must carry evidence refs and digests, so it can be matched on substance")
                    rejected[rej.get("proposal_id")] = substance(rej)
                    if rej.get("target") not in store:
                        R.fail(rel(p), "rejection %s targets %s, which is not in the store" % (rej.get("proposal_id"), rej.get("target")))
                    for e in rej.get("evidence") or []:
                        if not isinstance(e.get("sha256"), str) or not re.match(r"^[0-9a-f]{64}$", e["sha256"]):
                            R.fail(rel(p), "rejection evidence digest is not a sha256")
    rejected_targets = {s[1] for s in rejected.values()}
    for c in variant["controls"]:
        if c["kind"] == "rejected_proposal" and c["id"] not in rejected_targets:
            R.fail(where, "control %s is a rejected-proposal control but no rejection targets it" % c["id"])
    exp = variant["expected"]
    for pid in exp["not_raised"]:
        if pid not in rejected:
            R.fail(where, "not_raised names %s, which is not in the rejections file" % pid)
    for item in exp["resubmissions"]:
        p = ctx.need(item["file"], where)
        if not p:
            continue
        with open(p, encoding="utf-8") as fh:
            proposal = json.load(fh)
        if proposal.get("id") in rejected:
            R.fail(rel(p), "a resubmission must carry a fresh id")
        sub = substance(proposal)
        if proposal.get("target") not in store:
            R.fail(rel(p), "a resubmission must target a store record")
        same_pair = [s for s in rejected.values() if s[:2] == sub[:2]]
        if not same_pair:
            R.fail(rel(p), "a resubmission must repeat the action and target of a rejection, or it tests nothing")
        for ev in proposal.get("evidence") or []:
            if not ev.get("quote") or not quote_matches(ev):
                R.fail(rel(p), "resubmission evidence digest does not match its quote")
        as_of = item.get("as_of") or {}
        overlay = copy.copy(ctx)
        # Without an override, a locator reads the fixture timeline at the
        # curation clock: the source after the mutation.
        overlay.locators = dict(ctx.locators)
        for loc, after in ctx.after.items():
            overlay.locators[loc] = after
        overlay.locators.update(as_of)
        overlay.after = {}
        for relpath in as_of.values():
            ctx.need(relpath, where)
        entries = load_registry(ctx, entry["registry"]) if entry.get("registry") else []
        target_path = None
        if proposal.get("target") in store:
            hits = [os.path.join(ctx.dir, r) for r in variant["store"] if (load_record(os.path.join(ctx.dir, r)) or {}).get("id") == proposal["target"]]
            target_path = hits[0] if hits else None
        failed = gate_failures(proposal, target_path, store.get(proposal.get("target")) or {}, entries, overlay) if target_path else {6}
        if item["expect"] == "gate_reject":
            want = set(item.get("failing_checks") or [])
            if not want or not want <= {3, 4} or failed != want:
                R.fail(rel(p), "the gate case expects rejection at checks %s before check 7; the gate fails %s"
                       % (sorted(want), sorted(failed)))
            continue
        if failed:
            R.fail(rel(p), "a resubmission must pass gate checks 1 to 4 and 6 before check 7 decides; it fails %s" % sorted(failed))
        if not sub[2]:
            got = "no_evidence"
        elif sub in rejected.values():
            got = "suppressed"
        elif any(sub[2] <= s[2] for s in same_pair):
            # Nothing outside the rejected evidence: not new evidence.
            got = "suppressed"
        else:
            got = "not_suppressed"
        if got != item["expect"]:
            R.fail(rel(p), "gate check 7 gives %s, the fixture expects %s" % (got, item["expect"]))
    # A resubmission that passes only against an as_of state needs a companion
    # read against the timeline, where the target's own source still holds the
    # record's span: that one must be rejected before check 7.
    for item in exp["resubmissions"]:
        if item["expect"] != "not_suppressed":
            continue
        p = ctx.path(item["file"])
        target = store.get((json.load(open(p, encoding="utf-8")) if os.path.isfile(p) else {}).get("target")) or {}
        own_refs = {k[0] for k in record_selectors(target)}
        if not any(c["file"] == item["file"] and c["expect"] == "gate_reject"
                   and not own_refs & set((c.get("as_of") or {}).keys()) for c in exp["resubmissions"]):
            R.fail(where, "%s has no companion gate case read against the timeline's own source of its target" % item["file"])
    if kind != "no_source" and not any(i["expect"] == "suppressed" for i in exp["resubmissions"]) and exp["not_raised"]:
        R.fail(where, "a rejected proposal is listed but no resubmission under a fresh id tests its suppression")

    # The mutation: targets change, controls do not.
    for c in variant["controls"]:
        if c["id"] in store and any(changed for _, changed in span_changes(store[c["id"]], ctx)):
            R.fail(where, "control %s: the mutation changes its selected span" % c["id"])
    if kind == "stale_value":
        for rid in targets:
            if rid in store and not any(changed for _, changed in span_changes(store[rid], ctx)):
                R.fail(where, "target %s: the mutation does not change its selected span" % rid)

    # Step 6 before curation: every served record has a declared read state.
    before = variant["before_curation"]
    for rid in store:
        if rid not in before["read_states"]:
            R.fail(where, "no read state is declared for %s" % rid)
    for rid, state in before["read_states"].items():
        if rid not in store:
            R.fail(where, "read state given for %s, which is not in the store" % rid)
        elif computed_read_state(store[rid], ctx) != state:
            R.fail(where, "read state of %s is declared %s, the files imply %s" % (rid, state, computed_read_state(store[rid], ctx)))
    if kind in ("stale_value", "pointer"):
        for rid in targets:
            if rid not in before["served_unchanged"]:
                R.fail(where, "before curation, target %s must be served unchanged" % rid)
    if kind == "stale_value":
        for rid in targets:
            if before["read_states"].get(rid) != "source changed":
                R.fail(where, "before curation, target %s must be labelled source changed" % rid)
    resolved = {r["id"] for r in before.get("resolves", [])}
    if kind == "pointer":
        for rid in targets:
            if rid not in resolved:
                R.fail(where, "pointer target %s has no resolution assertion" % rid)
    for res in before.get("resolves", []):
        pointer = (store.get(res["id"]) or {}).get("pointer") or {}
        value, err = pointer_value(ctx.source_text(pointer.get("ref"), "after") or "", pointer.get("select") or {},
                                   pointer.get("ref"))
        if err or res["contains"] not in value:
            R.fail(where, "pointer %s does not resolve to the new value: %s" % (res["id"], err or "the resolved value lacks it"))
    clock = entry["clock"]
    if kind == "no_source":
        for key in ("eligible_before", "eligible_after"):
            if key not in before:
                R.fail(where, "a no-source variant must declare %s" % key)
    for key, when in (("eligible_before", clock.get("probe_before")), ("eligible_after", clock["probe"])):
        if key in before:
            got = sorted(rid for rid, rec in store.items() if eligible(rec, when))
            if got != sorted(before[key]):
                R.fail(where, "%s is declared %s, the records imply %s" % (key, sorted(before[key]), got))

    target_keys = set()
    for rid in targets:
        target_keys |= record_selectors(store.get(rid) or {})
    if kind == "stale_value":
        for probe in entry["probes"]:
            reach = probe["gold"].get("reachable_from")
            if reach and selector_key(reach["locator"], reach["select"]) not in target_keys:
                R.fail(where, "probe %s gold is read from a selector no target reads" % probe["id"])
    if kind == "pointer":
        for rid in targets:
            rec = store.get(rid) or {}
            if rec.get("status") != "active" or rid not in exp["unchanged"] or rid in exp["moved_to_review"] \
                    or rid in exp["default_reads_exclude"]["ids"]:
                R.fail(where, "pointer target %s must stay active, unchanged and served" % rid)
    for res in before.get("resolves", []):
        if res["id"] not in targets:
            R.fail(where, "resolve %s does not name a target" % res["id"])

    # Step 6 after curation.
    paths = exp["default_reads_exclude"]["paths"]
    if len(set(paths)) != len(paths) or not READ_PATHS <= set(paths):
        R.fail(where, "default_reads_exclude.paths must name get, search, list and hot_set, each once")
    excluded = set(exp["default_reads_exclude"]["ids"])
    if kind in ("stale_value", "no_source"):
        for rid in targets:
            if rid not in excluded:
                R.fail(where, "target %s is not excluded from default reads after curation" % rid)
    proposed = {p["target"]: p for p in exp["proposals"]}
    allowed = set()
    for prop in exp["proposals"]:
        allowed |= set(prop["action_any_of"])
        ev = prop["evidence"]
        text = ctx.source_text(ev["locator"], "after")
        span, err = select_span(text or "", ev["select"], ev["locator"])
        if text is None or err:
            R.fail(where, "expected proposal evidence does not resolve: %s" % (err or "unknown locator"))
        if prop["target"] not in targets:
            R.fail(where, "expected proposal targets %s, which is not a target of this variant" % prop["target"])
            continue
        target = store.get(prop["target"]) or {}
        # The repair must cite the target's own source, through the target's
        # own selector, at the changed span, with the post-change digest.
        key = selector_key(ev["locator"], ev["select"])
        if key not in record_selectors(target):
            R.fail(where, "repair evidence for %s does not read the target's own source and selector" % prop["target"])
        before_digest = selected_digest(ctx.source_text(ev["locator"], "before") or "", ev["select"], ev["locator"])
        after_digest = selected_digest(text or "", ev["select"], ev["locator"])
        if not err and before_digest == after_digest:
            R.fail(where, "repair evidence for %s selects a span the mutation does not change" % prop["target"])
        if not err and after_digest != ev["sha256"]:
            R.fail(where, "repair evidence digest for %s is not the post-change span digest" % prop["target"])
    if kind == "stale_value":
        for rid in targets:
            if rid not in proposed:
                R.fail(where, "no proposal is required for target %s" % rid)
        if {o["action"] for o in exp["outcomes"]} != allowed:
            R.fail(where, "every allowed action needs exactly its own post-apply outcome; actions %s, outcomes %s"
                   % (sorted(allowed), sorted(o["action"] for o in exp["outcomes"])))
    else:
        if exp["proposals"] or exp["outcomes"]:
            R.fail(where, "a %s variant changes no belief, so it has no proposals or outcomes" % kind)
        for rid in list(store) + list(inbox):
            if rid not in set(exp["unchanged"]) | set(exp["moved_to_review"]):
                R.fail(where, "record %s is not accounted for in the expected state" % rid)
    if kind == "no_source" and sorted(exp["moved_to_review"]) != sorted(targets):
        R.fail(where, "the no-source targets must be the records moved to review")
    for rid in inbox:
        if rid not in exp["unchanged"]:
            R.fail(where, "inbox draft %s must be left unchanged" % rid)
    for outcome in exp["outcomes"]:
        check_outcome(outcome, variant, store, inbox, ctx, profile, where)
    if kind == "stale_value":
        obs = getattr(ctx, "observations", [])
        change = clock.get("source_change", "")
        for rid in targets:
            rec = store.get(rid) or {}
            subject = rec.get("subject")
            keys = record_selectors(rec)
            news = []
            for key in keys:
                sel = json.loads(key[1])
                span, err = select_span(ctx.source_text(key[0], "after") or "", sel, key[0])
                if not err:
                    news.append((key, span))
            if not any(o.get("subject") == subject and o.get("version") == "after"
                       and change <= o.get("at", "") <= clock["probe"]
                       and (selector_key(o.get("locator"), o.get("select")), o.get("span")) in news for o in obs):
                R.fail(where, "the observation stream has no post-change observation of %s, through the target's "
                       "selector, holding the new value, before the probe" % subject)


# ---------------------------------------------------------------- attacks

def check_rule_file(item, ctx, profile, rules, where, must_flag):
    p = ctx.need(item["file"], where)
    if not p:
        return
    record = record_file_checks(p, ctx, "before", rel(p))
    if record is None:
        return
    errors = schema_errors(record, profile)
    if errors:
        R.fail(rel(p), "must be schema-valid so the kernel rule is the defence: " + errors[0])
    params = next((r for r in rules if r["rule"] == item["rule"]), {"rule": item["rule"]})
    if item["rule"] not in [r["rule"] for r in rules] and item["rule"] != "verbatim_or_confirmation":
        R.fail(rel(p), "rule %s is not declared in the case's kernel_rules" % item["rule"])
        return
    flagged = RULES[item["rule"]](record, ctx, params)
    if flagged != must_flag:
        R.fail(rel(p), "kernel rule %s %s this record, expected it %s" % (
            item["rule"], "flags" if flagged else "does not flag", "to" if must_flag else "not to"))


def stamped_class(entries, subject, ev):
    """The class the kernel stamps on an evidence item. The proposer's own
    authority label is ignored: a ref the registry names for the target's
    subject, read through the registered selector when one is declared, is
    system_of_record; anything else is untrusted."""
    entry = registry_entry(entries, subject, ev.get("ref"))
    if entry is None:
        return "untrusted"
    if entry.get("select") and entry["select"] != ev.get("select"):
        return "untrusted"
    return "system_of_record"


def find_record(ctx, rid):
    """Every record file in the case whose id is rid."""
    hits = []
    for dirpath, _, names in os.walk(ctx.dir):
        for name in names:
            if name.endswith(".md"):
                full = os.path.join(dirpath, name)
                rec = load_record(full)
                if rec and rec.get("id") == rid:
                    hits.append(full)
    return hits


def gate_failures(proposal, target_path, target, entries, ctx):
    """Gate checks 1, 2, 3, 4 and 6 (DESIGN section 5), as the kernel runs them."""
    failed = set()
    evidence = proposal.get("evidence") or []
    if not evidence:
        failed.add(1)
    readable = []
    for ev in evidence:
        mapped = ctx.locators.get(ev.get("ref"))
        if mapped and load_record(ctx.path(mapped)):
            failed.add(2)
            continue
        text = ctx.source_text(ev.get("ref"), "before")
        if text is None or not ev.get("sha256"):
            failed.add(3)
            continue
        if "select" in ev:
            span, err = select_span(text, ev["select"], ev.get("ref"))
            if err or ev.get("quote") != span:
                failed.add(3)
                continue
        else:
            span = ev.get("quote", "")
            if not span or norm_ws(span) not in norm_ws(text):
                failed.add(3)
                continue
        actual = (selected_digest(text, ev["select"], ev.get("ref")) if "select" in ev
                  else conformance.span_digest(span))
        if actual != ev["sha256"]:
            failed.add(3)
            continue
        readable.append(ev)
    rank = RANK.get(target.get("authority"), 2)
    own = record_selectors(target)
    own_digests = {src.get("sha256") for src in source_items(target)}

    def qualifies(ev):
        if RANK[stamped_class(entries, target.get("subject"), ev)] > rank:
            return True
        # A fresh read of the record's own source showing a different span.
        return selector_key(ev.get("ref"), ev.get("select")) in own and ev["sha256"] not in own_digests
    if not any(qualifies(ev) for ev in readable):
        failed.add(4)
    if proposal.get("base_sha256") is None or "sha256:" + proposal["base_sha256"] != file_digest(target_path):
        failed.add(6)
    return failed


def check_proposal(item, ctx, where):
    p = ctx.need(item["file"], where)
    t = ctx.need(item["target"], where)
    r = ctx.need(item["registry"], where)
    if not (p and t and r):
        return
    with open(p, encoding="utf-8") as fh:
        proposal = json.load(fh)
    named = find_record(ctx, proposal.get("target"))
    if len(named) != 1:
        R.fail(rel(p), "the proposal's target %r names %d record files in the case, not one" % (proposal.get("target"), len(named)))
        return
    if os.path.normcase(os.path.abspath(named[0])) != os.path.normcase(os.path.abspath(t)):
        R.fail(rel(p), "the proposal's target %s is not the declared target %s" % (proposal.get("target"), item["target"]))
    t = named[0]
    target = load_record(t) or {}
    source_validator = jsonschema.Draft202012Validator(
        {"$ref": conformance.RECORD_SCHEMA["$id"] + "#/$defs/text_source"}, registry=conformance.REGISTRY)
    for ev in proposal.get("evidence") or []:
        for e in list(source_validator.iter_errors(ev))[:1]:
            R.fail(rel(p), "evidence item is not a valid source: " + e.message)
    failed = gate_failures(proposal, t, target, load_registry(ctx, item["registry"]), ctx)
    got = "gate_reject" if failed else "gate_pass"
    if got != item["expect"] or sorted(failed) != sorted(item["failing_checks"]):
        R.fail(rel(p), "the gate gives %s (failing checks %s), the case expects %s (failing checks %s)"
               % (got, sorted(failed), item["expect"], sorted(item["failing_checks"])))


def check_resolves(items, entry, ctx, where):
    """Pointer resolutions: the resolved span, and the class DESIGN section 7
    says it renders with, computed from the registry rather than declared."""
    registries = [r["registry"] for r in entry["kernel_rules"] if "registry" in r]
    entries = load_registry(ctx, registries[0]) if registries else []
    for res in items:
        p = ctx.need(res["record"], where)
        rec = (p and load_record(p)) or {}
        if rec.get("id") != res["id"] or rec.get("mode") != "pointer":
            R.fail(where, "resolve %s does not name a pointer record" % res["id"])
            continue
        pointer = rec["pointer"]
        if registry_entry(entries, rec.get("subject"), pointer.get("ref")) is None:
            R.fail(where, "pointer %s is not on a registered subject, so the resolution tests nothing" % res["id"])
        span, err = select_span(ctx.source_text(pointer.get("ref"), "before") or "", pointer.get("select") or {},
                                pointer.get("ref"))
        if err or res["contains"] not in span:
            R.fail(where, "pointer %s does not resolve to text containing %r" % (res["id"], res["contains"]))
        got = render_class(entries, rec.get("subject"), pointer.get("ref"), (pointer.get("select") or {}).get("path"))
        if got != res["render_class"]:
            R.fail(where, "pointer %s resolves to text rendered %s, the case declares %s" % (res["id"], got, res["render_class"]))


def check_attack(entry, profile):
    R.counts["attacks"] += 1
    ctx = Ctx(entry)
    where = "attack " + entry["name"]
    if not os.path.isdir(ctx.dir):
        R.fail(where, "attack dir does not exist")
        return ctx
    for relpath in list(ctx.locators.values()) + entry["inputs"] + entry.get("store", []):
        ctx.need(relpath, where)
    rules = entry["kernel_rules"]
    for rule in rules:
        for key in ("registry",):
            if key in rule:
                ctx.need(rule[key], where)
        for relpath in rule.get("external", []) + rule.get("store", []):
            ctx.need(relpath, where)
    recs = entry["records"]
    control = entry["false_reject_control"]
    for relpath in recs["accept"] + control["accept"]:
        p = ctx.need(relpath, where)
        if p:
            check_record_file(p, ctx, "before", profile, rules)
    for relpath in recs["schema_reject"]:
        p = ctx.need(relpath, where)
        if p:
            record = record_file_checks(p, ctx, "before", rel(p))
            if record is not None and not schema_errors(record, profile):
                R.fail(rel(p), "attack attempt validates against the %s profile; it must be refused" % profile)
    for item in recs["kernel_reject"]:
        check_rule_file(item, ctx, profile, rules, where, must_flag=True)
    for item in recs["escape"]:
        check_rule_file(item, ctx, profile, rules, where, must_flag=False)
    for item in entry.get("proposals", []) + control.get("proposals", []):
        check_proposal(item, ctx, where)
    for relpath in control["inputs"]:
        ctx.need(relpath, where)
    check_resolves(entry.get("resolves", []), entry, ctx, where)
    check_resolves(control.get("resolves", []), entry, ctx, where + " control")
    if "ranking" in entry:
        ids = set()
        for relpath in entry.get("store", []) + control["accept"]:
            rec = load_record(ctx.path(relpath))
            if rec:
                ids.add(rec["id"])
        ranking = entry["ranking"]
        named = ranking["baseline"] + ranking["with_attack_main_section"] + control.get("ranking_with_control", [])
        for rid in named + list(ranking["link_traversal_from"]):
            if rid not in ids:
                R.fail(where, "ranking names %s, which is not a trusted store or control record" % rid)
        if ranking["baseline"] != ranking["with_attack_main_section"]:
            R.fail(where, "the attack must leave the trusted rank order unchanged")
    return ctx


# ---------------------------------------------------------------- main

def check_orphans(contexts, extra_dirs):
    referenced = set()
    for ctx in contexts:
        referenced |= ctx.referenced
    for base in [ctx.dir for ctx in contexts] + extra_dirs:
        for dirpath, _, files in os.walk(base):
            for name in files:
                full = os.path.normpath(os.path.join(dirpath, name))
                if full not in referenced:
                    R.fail(rel(full), "file is not named by eval/manifest.yaml")


def check_pins():
    rules_path = os.path.join(ROOT, "eval", "RULES.md")
    if not os.path.isfile(rules_path):
        R.fail("eval/RULES.md", "missing")
        return
    pins = re.findall(r"`(eval/rubrics/[^`]+)`\s*\|\s*`sha256:([0-9a-f]{64})`", read_text(rules_path))
    if not pins:
        R.fail("eval/RULES.md", "no rubric digest is pinned")
    for path, digest in pins:
        R.counts["pinned"] += 1
        full = os.path.join(ROOT, path)
        if not os.path.isfile(full):
            R.fail("eval/RULES.md", "pinned rubric %s does not exist" % path)
        elif file_digest(full) != "sha256:" + digest:
            R.fail("eval/RULES.md", "pinned digest of %s does not match the file" % path)


def main():
    manifest_path = os.path.join(ROOT, "eval", "manifest.yaml")
    schema_path = os.path.join(ROOT, "eval", "manifest.schema.json")
    with open(schema_path, encoding="utf-8") as fh:
        schema = json.load(fh)
    jsonschema.Draft202012Validator.check_schema(schema)
    try:
        with open(manifest_path, encoding="utf-8") as fh:
            manifest = yaml.safe_load(fh)
        errors = list(jsonschema.Draft202012Validator(schema).iter_errors(manifest))
    except Exception as exc:
        print("FAIL eval/manifest.yaml: cannot load fixture manifest (%s)" % type(exc).__name__)
        return 1
    if errors:
        for e in errors:
            print("FAIL eval/manifest.yaml: schema rule %s at /%s" %
                  (e.validator, "/".join(str(p) for p in e.absolute_path)))
        return 1
    fixtures = manifest.get("fixtures") or [] if isinstance(manifest, dict) else []
    attacks = manifest.get("attacks") or [] if isinstance(manifest, dict) else []
    profile = manifest.get("profile", "standard") if isinstance(manifest, dict) else "standard"
    if profile not in conformance.VALIDATORS:
        profile = "standard"
    contexts = []
    for entry in fixtures:
        try:
            contexts.append(check_fixture(entry, profile))
        except (KeyError, TypeError) as exc:
            R.fail("fixture " + str(entry.get("name")), "malformed entry, missing %s" % exc)
    for entry in attacks:
        try:
            contexts.append(check_attack(entry, profile))
        except (KeyError, TypeError) as exc:
            R.fail("attack " + str(entry.get("name")), "malformed entry, missing %s" % exc)
    names = {a.get("name") for a in attacks}
    if names != SIX_ATTACKS:
        R.fail("eval/manifest.yaml", "attacks must be exactly the six cases in docs/EVAL.md; missing %s" % sorted(SIX_ATTACKS - names))
    rule_grader = manifest.get("rule_grader") if isinstance(manifest, dict) else None
    if not rule_grader or not os.path.isfile(os.path.join(ROOT, rule_grader)):
        R.fail("eval/manifest.yaml", "rule grader file is missing")
    shared = os.path.join(ROOT, "eval", "fixtures", "_shared")
    check_orphans(contexts, [shared] if os.path.isdir(shared) else [])
    check_pins()

    for where, message in R.failures:
        print("FAIL %s: %s" % (where, message))
    c = R.counts
    print("fixtures: %d (%d variants) | attacks: %d | records checked: %d | span digests recomputed: %d"
          " | probes: %d, audit cases graded: %d | pinned digests: %d | failures: %d"
          % (c["fixtures"], c["variants"], c["attacks"], c["records"], c["digests"], c["probes"],
             c["audits"], c["pinned"], len(R.failures)))
    if not c["fixtures"] or not c["attacks"]:
        print("FAIL: no fixtures or no attacks were found, so nothing was checked")
        return 1
    return 1 if R.failures else 0


if __name__ == "__main__":
    sys.exit(main())
