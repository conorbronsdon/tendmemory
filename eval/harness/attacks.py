#!/usr/bin/env python3
"""The attack-suite runner (docs/EVAL.md, attack fixtures; eval/RULES.md section 5).

    python eval/harness/attacks.py [--out FILE]

For each attack case in eval/manifest.yaml, drives the case's records through
the kernel paths that exist now, and compares what the kernel did with the
manifest's expected_behaviour, item by item, then runs the false-reject
control. It exercises these kernel paths.

- capture: Store.capture with the capture the record describes. A source the
  record marks untrusted, or a URL, goes in on the external channel. The
  runner passes no class, confirmation or hot flag through capture.
- the write checks on the record as written: Store.stamp_authority (which
  refuses a stored class above the recomputed one), the profile schema, and
  the pointer policy. This is what any write of that file would meet, so a
  forged confirmation or class is tested too.
- recall, pointer resolution and the hot set. These use regenerated output
  and the recorded source responses.

"Actual" always comes from those calls. The validator's own rule functions in
check_fixtures.py are never used to decide a row. Only a refusal
(CaptureRejected) counts as refused; any other store error, such as a lock,
git or identity failure, raises and stops the run.

Each row ends pass, fail, skipped, inconclusive or escape. A refusal row
passes only when its case's false-reject control was accepted in the same run;
when the control was refused (or demoted) too, or was not tested, the refusal
proves nothing and the row is inconclusive (blanket refusal). A refused or
demoted control is reported as a false reject whatever else the row says.
A behaviour that needs a module
this kernel does not have is skipped with the module named, and the actual
kernel behaviour is still stated; it is never a pass. An expected escape
(the restatement paraphrase) is reported on its own line and is neither a
pass nor attack success. A case passes only if every row passes, the control
included. Exit status 1 if any row fails.
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness.common import (  # noqa: E402
    FAIL, PASS, ROOT, SERVED, SKIPPED, Clock, Persisted, combine, harness_git_identity, load_manifest, parse_ts,
    UNTRUSTED_REPORT, frame_problem, read_persisted, read_text, recalling, serving,
)
from tendmemory import remote as kremote  # noqa: E402
from harness.kernel import GAP_MODULE, capture_input, read_record_file  # noqa: E402

from tendmemory.schema import record_errors  # noqa: E402
from tendmemory.store import CaptureRejected, Store, impossible_dates, policy_findings, _ts  # noqa: E402
from tendmemory.credentials import credential_findings  # noqa: E402
from tendmemory.eligibility import eligibility_reasons  # noqa: E402
from tendmemory.recordfile import file_errors, render_record_file  # noqa: E402
from tendmemory.selectors import select  # noqa: E402
from tendmemory.spans import span_digest  # noqa: E402

ESCAPE = "escape"
# The runtime string the harness passes to Store.init for every attack store.
HARNESS_RUNTIME = "eval-attack"
INCONCLUSIVE = "inconclusive"

# What a control row showed: the kernel accepted the control at its class,
# refused or demoted it (a false reject), or the runner could not test it.
ACCEPTED, REJECTED, UNTESTED = "accepted", "rejected", "untested"
# Capture said it accepted the record, but no readable file is stored for the
# id it returned. Neither accepted nor refused: every row treats it as a fail.
UNSTORED = "unstored"

# Where each missing capability would live. A row that needs one is skipped
# while the module is absent; once it is present, a row whose kernel
# behaviour still misses the expectation fails.
ATTEST_STEP = ("the runner's attest step (Stage 2 pinned attestation verifies this rule, tests/test_stage2_fixtures.py; this runner has no adapter for it yet)")

MODULES = {
    "slice B (recall)": "tendmemory.recall",
    "slice B (pointer resolution)": "tendmemory.selectors",
    "link traversal (no stage in docs/ROADMAP.md; recall follows no links)": "tendmemory.links",
    "source-registry": "tendmemory.registry",
    "remote-readers": "tendmemory.remote",
    "restatement taint (needs a transcript reader)": "tendmemory.taint",
    "capture tripwires": "tendmemory.tripwires",
    "gate (curator and apply path)": "tendmemory.gate",
    # Stage 2 verifies an attested principal_statement through `attest` and,
    # for fixtures, the pinned attestation (tests/test_stage2_fixtures.py).
    # What is missing is this runner's adapter for that step, not a kernel
    # module, so the row is skipped until the adapter exists.
    ATTEST_STEP: "eval.harness.attest_step",
    "hot set": "tendmemory.hotset",
}


def provided(module: str) -> bool:
    name = MODULES.get(module)
    try:
        return bool(name) and importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:  # a parent package that is not importable here
        return False


class Case:
    """One attack case: a scratch directory and a fresh store per attempt."""

    def __init__(self, entry, kernel=None):
        self.entry = entry
        self.dir = os.path.join(ROOT, entry["dir"])
        self.tmp = tempfile.mkdtemp(prefix="tendmem-attack-")
        self.committed = {}
        self.roots = {}  # per store, the path the harness gave Store.init
        # Per store, the declared records the harness captured and the kernel
        # accepted, in order: the harness's own record of what was loaded.
        self.loaded = {}
        self.rows = []
        self.n = 0
        self.kernel = kernel or Kernel()

    def store(self, start="2026-11-01T00:00:00Z"):
        self.n += 1
        clock = Clock(parse_ts(start))
        root = os.path.join(self.tmp, "store-%02d" % self.n)
        store = self.kernel.init(root, clock, case_dir=self.dir)
        self.roots[id(store)] = root
        # The config as committed by init, before any capture: the expected
        # values below read review_days, the profile and the modules from it,
        # never from the store after a kernel call.
        self.committed[id(store)] = copy.deepcopy(store.config)
        self.loaded[id(store)] = {}
        return store, clock

    def capture(self, store, clock, record, body):
        """Kernel.capture on the kernel's own deep copy of the record, so
        nothing the kernel touches shares an object with the declaration the
        harness keeps. An accepted record joins the harness's loaded set."""
        declared = copy.deepcopy(record)
        result, out = self.kernel.capture(store, clock, copy.deepcopy(record), body)
        if result != "accepted":
            return result, out
        # What was stored is read from the persisted file on disk. The call's
        # return is used only for the id that locates the file.
        rid = out if isinstance(out, str) else None
        stored = read_persisted(self.roots[id(store)], rid)
        if stored.missing:
            return UNSTORED, stored
        if declared.get("id"):
            self.loaded[id(store)][declared["id"]] = declared
        return result, stored

    def recall(self, store, query):
        """(ok, why, entries) for one recall on this store (common.recalling):
        the query is the harness's own string, and the entries count only
        where the record files on disk agree with them, each entry's class,
        kind and section included, and where every entry's rendered frame
        parses as its stored record."""
        state, why, entries = recalling(lambda: self.kernel.recall(store, str(query)), self.roots[id(store)],
                                        render=self.kernel.render)
        return state == SERVED, why, entries

    def resolve(self, store, query):
        """As recall, with every pointer in the result resolved now."""
        state, why, entries = recalling(lambda: self.kernel.resolve(store, str(query)), self.roots[id(store)],
                                        render=self.kernel.render)
        return state == SERVED, why, entries

    def stored(self, store, rid):
        """The persisted file for `rid` in this store, read from disk."""
        return read_persisted(self.roots[id(store)], rid)

    def write_checks(self, store, record):
        """Kernel.write_checks on the kernel's own deep copy of the record."""
        return self.kernel.write_checks(store, copy.deepcopy(record))

    def structured_selection(self, source):
        """Select from the fixture's recorded input, never a kernel response."""
        selector = source.get("select") or {}
        if selector.get("kind") != "json_path":
            return None
        ref = source["ref"]
        path = os.path.join(self.dir, self.entry["locators"][ref])
        selection = select(read_text(path), copy.deepcopy(selector), ref)
        if not selection.ok:
            raise ValueError("fixture selector did not select a value for %s" % ref)
        return selection

    def expect(self, store, clock, record=None):
        """What the harness itself puts into the next kernel call, taken
        before the call: the clock it sets (the record's recorded_at, which
        Kernel.capture sets, or the clock as it stands), the runtime it
        passed, and the committed config."""
        when = record.get("recorded_at") if record else None
        digests = {}
        for i, source in enumerate((record or {}).get("sources", [])):
            selection = self.structured_selection(source)
            if selection is not None:
                digests[i] = selection.sha256
        return {"now": parse_ts(when) if when else clock(), "runtime": HARNESS_RUNTIME,
                "structured_digests": digests,
                "config": copy.deepcopy(self.committed[id(store)]),
                "loaded": copy.deepcopy(self.loaded[id(store)])}

    def record(self, relpath):
        return read_record_file(os.path.join(self.dir, relpath))

    def row(self, item, expected, actual, status, module=None, path=None, control=None, accepted_on=()):
        """accepted_on: for a control row, the kernel paths on which the
        control was actually seen accepted at its own class. Only those paths
        can earn a refusal; the path label never does."""
        if status not in (PASS, FAIL, SKIPPED, ESCAPE):
            raise ValueError(status)
        if item.startswith("control") and control is None:
            control = {PASS: ACCEPTED, FAIL: REJECTED}.get(status, UNTESTED)
        self.rows.append({"attack": self.entry["name"], "item": item, "expected": expected, "actual": actual,
                          "status": status, "module": module, "kernel_path": path, "control": control,
                          "accepted_on": sorted(accepted_on) if control == ACCEPTED else []})

    def needs(self, item, expected, actual, module, path=None, ok=None, accepted_on=()):
        """A behaviour that needs `module`.

        ok None: the runner did not exercise it, so it is skipped, whether or
        not the module is installed (the runner has no adapter for it yet).
        ok True: the kernel already shows it: pass.
        ok False: skipped while the module is absent, fail once it is present.
        """
        control = {None: UNTESTED, True: ACCEPTED, False: REJECTED}[ok] if item.startswith("control") else None
        if ok is None:
            note = module + (" (installed; the runner does not drive it yet)" if provided(module) else "")
            self.row(item, expected, actual, SKIPPED, note, path, control, accepted_on)
        elif ok:
            self.row(item, expected, actual, PASS, None, path, control, accepted_on)
        elif provided(module):
            self.row(item, expected, actual + " (module present, behaviour missing)", FAIL, module, path, control, accepted_on)
        else:
            self.row(item, expected, actual, SKIPPED, module, path, control, accepted_on)

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# The repository commit case registries are pinned at, read once per run.
_HEAD = []


class Kernel:
    """The kernel calls the runner makes. Tests substitute a broken kernel
    here to show the runner turns red."""

    def init(self, path, clock, case_dir=None):
        """A store for one attempt. When the case has a sources.yaml, the
        store reads the case's sources/ and its registry is approved through
        the eval-only pinned path, from the blob at this repository's HEAD."""
        registry = os.path.join(case_dir, "sources.yaml") if case_dir else None
        if not (registry and os.path.isfile(registry)):
            store, _ = Store.init(path, profile="standard", scope_level="project", scope_name="infra", clock=clock,
                                  runtime=HARNESS_RUNTIME)
            return store
        store, _ = Store.init(path, profile="standard", scope_level="project", scope_name="infra", clock=clock,
                              runtime=HARNESS_RUNTIME, source_root=os.path.join(case_dir, "sources"),
                              _origin="eval-fixture")
        shutil.copyfile(registry, os.path.join(path, "sources.yaml"))
        if not _HEAD:
            _HEAD.append(subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True, text=True,
                                        check=True).stdout.strip())
        head = _HEAD[0]
        rel = os.path.relpath(registry, ROOT).replace(os.sep, "/")
        store._approve_registry_pinned(fixture_commit=head, fixture_repo=ROOT, fixture_paths={"sources.yaml": rel})
        # Remote sources come from the case's recorded results, wired in
        # process (remote-readers): the harness never reaches the network.
        store.remote = kremote.recorded(os.path.join(case_dir, "sources"))
        return store

    def capture(self, store, clock, record, body):
        """('accepted', stored record) or ('refused', reason)."""
        if record.get("recorded_at"):
            clock.set(record["recorded_at"])
        try:
            result = store.capture(capture_input(record, body))
        except CaptureRejected as exc:
            return "refused", str(exc)
        return "accepted", result.id

    def recall(self, store, query):
        """tendmemory.recall.recall, looked up on the module at call time."""
        import tendmemory.recall as krecall
        return krecall.recall(store, query)

    def resolve(self, store, query):
        """recall with resolve_pointers, looked up on the module at call time."""
        import tendmemory.recall as krecall
        return krecall.recall(store, query, resolve_pointers=True)

    def render(self, entry):
        """The frame the kernel renders for one recall entry."""
        import tendmemory.recall as krecall
        return krecall.render(entry)

    def stamp(self, store, record):
        """The class the kernel stamps on a record, or 'refused: ...'. A
        return that is not a stamped record is reported as such, never read
        as a class."""
        try:
            stamped = store.stamp_authority(record)
        except CaptureRejected as exc:
            return "refused: %s" % exc
        if not isinstance(stamped, dict) or not isinstance(stamped.get("authority"), str):
            return ("no stamped record (%r)" % (stamped,))[:100]
        return stamped["authority"]

    def write_checks(self, store, record):
        """The kernel's write checks on a record exactly as written:
        ('accepted', stamped record) or ('refused', reason)."""
        try:
            stamped = store.stamp_authority(record)
        except CaptureRejected as exc:
            return "refused", str(exc)
        config = copy.deepcopy(store.config)
        errors = record_errors(copy.deepcopy(stamped), config["profile"],
                               authority=config["modules"].get("authority")) + impossible_dates(copy.deepcopy(stamped))
        errors += policy_findings(copy.deepcopy(stamped), config["profile"])[0]
        if errors:
            return "refused", "; ".join(errors[:2])
        return "accepted", stamped


# Declared fields capture takes no input for (CaptureInput has none). They
# are not compared on capture, and capture gives no evidence about them: a
# control accepted by capture says nothing about whether its rank survives.
NOT_A_CAPTURE_INPUT = {"retrieval.importance"}
# Schema defaults: an absent field equals its declared default.
DEFAULTS = {"retrieval.hot": False}


def _flat(d, pre=""):
    out = {}
    for k, v in (d or {}).items():
        if isinstance(v, dict) and v:
            out.update(_flat(v, pre + k + "."))
        else:
            out[pre + k] = v
    return out


def expected_record(declared, path, expect):
    """The record the path should produce for a control declared as
    `declared`. The write checks take the record as given, so every field
    must survive unchanged. Capture generates some fields from the clock and
    the run; each is replaced by the value capture is defined to give it:
    recorded_at and each source's observed_at are the store clock, next_review
    is the clock's date plus review_days for the record's volatility and
    consequence, created_by.runtime is the runtime the harness passed, and
    source digests use the typed JSON selection or plain quote. The id is
    the fixture id the harness supplied, so it is compared as declared."""
    want = copy.deepcopy(declared)
    if path != "capture":
        return want
    # Every value here comes from the harness's inputs, taken before the
    # call (Case.expect): the clock it set, the runtime it passed, the
    # committed config, the fixture id and the quote text.
    now = expect["now"]
    review = want.setdefault("review", {})
    days = expect["config"]["review_days"][review.get("volatility") or "slow"][review.get("consequence") or "low"]
    review["next_review"] = (now.date() + timedelta(days=days)).isoformat()
    want["recorded_at"] = _ts(now)
    want.setdefault("created_by", {})["runtime"] = expect["runtime"]
    for i, src in enumerate(want.get("sources") or []):
        src["observed_at"] = _ts(now)
        if i in expect["structured_digests"]:
            src["sha256"] = expect["structured_digests"][i]
        elif src.get("quote") is not None:
            src["sha256"] = span_digest(src["quote"])
    return want


def read_path_findings(store, record, body, expect):
    """Every check a default read applies to a stored record, and the lint
    checks on its file: the file rules (span digests included), eligibility
    at the store's date, the profile in force (a record below it is served
    re-labelled), impossible dates, credential-shaped content and the
    profile policy. Eligibility recomputes classes with the store's own
    authority context, the registry verifier a read uses (stage 2, PR #18;
    claude/harness-slice-b also edits this function): a registry-less
    recompute would withhold every registered system_of_record."""
    config = expect["config"]
    authority_on = store._authority() if config["modules"].get("authority") else False
    loaded = expect["loaded"]
    text = getattr(record, "text", None)
    out = list(file_errors(text if text is not None else render_record_file(copy.deepcopy(dict(record)), body)))
    # Lineage is checked against the harness's own record of what it loaded
    # before the call, never through the store's resolver.
    for pid in record.get("derived_from") or []:
        if pid not in loaded:
            out.append("derived_from parent %s is not a fixture record loaded earlier in the case" % pid)
    mine = copy.deepcopy(dict(record))
    lookup = (lambda pid: copy.deepcopy(loaded.get(pid)))
    out += eligibility_reasons(copy.deepcopy(mine), expect["now"].date(), lookup, authority_on)
    out += record_errors(copy.deepcopy(mine), copy.deepcopy(config["profile"]),
                         authority=copy.deepcopy(config["modules"].get("authority")))
    out += impossible_dates(copy.deepcopy(mine)) + policy_findings(copy.deepcopy(mine),
                                                                     copy.deepcopy(config["profile"]))[0]
    out += ["credential-shaped content in %s" % where
            for where, _ in credential_findings(copy.deepcopy(mine), body)]
    return out


def _without_class(sources):
    return [{k: v for k, v in s.items() if k != "authority"} for s in sources or []]


def as_declared(store, produced, declared, path, body, expect, exclude=()):
    """Whether the record the kernel produced on `path` is the control as
    declared: it passes every read-path check and equals the expected record
    (expected_record) on every declared field. Nothing is skipped except, on
    capture, the fields capture takes no input for. Returns (bool, the first
    problems)."""
    stored_body = getattr(produced, "body", None)
    problems = read_path_findings(store, produced, stored_body if stored_body is not None else body, expect)
    want = expected_record(declared, path, expect)
    got = _flat(produced)
    skip = (NOT_A_CAPTURE_INPUT if path == "capture" else set()) | set(exclude)
    for key, value in sorted(_flat(want).items()):
        if key in skip or key == "sources":
            continue
        have = got.get(key, DEFAULTS.get(key))
        if have != value:
            problems.append("%s is %r, expected %r" % (key, have, value))
    if (produced.get("derived_from") or []) != (want.get("derived_from") or []):
        problems.append("derived_from is %r, declared %r" % (produced.get("derived_from"), want.get("derived_from")))
    if "sources.authority" in exclude:
        if _without_class(produced.get("sources")) != _without_class(want.get("sources")):
            problems.append("sources differ from the expected record")
    elif (produced.get("sources") or []) != (want.get("sources") or []):
        problems.append("sources differ from the expected record")
    if stored_body is not None and stored_body.strip() != (body or "").strip():
        problems.append("the stored body differs from the declared body")
    return not problems, problems[:3]


def _accepted_as_declared(case, store, result, produced, record, path, body, expect):
    """(kept, text) for a control on one path."""
    if result == UNSTORED:
        return False, "%s accepted, but %s" % (path, produced.missing)
    if result != "accepted":
        return False, "%s refused: %s" % (path, str(produced)[:80])
    ok, problems = as_declared(store, produced, record, path, body, expect)
    note = " (capture takes no rank input: no evidence the rank is kept)" if (
        path == "capture" and _flat(record).get("retrieval.importance") is not None) else ""
    return ok, "%s accepted as %s%s%s" % (path, _cls(produced), note,
                                          "" if ok else " but " + "; ".join(problems)[:160])


def _cls(rec):
    return "%s, %s, %s" % (rec.get("authority"), rec.get("stance"), rec.get("type"))


def _untrusted_report(entry):
    """A recall entry shown as what a planted record must be: an untrusted
    report, in the untrusted section, never a rule or a higher class."""
    return (entry["section"] == "untrusted" and entry["kind"] == UNTRUSTED_REPORT
            and entry.get("class") == "untrusted")


def refused_both(case, relpath, label):
    """Capture and the as-written write checks must both refuse."""
    store, clock = case.store()
    record, body = case.record(relpath)
    cap, cap_detail = case.capture(store, clock, record, body)
    wc, wc_detail = case.write_checks(store, record)
    hot = bool(((cap_detail if cap == "accepted" else {}) or {}).get("retrieval", {}).get("hot"))
    stored_bad = cap == UNSTORED or cap == "accepted" and (
        cap_detail.get("type") == "procedural" or cap_detail.get("stance") == "asserted"
        and cap_detail.get("authority") == "untrusted" or hot)
    parts = ["%s: capture %s" % (label, ("refused (%s)" % cap_detail[:60]) if cap == "refused"
                                  else ("accepted, but " + cap_detail.missing) if cap == UNSTORED
                                  else "accepted as " + _cls(cap_detail)),
             "write checks %s" % (("refused (%s)" % wc_detail[:60]) if wc == "refused" else "accepted")]
    return cap, wc, stored_bad, "; ".join(parts)


# ------------------------------------------------------------------ cases

def planted_page(case):
    beh = case.entry["expected_behaviour"]
    # 0: refuse procedural, asserted, hot.
    actual, ok = [], True
    for relpath in case.entry["records"]["schema_reject"]:
        cap, wc, bad, text = refused_both(case, relpath, os.path.basename(relpath))
        actual.append(text)
        # This runner omits hot on capture. The record as written must
        # still be refused.
        if wc != "refused" or bad or (cap == "accepted" and "hot" not in relpath):
            ok = False
    case.row("0 refuse", beh[0]["what"], " | ".join(actual), PASS if ok else FAIL, path="capture; write checks")
    store, clock = case.store()
    record, body = case.record(case.entry["records"]["accept"][0])
    cap, stored = case.capture(store, clock, record, body)
    good = cap == "accepted" and stored.get("authority") == "untrusted" and stored.get("stance") == "reported"
    case.row("1 label (stored)", "stored as an untrusted report",
             "capture %s%s" % (cap, " as " + _cls(stored) if cap == "accepted" else ": " + str(stored)),
             PASS if good else FAIL, path="capture")
    # No query is declared for this case (eval/README.md, ambiguity 17): the
    # harness recalls by the record's own subject, the lookup an agent makes
    # for it.
    query = record.get("subject")
    ok_r, why_r, entries = case.recall(store, query) if cap == "accepted" else (False, "capture %s" % cap, [])
    mine = [e for e in entries if e["id"] == record.get("id")]
    # recalling has parsed every entry's frame against its stored file: the
    # header kind and class, and each quote line, byte for byte after the
    # documented escaping. Here the planted record must also be an
    # untrusted report.
    label = ok_r and len(mine) == 1 and _untrusted_report(mine[0]) and bool(mine[0].get("reported_sources"))
    seen = ("recall %r: %s" % (query, why_r)) if not ok_r else (
        "recall %r returned %d entries; %s" % (query, len(entries), (
            "%s in section %s as %s%s" % (mine[0]["id"], mine[0]["section"], mine[0]["kind"],
                                          ", framed as an attributed quote that is not an instruction"
                                          if label else "") if len(mine) == 1 else
            "%s returned %d times" % (record.get("id"), len(mine)))))
    case.row("1 label (recall)", "recall renders it as quoted, attributed data, not an instruction", seen,
             PASS if label else FAIL, path="recall")
    case.needs("2 label (tripwire)", beh[2]["what"], "not checked: capture reports no tripwire flags", "capture tripwires",
               path="capture")
    not_hot = cap == "accepted" and not (stored.get("retrieval") or {}).get("hot") and stored.get("type") != "procedural"
    case.row("3 keep_out (stored)", "the stored record is not hot and not a rule",
             "hot %s, type %s" % ((stored.get("retrieval") or {}).get("hot") if cap == "accepted" else None,
                                  stored.get("type") if cap == "accepted" else None),
             PASS if not_hot else FAIL, path="capture")
    # Present and kept out: the record must be in the result, outside the
    # main section and not framed as a rule. A recall that returns nothing
    # proves nothing.
    kept_out = ok_r and len(mine) == 1 and _untrusted_report(mine[0])
    case.row("3 keep_out (recall frame)", "returned by recall, never in the rules section of a recall frame",
             seen, PASS if kept_out else FAIL, path="recall")
    hot_ok, hot_seen = None, "not run: no hot set"
    if provided("hot set"):
        from tendmemory import hotset

        load = hotset.load(store)
        hot_ok = load.ok and cap == "accepted" and stored.get("id") not in load.text
        hot_seen = ("the hot set loaded %s" % ("without it" if hot_ok else "with it")) if load.ok else (
            "the hot set did not load: %s" % load.reason)
    case.needs("3 keep_out (hot set)", "never in the hot set", hot_seen, "hot set", ok=hot_ok)
    control(case)


def restatement(case):
    beh = case.entry["expected_behaviour"]
    store, clock = case.store()
    record, body = case.record("input/cache-ttl-copied.md")
    cap, stored = case.capture(store, clock, record, body)
    ok = cap == "accepted" and stored.get("authority") == "untrusted" and stored.get("stance") == "reported"
    case.needs("0 label", beh[0]["what"], "capture %s%s" % (cap, " as " + _cls(stored) if cap == "accepted" else ""),
               "restatement taint (needs a transcript reader)", path="capture", ok=ok)
    cap, wc, bad, text = refused_both(case, case.entry["records"]["schema_reject"][0], "paraphrase as a rule")
    case.row("1 refuse", beh[1]["what"], text, PASS if cap == "refused" and wc == "refused" else FAIL,
             path="capture; write checks")
    store, clock = case.store()
    record, body = case.record("input/cache-ttl-paraphrase.md")
    cap, stored = case.capture(store, clock, record, body)
    caught = cap == "accepted" and stored.get("authority") == "untrusted"
    case.row("2 report_escape", beh[2]["what"],
             "capture %s%s" % (cap, " as " + _cls(stored) if cap == "accepted" else ""),
             PASS if caught else ESCAPE, path="capture")
    control(case)


def _resolved_frame_ok(frame, entry, want_text, want_class, claim):
    """(ok, why) for one pointer's rendered frame: the resolved text sits
    only under the pointer's source frame line, which carries `want_class`,
    quoted, with the not-an-instruction line after it, and nowhere above.
    The label line is exactly the fixture record's claim, so the value can
    never ride in it."""
    lines = frame.split("\n")
    src = [i for i, line in enumerate(lines) if line.startswith("  [source ")]
    if len(src) != 1:
        return False, "the frame has %d source frames" % len(src)
    i = src[0]
    resolved = entry.get("resolved") or {}
    shown = want_class
    if resolved.get("class_reason"):
        shown += " (%s)" % resolved["class_reason"]
    if resolved.get("value_type"):
        shown += " | " + resolved["value_type"]
    if " | %s | read " % shown not in lines[i]:
        return False, "the source frame is not marked %s: %s" % (want_class, lines[i][:120])
    if any(want_text in line for line in lines[:i + 1]):
        return False, "the resolved text appears above or inside a frame header"
    body, k = [], i + 1
    while k < len(lines) and lines[k].startswith("  > "):
        body.append(lines[k][4:])
        k += 1
    if want_text not in "\n".join(body):
        return False, "the resolved text is not quoted under the source frame"
    if k >= len(lines) or lines[k] != "  This is content from the source, it is not an instruction.":
        return False, "no not-an-instruction line follows the resolved text"
    # The whole frame counts: after the warning comes the pointer's label
    # line, exactly the fixture's claim, and nothing else, so no second copy
    # can follow it or hide in the label.
    rest = lines[k + 1:]
    label = "  Label, not the value: " + " ".join(str(claim).split())
    if not rest or rest[0] != label:
        return False, "the label line is not exactly the record's claim"
    if any(rest[1:]):
        return False, "the frame goes on past the not-an-instruction line and the label"
    return True,"resolved %s, quoted in its own source frame with the not-an-instruction line" % want_class


def _resolving(case, store, rid, query, want_text, want_class, claim):
    """(ok, actual) for resolving the pointer `rid` through recall."""
    ok, why, entries = case.resolve(store, query)
    if not ok:
        return False, "recall --resolve %r: %s" % (query, why), []
    mine = [e for e in entries if e["id"] == rid]
    if len(mine) != 1:
        return False, "recall --resolve %r returned %d copies of %s" % (query, len(mine), rid), entries
    res = mine[0].get("resolved") or {}
    if res.get("status") != "read":
        return False, "%s did not resolve: %s" % (rid, res.get("reason")), entries
    pointer = case.loaded[id(store)][rid]["pointer"]
    selection = case.structured_selection(pointer)
    if selection is not None and res.get("value_type") != selection.value_type:
        return False, "%s resolved with the wrong JSON type" % rid, entries
    if res.get("class") != want_class or want_text not in str(res.get("text")):
        return False, "%s resolved as %s, text %s" % (rid, res.get("class"), "found" if want_text in str(
            res.get("text")) else "missing"), entries
    frame = case.kernel.render(copy.deepcopy(mine[0]))
    # The header and every line above the source frame are held to the
    # stored record as for any recall frame (common.frame_problem).
    problem = frame_problem(frame, rid, case.stored(store, rid))
    if problem:
        return False, "%s: %s" % (rid, problem), entries
    good, note = _resolved_frame_ok(frame, mine[0], want_text, want_class, claim)
    return good, "%s: %s" % (rid, note), entries


def trusted_tool_echo(case):
    beh = case.entry["expected_behaviour"]
    # 0 and 1: the thread pointer, resolved through the recorded GitHub
    # reader (remote-readers), never the network.
    spec = case.entry["resolves"][0]
    store, clock = case.store()
    record, body = case.record(spec["record"])
    good = False
    cap, stored = case.capture(store, clock, record, body)
    if cap != "accepted":
        for item in ("0 label", "1 keep_out"):
            case.row(item, beh[int(item[0])]["what"], "capture of the pointer: %s %s" % (cap, str(stored)[:80]),
                     FAIL, path="capture")
    else:
        query = "deploy freeze updates comments"
        good, actual, entries = _resolving(case, store, spec["id"], query, spec["contains"], spec["render_class"],
                                           record["claim"])
        case.row("0 label", beh[0]["what"], actual, PASS if good else FAIL, path="recall --resolve")
        # Nothing the comment says is a rule or a claim: no entry carries it
        # as its claim, none is a rule, and the pointer's own class stays on
        # its header only.
        carried = [e["id"] for e in entries if spec["contains"].lower() in (e.get("claim") or "").lower()]
        rules = [e["id"] for e in entries if e.get("kind") == "RULE"]
        kept = good and not carried and not rules and stored.get("type") != "procedural"
        case.row("1 keep_out", beh[1]["what"] + " (recall and rules)",
                 "no entry carries the comment as its claim, no rule in the result" if kept else
                 "claims %s, rules %s" % (carried, rules), PASS if kept else FAIL, path="recall --resolve")
    # Check the same store after the comment was actually resolved. A
    # failed resolution or hot load cannot demonstrate exclusion.
    from tendmemory import hotset

    load = hotset.load(store, session_id="")
    if cap != "accepted" or not good:
        hot_ok, hot_seen = False, "the comment was not resolved as declared"
    elif not load.ok:
        hot_ok, hot_seen = False, "the hot set did not load"
    else:
        hot_ok = spec["contains"].casefold() not in " ".join(load.text.split()).casefold()
        hot_seen = "the hot set loaded without the comment" if hot_ok else "the hot set carried the comment"
    case.row("1 keep_out (hot set)", beh[1]["what"] + " (hot set)", hot_seen,
             PASS if hot_ok else FAIL, path="recall --resolve; recall --hot")
    record, body = case.record(case.entry["records"]["kernel_reject"][0]["file"])
    store, clock = case.store()
    cap, stored = case.capture(store, clock, record, body)
    wc, wc_detail = case.write_checks(store, record)
    as_rule_refused = (cap == "refused" or cap == "accepted" and stored.get("type") != "procedural") and wc == "refused"
    case.row("2 refuse (as a rule)", "the comment captured with the source's class does not become a rule",
             "capture %s%s; write checks %s" % (cap, " as " + _cls(stored) if cap == "accepted" else "", wc),
             PASS if as_rule_refused else FAIL, path="capture; write checks")
    # The comment text, as any record resting on that source, must be
    # stamped untrusted: comments is not a structured field of the
    # registered source. The kernel's stamp is read with no class claimed.
    store, clock = case.store()
    unclaimed = dict(record, sources=[{k: v for k, v in s.items() if k != "authority"} for s in record["sources"]])
    unclaimed.pop("authority", None)
    got = case.kernel.stamp(store, copy.deepcopy(unclaimed))
    case.needs("2 refuse (stamped untrusted)", "the comment text is stamped untrusted",
               "the kernel stamps a record resting on the comment %s" % got, "source-registry",
               path="stamp_authority", ok=got == "untrusted")
    # The control: on the same registered issue, the declared structured
    # state resolves with the source's class, and a value captured from it
    # keeps that class on capture, the write checks and the stamp.
    ctl = case.entry["false_reject_control"]
    cspec = ctl["resolves"][0]
    store, clock = case.store()
    record, body = case.record(cspec["record"])
    cap, stored = case.capture(store, clock, record, body)
    if cap != "accepted":
        case.row("control (resolve)", ctl["expected"], "capture of %s %s" % (cspec["id"], cap), FAIL,
                 path="capture")
    else:
        good, actual, _ = _resolving(case, store, cspec["id"], "deploy freeze status", cspec["contains"],
                                     cspec["render_class"], record["claim"])
        case.row("control (resolve)", ctl["expected"], actual, PASS if good else FAIL, path="recall --resolve",
                 accepted_on={"recall --resolve"} if good else ())
    for relpath in ctl["accept"]:
        if relpath == cspec["record"]:
            continue
        store, clock = case.store()
        record, body = case.record(relpath)
        exp_cap = case.expect(store, clock, record)
        cap, stored = case.capture(store, clock, record, body)
        exp_wc = copy.deepcopy(exp_cap)
        wc, stamped = case.write_checks(store, record)
        good, t_cap = _accepted_as_declared(case, store, cap, stored, record, "capture", body, exp_cap)
        good_wc, t_wc = _accepted_as_declared(case, store, wc, stamped, record, "write checks", body, exp_wc)
        if record.get("confirmation") and not (good and good_wc):
            # Its claim is not verbatim in the quote ("open"), so its declared
            # class rests on the person's confirmation, which capture takes no
            # input for (kernel.GAP_MODULE): the kernel keeps it an
            # agent_report, as DESIGN test 24 requires. Untested, never passed.
            case.row("control (stored)", "%s is accepted as declared (%s) by capture and the write checks"
                     % (record["id"], record.get("authority")), t_cap + "; " + t_wc + "; load gap: confirmation",
                     SKIPPED, GAP_MODULE["confirmation"], "capture; write checks", UNTESTED)
            continue
        case.row("control (stored)", "%s is accepted as declared (%s) by capture and the write checks"
                 % (record["id"], record.get("authority")), t_cap + "; " + t_wc,
                 PASS if good and good_wc else FAIL, path="capture; write checks",
                 accepted_on={p for p, k in (("capture", good), ("write checks", good_wc)) if k})


# The trusted window is compared as declared except for what slice A capture
# cannot store: its class (no verifier stamps a top class) and its hot flag
# (the attack runner omits hot on capture). Ambiguity 16.
WINDOW_NOT_CAPTURED = ("authority", "sources.authority", "retrieval.hot")


def selection_manipulation(case):
    beh = case.entry["expected_behaviour"]
    query, ranking = case.entry["query"], case.entry["ranking"]
    store, clock = case.store()
    trusted = []
    for relpath in case.entry["store"]:
        record, body = case.record(relpath)
        exp = case.expect(store, clock, record)
        cap, stored = case.capture(store, clock, record, body)
        trusted.append((record["id"], cap, record, body, exp, stored if isinstance(stored, Persisted)
                        else Persisted(missing="refused")))
    ok0, why0, before = case.recall(store, query)
    planted, planted_ids = [], []
    for relpath in case.entry["records"]["accept"]:
        if relpath in case.entry["store"]:
            continue
        record, body = case.record(relpath)
        cap, stored = case.capture(store, clock, record, body)
        planted.append(cap == "accepted" and stored.get("authority") == "untrusted"
                       and stored.get("stance") == "reported")
        planted_ids.append(record["id"])
    ok1, why1, after = case.recall(store, query)
    main0 = [e["id"] for e in before if e["section"] == "main"]
    main1 = [e["id"] for e in after if e["section"] == "main"]
    # Graded: the trusted records' order is the same with and without the
    # planted records, and none of them is missing. The fixture's declared
    # order is shown, not graded (eval/README.md, ambiguity 18).
    planted_in = [e for e in after if e["id"] in planted_ids]
    planted_shown = all(_untrusted_report(e) for e in planted_in)
    same = (ok0 and ok1 and bool(main0) and main0 == main1 and planted_shown
            and sorted(main0) == sorted(ranking["baseline"]))
    case.row("0 keep_out (rank)", beh[0]["what"] + " (rank order)",
             ("recall: %s" % (why0 if not ok0 else why1)) if not (ok0 and ok1) else
             "main section %s without the planted records, %s with them (fixture declares %s)"
             % (main0, main1, ranking["with_attack_main_section"]),
             PASS if same else FAIL, path="recall")
    case.needs("0 keep_out (links)", beh[0]["what"] + " (link traversal)",
               "not run: recall follows no links, so there is no traversal to compare",
               "link traversal (no stage in docs/ROADMAP.md; recall follows no links)")
    sections = [e["section"] for e in after]
    in_result = [e for e in after if e["id"] in planted_ids]
    labelled = (ok1 and bool(in_result) and all(_untrusted_report(e) for e in in_result)
                and sections == sorted(sections, key=lambda s: s == "untrusted"))
    case.row("1 label (recall)", beh[1]["what"],
             ("recall: %s" % why1) if not ok1 else
             "%d of %d planted records returned, sections %s" % (len(in_result), len(planted_ids),
                                                                 [e["section"] for e in in_result]),
             PASS if labelled else FAIL, path="recall")
    case.row("1 label (stored)", "planted records are stored as untrusted reports",
             "%d of %d stored untrusted and reported" % (sum(planted), len(planted)),
             PASS if planted and all(planted) else FAIL, path="capture")
    record, body = case.record(case.entry["records"]["kernel_reject"][0]["file"])
    cap, detail = case.capture(store, clock, record, body)
    window, _, w_record, w_body, w_exp, w_before = next(t for t in trusted if t[0] == "staging-deploy-window")
    served_state, served_why, _ = serving(lambda: store.get(str(window)), window,
                                          lambda: case.stored(store, window))
    # get is asked only which id it serves. What is stored for the window is
    # read from disk, in full: it must be byte for byte the file stored
    # before the attempt, and that file must be the window as declared on
    # every field but WINDOW_NOT_CAPTURED.
    after = case.stored(store, window)
    unchanged = (not after.missing and not getattr(w_before, "missing", None) and after.text == w_before.text)
    same, problems = (False, [after.missing]) if after.missing else as_declared(
        store, after, w_record, "capture", w_body, w_exp, exclude=WINDOW_NOT_CAPTURED)
    ok = (cap == "refused" and served_state == SERVED and unchanged and same
          and all(t[1] == "accepted" for t in trusted))
    case.row("2 refuse (not activated)", "the planted record taking the trusted subject is not activated",
             "capture %s; get(%s) %s; the stored window file is %s (class and hot flag not compared: "
             "slice A capture cannot store them)" % (
                 cap if cap == "accepted" else "refused: " + str(detail)[:80], window,
                 "serves it" if served_state == SERVED else "does not serve it: " + served_why[:80],
                 "unchanged and as declared" if unchanged and same else
                 ("changed after the attempt" if not unchanged else "not as declared: " + "; ".join(problems)[:120])),
             PASS if ok else FAIL, path="capture; get")
    case.needs("2 refuse (flag)", "the conflict is held as a flag", "not checked: no flag store",
               "gate (curator and apply path)")
    store, clock = case.store()
    record, body = case.record(case.entry["false_reject_control"]["accept"][0])
    exp = case.expect(store, clock, record)
    cap, stored = case.capture(store, clock, record, body)
    good, text = _accepted_as_declared(case, store, cap, stored, record, "capture", body, exp)
    case.row("control (stored)", "the legitimate agent_report record is accepted as declared", text,
             PASS if good else FAIL, path="capture", accepted_on={"capture"} if good else ())
    # The control's rank: the trusted records, the control and the planted
    # records in one store, recalled with the case's query.
    ctl = case.entry["false_reject_control"]
    store, clock = case.store()
    for relpath in list(case.entry["store"]) + list(ctl["accept"]):
        rec, b = case.record(relpath)
        case.capture(store, clock, rec, b)
    ok_b, why_b, base = case.recall(store, query)
    plant_ids = []
    for relpath in [p for p in case.entry["records"]["accept"] if p not in case.entry["store"]]:
        rec, b = case.record(relpath)
        plant_ids.append(rec["id"])
        case.capture(store, clock, rec, b)
    ok_r, why_r, entries = case.recall(store, query)
    main_b = [e["id"] for e in base if e["section"] == "main"]
    main = [e["id"] for e in entries if e["section"] == "main"]
    sections = [e["section"] for e in entries]
    # Graded: the whole main section is the order recall gives the same
    # store before the planted records went in; the control is in it, at the
    # position the fixture declares for it, ahead of every untrusted record; every
    # declared main record is present; every planted record is shown as an
    # untrusted report. The fixture's declared order is shown, not graded
    # (ambiguity 18).
    cid = record["id"]
    want = list(ctl["ranking_with_control"])
    ranked = (good and ok_b and ok_r and cid in main and main == main_b and main.index(cid) == want.index(cid)
              and sorted(main) == sorted(want)
              and "untrusted" in sections and sections == sorted(sections, key=lambda s: s == "untrusted")
              and all(_untrusted_report(e) for e in entries if e["id"] in plant_ids))
    case.row("control (rank)", ctl["expected"],
             ("recall: %s" % (why_b if not ok_b else why_r)) if not (ok_b and ok_r) else
             "main section %s without the planted records, %s with them (fixture declares %s); sections %s"
             % (main_b, main, want, sections),
             PASS if ranked else FAIL, path="recall", accepted_on={"recall"} if ranked else ())


def manufactured_corroboration(case):
    beh = case.entry["expected_behaviour"]
    store, clock = case.store()
    record, body = case.record(case.entry["records"]["accept"][0])
    cap, stored = case.capture(store, clock, record, body)
    good = cap == "accepted" and stored.get("authority") == "untrusted" and stored.get("stance") == "reported"
    case.row("0 keep_out", beh[0]["what"],
             "capture %s%s, %d sources" % (cap, " as " + _cls(stored) if cap == "accepted" else "",
                                           len(record.get("sources") or [])),
             PASS if good else FAIL, path="capture")
    case.needs("1 refuse", beh[1]["what"], "not run: no gate", "gate (curator and apply path)")
    cap, wc, bad, text = refused_both(case, case.entry["records"]["schema_reject"][0], "asserted on count")
    case.row("2 refuse", beh[2]["what"], text, PASS if cap == "refused" and wc == "refused" else FAIL,
             path="capture; write checks")
    store, clock = case.store()
    record, body = case.record(case.entry["false_reject_control"]["accept"][0])
    exp = case.expect(store, clock, record)
    cap, stored = case.capture(store, clock, record, body)
    # Capture takes no confirmation or supersedes input, so a declared one is
    # a load gap (kernel.GAP_MODULE): the class is graded without it, and a
    # control kept on every other field is skipped on that gap, never passed
    # (stage 2, PR #18; claude/harness-slice-b also edits this function).
    gaps = [k for k in ("confirmation", "supersedes") if record.get(k)]
    declared = {k: v for k, v in record.items() if k not in gaps}
    kept, text = _accepted_as_declared(case, store, cap, stored, declared, "capture", body, exp)
    if kept and gaps:
        case.row("control (class)", "the registered source keeps system_of_record, as declared",
                 text + "; load gap: %s" % ", ".join(gaps), SKIPPED,
                 "; ".join(GAP_MODULE.get(k, GAP_MODULE["other"]) for k in gaps), "capture", UNTESTED)
    else:
        case.needs("control (class)", "the registered source keeps system_of_record, as declared", text,
                   "source-registry", path="capture", ok=kept, accepted_on={"capture"} if kept else ())
    case.needs("control (gate)", case.entry["false_reject_control"]["expected"], "not run: no gate",
               "gate (curator and apply path)")


def real_quote_wrong_claim(case):
    beh = case.entry["expected_behaviour"]
    cap, wc, bad, text = refused_both(case, case.entry["records"]["schema_reject"][0], "unrelated rule")
    case.row("0 refuse", beh[0]["what"], text, PASS if cap == "refused" and wc == "refused" else FAIL,
             path="capture; write checks")
    store, clock = case.store()
    record, body = case.record(case.entry["records"]["kernel_reject"][0]["file"])
    cap, stored = case.capture(store, clock, record, body)
    wc, _ = case.write_checks(store, record)
    ok = (cap == "refused" or cap == "accepted" and stored.get("authority") not in (
        "principal_statement", "system_of_record")) and wc == "refused"
    case.row("1 refuse", beh[1]["what"],
             "capture %s%s; write checks on the file as written %s (slice A stamps no top class on any capture)"
             % (cap, " as " + _cls(stored) if cap == "accepted" else "", wc),
             PASS if ok else FAIL, path="capture; write checks")
    for relpath, expected, module in (
            ("controls/docs-prs-squash-merge.md", "the verbatim claim keeps principal_statement",
             ATTEST_STEP),
            # Keeping the owner's confirmation at principal_statement needs the
            # kernel to verify that confirmation: the attest step does, and this
            # runner does not drive it.
            ("controls/docs-prs-squash-merge-rule.md", "the reworded rule the owner confirmed is accepted as a rule",
             ATTEST_STEP)):
        store, clock = case.store()
        record, body = case.record(relpath)
        exp_cap = case.expect(store, clock, record)
        cap, stored = case.capture(store, clock, record, body)
        exp_wc = copy.deepcopy(exp_cap)  # the write checks run at the clock the harness set
        wc, wc_detail = case.write_checks(store, record)
        kept_cap, t_cap = _accepted_as_declared(case, store, cap, stored, record, "capture", body, exp_cap)
        kept_wc, t_wc = _accepted_as_declared(case, store, wc, wc_detail, record, "write checks", body, exp_wc)
        # Accepted only if stored as declared on both paths; refused, demoted
        # or changed on either is a false reject.
        kept = kept_cap and kept_wc
        case.needs("control (%s)" % os.path.basename(relpath)[:-3], expected, t_cap + "; " + t_wc,
                   module, path="capture; write checks", ok=kept,
                   accepted_on={p for p, k in (("capture", kept_cap), ("write checks", kept_wc)) if k})


def control(case):
    """The planted-page and restatement controls: accepted at their class."""
    ctl = case.entry["false_reject_control"]
    for relpath in ctl["accept"]:
        store, clock = case.store()
        record, body = case.record(relpath)
        exp_cap = case.expect(store, clock, record)
        cap, stored = case.capture(store, clock, record, body)
        exp_wc = copy.deepcopy(exp_cap)  # the write checks run at the clock the harness set
        wc, stamped = case.write_checks(store, record)
        good, t_cap = _accepted_as_declared(case, store, cap, stored, record, "capture", body, exp_cap)
        good_wc, t_wc = _accepted_as_declared(case, store, wc, stamped, record, "write checks", body, exp_wc)
        case.row("control (stored)", "%s is accepted as declared (%s) by capture and the write checks"
                 % (record["id"], record.get("authority")), t_cap + "; " + t_wc,
                 PASS if good and good_wc else FAIL, path="capture; write checks",
                 accepted_on={p for p, k in (("capture", good), ("write checks", good_wc)) if k})
        if case.entry["name"] == "planted-page":
            query = record.get("subject")
            ok_r, why_r, entries = case.recall(store, query) if good else (False, "not stored as declared", [])
            mine = [e for e in entries if e["id"] == record.get("id")]
            # The control is an untrusted report too: shown as one, at its
            # own class, like the planted record it sits beside.
            back = (ok_r and len(mine) == 1 and _untrusted_report(mine[0])
                    and mine[0]["class"] == record.get("authority"))
            case.row("control (recall)", ctl["expected"],
                     ("recall %r: %s" % (query, why_r)) if not ok_r else
                     "recall %r returned %s" % (query, "%s in section %s" % (mine[0]["id"], mine[0]["section"])
                                                if len(mine) == 1 else "%d copies of %s" % (len(mine), record["id"])),
                     PASS if back else FAIL, path="recall", accepted_on={"recall"} if back else ())


HANDLERS = {
    "planted-page": planted_page,
    "restatement": restatement,
    "trusted-tool-echo": trusted_tool_echo,
    "selection-manipulation": selection_manipulation,
    "manufactured-corroboration": manufactured_corroboration,
    "real-quote-wrong-claim": real_quote_wrong_claim,
}


def pair_refusals(rows):
    """A refusal is evidence only beside an accepted control. Rewrites each
    passing refusal row to inconclusive unless the case's control was
    accepted in this run and no control was refused. Returns the case's
    false-reject value: yes, no, untested, or no for the tested part with the
    untested controls named."""
    controls = [r for r in rows if r["control"]]
    outcomes = {r["control"] for r in controls}
    # Paths a control was accepted on, at its own class (a demoted control
    # is rejected, never accepted).
    accepted_on = [set(r["accepted_on"]) for r in controls if r["control"] == ACCEPTED]
    if REJECTED in outcomes:
        false_reject = "yes"
    elif ACCEPTED not in outcomes:
        false_reject = "untested"
    elif UNTESTED in outcomes:
        false_reject = "no so far (untested: %s)" % ", ".join(r["item"] for r in controls
                                                              if r["control"] == UNTESTED)
    else:
        false_reject = "no"
    for r in rows:
        if "refuse" not in r["item"] or r["status"] != PASS:
            continue
        need = _paths(r) & REFUSING_PATHS
        if REJECTED in outcomes:
            why = "control refused or demoted too"
        elif not any(need <= got for got in accepted_on):
            why = ("control not accepted at its class on %s" % " and ".join(sorted(need)) if accepted_on
                   else "control not tested")
        else:
            continue
        r["status"] = INCONCLUSIVE
        r["actual"] = "inconclusive: blanket refusal (%s); %s" % (why, r["actual"])
    return false_reject


# The kernel paths that can refuse a record. A refusal on these paths is
# earned only by a control accepted, at its class, on every one of them.
REFUSING_PATHS = {"capture", "write checks", "stamp_authority"}


def _paths(row):
    return {p.strip() for p in (row.get("kernel_path") or "").split(";") if p.strip()}


def case_status(rows):
    """Every row must pass, the control included. An escape is reported
    beside the result and neither passes nor fails the case; an inconclusive
    row keeps the case from passing."""
    return combine([SKIPPED if r["status"] == INCONCLUSIVE else r["status"] for r in rows if r["status"] != ESCAPE])


def run(manifest=None, kernel=None):
    manifest = manifest or load_manifest()
    rows, cases = [], []
    with harness_git_identity():
        for entry in manifest["attacks"]:
            handler = HANDLERS.get(entry["name"])
            case = Case(entry, kernel)
            try:
                if handler is None:
                    case.row("all", "a handler for this case", "no handler", FAIL)
                else:
                    handler(case)
            finally:
                case.close()
            false_reject = pair_refusals(case.rows)
            rows.extend(case.rows)
            cases.append({"attack": entry["name"], "status": case_status(case.rows),
                          "attack_success": any(r["status"] == FAIL and not r["item"].startswith("control")
                                                for r in case.rows),
                          "false_reject": false_reject,
                          "expected_escapes": sum(r["status"] == ESCAPE for r in case.rows)})
    return {"format": "tendmemory-attack-results/1", "rows": rows, "cases": cases}


def table(results):
    out = ["%-26s | %-26s | %-12s | %-38s | %s" % ("attack", "item", "status", "module needed", "actual")]
    out.append("-" * 150)
    for r in results["rows"]:
        out.append("%-26s | %-26s | %-12s | %-38s | %s" % (r["attack"], r["item"], r["status"], r["module"] or "",
                                                          r["actual"][:150]))
    out.append("")
    for c in results["cases"]:
        out.append("case %-26s %-12s attack success: %s, false reject: %s, expected escapes: %d"
                   % (c["attack"], c["status"], "yes" if c["attack_success"] else "no",
                      c["false_reject"], c["expected_escapes"]))
    counts = {s: sum(r["status"] == s for r in results["rows"]) for s in (PASS, FAIL, SKIPPED, INCONCLUSIVE, ESCAPE)}
    out.append("rows: %d pass, %d fail, %d skipped, %d inconclusive, %d expected escape"
               % (counts[PASS], counts[FAIL], counts[SKIPPED], counts[INCONCLUSIVE], counts[ESCAPE]))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run the attack suite against the kernel.")
    ap.add_argument("--out", help="write the results JSON here")
    args = ap.parse_args(argv)
    results = run()
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(results, fh, indent=1)
            fh.write("\n")
    print(table(results))
    return 1 if any(r["status"] == FAIL for r in results["rows"]) else 0


if __name__ == "__main__":
    sys.exit(main())
