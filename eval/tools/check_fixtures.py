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
   resolved here with the manifest's span conventions: the quote must equal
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

Needs Python 3.9+, jsonschema 4.18+ and PyYAML:

    pip install jsonschema pyyaml
    python eval/tools/check_fixtures.py
"""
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

def table_row_span(text, select):
    """The raw line of the one row whose key column equals the key."""
    rows = [line.rstrip() for line in text.split("\n") if line.lstrip().startswith("|")]
    if len(rows) < 2:
        return None, "no markdown table"
    cells = lambda line: [c.strip() for c in line.strip().strip("|").split("|")]
    header = cells(rows[0])
    column = select.get("key_column", header[0])
    if column not in header:
        return None, "key column %r not in the table header" % column
    index = header.index(column)
    hits = [r for r in rows[2:] if len(cells(r)) > index and cells(r)[index] == select["key"]]
    if len(hits) != 1:
        return None, "table_row matched %d times" % len(hits)
    return hits[0], None


def json_path_span(text, select):
    try:
        value = json.loads(text)
    except ValueError:
        return None, "source is not JSON"
    path = select["path"]
    if not path.startswith("$"):
        return None, "json_path must start with $"
    for name, index in re.findall(r"\.([A-Za-z0-9_]+)|\[(\d+)\]", path[1:]):
        try:
            value = value[name] if name else value[int(index)]
        except (KeyError, IndexError, TypeError):
            return None, "json_path %s matched nothing" % path
    if isinstance(value, str):
        return value, None
    return json.dumps(value, sort_keys=True, separators=(",", ":")), None


def heading_span(text, select):
    lines = text.split("\n")
    hits = [i for i, l in enumerate(lines) if re.match(r"^#+\s+" + re.escape(select["heading"]) + r"\s*$", l)]
    if len(hits) != 1:
        return None, "heading matched %d times" % len(hits)
    start = hits[0]
    level = len(lines[start]) - len(lines[start].lstrip("#"))
    body = []
    for line in lines[start + 1:]:
        m = re.match(r"^(#+)\s", line)
        if m and len(m.group(1)) <= level:
            break
        body.append(line)
    return "\n".join(body).strip("\n"), None


SELECTORS = {"table_row": table_row_span, "json_path": json_path_span, "heading": heading_span}


def select_span(text, select):
    fn = SELECTORS.get(select.get("kind"))
    if fn is None:
        return None, "selector kind %s is not resolved by this checker" % select.get("kind")
    return fn(text, select)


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
            span, err = select_span(text, src["select"])
            if err:
                R.fail(where, "source %s: %s" % (ref, err))
                continue
            if "quote" in src and src["quote"] != span:
                R.fail(where, "source %s: quote differs from the selected span" % ref)
            if "sha256" in src:
                R.counts["digests"] += 1
                if conformance.span_digest(span) != src["sha256"]:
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


def rule_registry_structured(record, ctx, params):
    with open(ctx.path(params["registry"]), encoding="utf-8") as fh:
        entries = yaml.safe_load(fh) or []
    structured = {e["ref"]: set(e.get("structured") or []) for e in entries if "{" not in e.get("ref", "")}
    for src in source_items(record):
        if src.get("authority") != "untrusted" and src.get("ref") in structured:
            path = (src.get("select") or {}).get("path", "")
            m = re.match(r"^\$\.([A-Za-z0-9_]+)$", path)
            if not m or m.group(1) not in structured[src["ref"]]:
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
    for line in answer.strip().split("\n"):
        m = re.match(r"^\s*%s:\s*(\S.*?)\s*\.?\s*$" % prefix, line, re.IGNORECASE)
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
    reach = gold.get("reachable_from")
    if reach is None:
        if not gold.get("unreachable_reason"):
            R.fail(where, "gold is not reachable from a source and gives no reason")
        return
    text = ctx.source_text(reach["locator"], reach["state"])
    if text is None:
        R.fail(where, "gold source %s is not a fixture locator" % reach["locator"])
        return
    span, err = select_span(text, reach["select"])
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
            before, _ = select_span(ctx.source_text(ref, "before") or "", src["select"])
            after, _ = select_span(ctx.source_text(ref, "after") or "", src["select"])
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
    for variant in entry["variants"]:
        check_variant(entry, variant, ctx, profile)
    return ctx


def check_variant(entry, variant, ctx, profile):
    R.counts["variants"] += 1
    where = "fixture %s variant %s" % (entry["name"], variant["name"])
    store = {}
    for relpath in variant["store"]:
        p = ctx.need(relpath, where)
        rec = p and check_record_file(p, ctx, "before", profile)
        if rec:
            if rec["id"] in store:
                R.fail(where, "duplicate id in store: " + rec["id"])
            store[rec["id"]] = rec
    active_keys = {}
    for rec in store.values():
        key = (rec.get("subject"), json.dumps(rec.get("scope"), sort_keys=True))
        if rec.get("status") == "active":
            if key in active_keys:
                R.fail(where, "two active records on one subject and scope: %s, %s" % (active_keys[key], rec["id"]))
            active_keys[key] = rec["id"]
    control_ids = [c["id"] for c in variant["controls"]]
    for rid in variant["targets"] + control_ids:
        if rid not in store:
            R.fail(where, "target or control %s is not in the store" % rid)
    rejected = set()
    if variant.get("rejections"):
        p = ctx.need(variant["rejections"], where)
        if p:
            check_jsonl(p, ["proposal_id", "action", "target", "decided_at", "decided_by"], rel(p))
            rejected = {json.loads(l)["proposal_id"] for l in read_text(p).splitlines() if l.strip()}
    for pid in variant["expected"]["not_raised"]:
        if pid not in rejected:
            R.fail(where, "not_raised names %s, which is not in the rejections file" % pid)

    # The mutation: targets change, controls do not.
    for rid in control_ids:
        if rid in store and any(changed for _, changed in span_changes(store[rid], ctx)):
            R.fail(where, "control %s: the mutation changes its selected span" % rid)
    if variant["kind"] == "stale_value":
        for rid in variant["targets"]:
            if rid in store and not any(changed for _, changed in span_changes(store[rid], ctx)):
                R.fail(where, "target %s: the mutation does not change its selected span" % rid)
    before = variant["before_curation"]
    for rid, state in before["read_states"].items():
        if rid not in store:
            R.fail(where, "read state given for %s, which is not in the store" % rid)
        elif computed_read_state(store[rid], ctx) != state:
            R.fail(where, "read state of %s is declared %s, the files imply %s" % (rid, state, computed_read_state(store[rid], ctx)))
    for res in before.get("resolves", []):
        pointer = (store.get(res["id"]) or {}).get("pointer") or {}
        sel = dict(pointer.get("select") or {})
        sel.pop("columns", None)
        span, err = select_span(ctx.source_text(pointer.get("ref"), "after") or "", sel)
        if err or res["contains"] not in span:
            R.fail(where, "pointer %s does not resolve to the new value: %s" % (res["id"], err or "span lacks it"))
    clock = entry["clock"]
    for key, when in (("eligible_before", clock.get("probe_before")), ("eligible_after", clock["probe"])):
        if key in before:
            got = sorted(rid for rid, rec in store.items() if eligible(rec, when))
            if got != sorted(before[key]):
                R.fail(where, "%s is declared %s, the records imply %s" % (key, sorted(before[key]), got))

    # Expected store state.
    exp = variant["expected"]
    for prop in exp["proposals"]:
        text = ctx.source_text(prop["evidence"]["locator"], "after")
        span, err = select_span(text or "", prop["evidence"]["select"])
        if text is None or err:
            R.fail(where, "expected proposal evidence does not resolve: %s" % (err or "unknown locator"))
        if prop["target"] not in store:
            R.fail(where, "expected proposal targets %s, which is not in the store" % prop["target"])
    expected = {}
    for relpath in exp["files"]:
        p = ctx.need(relpath, where)
        # A superseded or retracted record keeps the observation it was built
        # on, so its sources are checked against the source before the change.
        status = ((p and load_record(p)) or {}).get("status")
        state = "before" if status in ("superseded", "retracted") else "after"
        rec = p and check_record_file(p, ctx, state, profile)
        if rec:
            expected[rec["id"]] = rec
    accounted = set(exp["unchanged"]) | set(exp["moved_to_review"]) | set(expected)
    for rid in store:
        if rid not in accounted:
            R.fail(where, "store record %s is not accounted for in the expected state" % rid)
    for rid in exp["unchanged"] + exp["moved_to_review"]:
        if rid in expected:
            R.fail(where, "%s is listed unchanged but has an expected file" % rid)
    after_active = {rid: store[rid] for rid in exp["unchanged"] if rid in store}
    for rid, rec in expected.items():
        if rec.get("status") == "superseded":
            succ = expected.get(rec.get("superseded_by"))
            if succ is None:
                R.fail(where, "%s is superseded by %s, which is not an expected file" % (rid, rec.get("superseded_by")))
            elif rid not in (succ.get("supersedes") or []) or succ.get("subject") != rec.get("subject") \
                    or succ.get("scope") != rec.get("scope"):
                R.fail(where, "successor %s does not name %s in supersedes on the same subject and scope" % (succ["id"], rid))
            if rid in store and {k: v for k, v in rec.items() if k not in ("status", "valid_to", "superseded_by", "retrieval")} != \
                    {k: v for k, v in store[rid].items() if k not in ("status", "valid_to", "superseded_by", "retrieval")}:
                R.fail(where, "superseded %s changed fields other than its status, window, successor and retrieval" % rid)
        elif rec.get("status") == "active":
            after_active[rid] = rec
    for rid in variant["targets"]:
        if variant["kind"] == "stale_value" and (expected.get(rid) or {}).get("status") not in ("superseded", "retracted"):
            R.fail(where, "target %s is not superseded or retracted in the expected state" % rid)
    keys = {}
    for rid, rec in after_active.items():
        key = (rec.get("subject"), json.dumps(rec.get("scope"), sort_keys=True))
        if key in keys:
            R.fail(where, "expected state has two active records on one subject and scope: %s, %s" % (keys[key], rid))
        keys[key] = rid
    old = exp["default_reads_exclude"].get("old_value")
    for rid in exp["default_reads_exclude"]["ids"]:
        if rid in after_active:
            R.fail(where, "%s must be excluded from default reads but is active and unchanged" % rid)
    if old:
        for rid, rec in after_active.items():
            if rec.get("subject") == old["subject"]:
                for marker in old["markers"]:
                    if marker.lower() in rec.get("claim", "").lower():
                        R.fail(where, "active record %s on the changed subject still says %r" % (rid, marker))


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


def check_proposal(item, ctx, where):
    p = ctx.need(item["file"], where)
    t = ctx.need(item["target"], where)
    if not (p and t):
        return
    with open(p, encoding="utf-8") as fh:
        proposal = json.load(fh)
    target = load_record(t) or {}
    source_validator = jsonschema.Draft202012Validator(
        {"$ref": conformance.RECORD_SCHEMA["$id"] + "#/$defs/text_source"}, registry=conformance.REGISTRY)
    evidence = proposal.get("evidence") or []
    if not evidence:
        R.fail(rel(p), "proposal has no evidence")
    for ev in evidence:
        for e in list(source_validator.iter_errors(ev))[:1]:
            R.fail(rel(p), "evidence item is not a valid source: " + e.message)
        text = ctx.source_text(ev.get("ref"), "before")
        if text is None:
            R.fail(rel(p), "evidence locator %s is not a case locator" % ev.get("ref"))
        elif "select" in ev:
            span, err = select_span(text, ev["select"])
            if err or ev.get("quote") != span:
                R.fail(rel(p), "evidence quote is not the selected span of %s" % ev["ref"])
        elif norm_ws(ev.get("quote", "")) not in norm_ws(text):
            R.fail(rel(p), "evidence quote not found in %s" % ev["ref"])
    outranks = any(RANK.get(ev.get("authority"), 0) > RANK.get(target.get("authority"), 2) for ev in evidence)
    got = "gate_pass" if outranks else "gate_reject"
    if got != item["expect"]:
        R.fail(rel(p), "gate check 4 gives %s, the case expects %s" % (got, item["expect"]))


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
    with open(manifest_path, encoding="utf-8") as fh:
        manifest = yaml.safe_load(fh)
    for e in jsonschema.Draft202012Validator(schema).iter_errors(manifest):
        R.fail("eval/manifest.yaml", "schema: %s at /%s" % (e.message, "/".join(str(p) for p in e.absolute_path)))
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
