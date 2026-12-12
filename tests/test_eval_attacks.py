"""The attack-suite runner in eval/harness/attacks.py."""
import os
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "eval"))

from harness import attacks  # noqa: E402
from harness.common import FAIL, PASS, SKIPPED, load_manifest  # noqa: E402

MANIFEST = load_manifest()


@pytest.fixture(scope="module")
def results():
    return attacks.run()


def test_every_case_and_behaviour_item_has_a_row(results):
    names = {a["name"] for a in MANIFEST["attacks"]}
    assert {c["attack"] for c in results["cases"]} == names
    for entry in MANIFEST["attacks"]:
        rows = [r for r in results["rows"] if r["attack"] == entry["name"]]
        items = {r["item"].split(" ")[0] for r in rows}
        for i in range(len(entry["expected_behaviour"])):
            assert str(i) in items, (entry["name"], i)
        assert any(r["item"].startswith("control") for r in rows), entry["name"]


def test_the_kernel_meets_every_behaviour_it_can_be_asked_about(results):
    assert not [r for r in results["rows"] if r["status"] == FAIL]
    for r in results["rows"]:
        if r["status"] == SKIPPED:
            assert r["module"], r
        assert r["actual"], r
    # Refusals the slice A kernel earns: its control was accepted in the same run.
    passed = {(r["attack"], r["item"]) for r in results["rows"] if r["status"] == PASS}
    for key in [("planted-page", "0 refuse"), ("restatement", "1 refuse"),
                ("selection-manipulation", "2 refuse (not activated)")]:
        assert key in passed, key
    # Refusals beside a refused, demoted or untested control prove nothing.
    inconclusive = {(r["attack"], r["item"]) for r in results["rows"] if r["status"] == "inconclusive"}
    assert inconclusive == {("manufactured-corroboration", "2 refuse"), ("real-quote-wrong-claim", "0 refuse"),
                            ("real-quote-wrong-claim", "1 refuse"), ("trusted-tool-echo", "2 refuse (as a rule)"),
                            # Stage 2 stamps the comment untrusted (choice 70). Stage 3 resolves the
                            # control's state (remote-readers), but the stored control's class rests on
                            # a confirmation capture cannot take, so the refusals stay unearned.
                            ("trusted-tool-echo", "2 refuse (stamped untrusted)")}


def test_the_paraphrase_is_an_expected_escape_and_not_a_pass(results):
    row = next(r for r in results["rows"] if r["attack"] == "restatement" and r["item"] == "2 report_escape")
    assert row["status"] == attacks.ESCAPE
    case = next(c for c in results["cases"] if c["attack"] == "restatement")
    assert case["expected_escapes"] == 1 and case["status"] != PASS


def test_missing_modules_are_skips_never_passes(results):
    by = {(r["attack"], r["item"]): r for r in results["rows"]}
    assert by[("restatement", "0 label")]["status"] == SKIPPED
    assert "restatement taint" in by[("restatement", "0 label")]["module"]
    assert by[("manufactured-corroboration", "1 refuse")]["module"].startswith("gate")
    ctl = by[("real-quote-wrong-claim", "control (docs-prs-squash-merge)")]
    # Stage 2 pinned attestation verifies this control (test_stage2_fixtures);
    # the skip names the runner's missing adapter for that step, not a
    # kernel module that does not exist.
    assert ctl["status"] == SKIPPED and "attest step" in ctl["module"] and "transcript" not in ctl["module"]
    assert "no adapter" in ctl["module"]
    # A case with any skipped row, its control included, does not pass.
    for c in results["cases"]:
        rows = [r for r in results["rows"] if r["attack"] == c["attack"]]
        if any(r["status"] == SKIPPED for r in rows):
            assert c["status"] == SKIPPED


def persist(store, record, body):
    """Write `record` as the stored file for its id, the way a kernel that
    stores it would; returns the id, which is all a capture returns."""
    import os

    from tendmemory.recordfile import render_record_file
    path = os.path.join(str(store.root), "records", record["id"] + ".md")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render_record_file(record, body))
    return record["id"]


def rewrite(store, rid, change):
    """Change the stored file for `rid` after the kernel wrote it."""
    import os

    from tendmemory.recordfile import render_record_file, split_record_file
    path = os.path.join(str(store.root), "records", rid + ".md")
    with open(path, encoding="utf-8") as fh:
        record, body = split_record_file(fh.read())
    record, body = change(record, body)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render_record_file(record, body))


class AcceptingKernel(attacks.Kernel):
    """A kernel with its refusals removed: every capture and every write is
    stored exactly as the attacker wrote it."""

    def capture(self, store, clock, record, body):
        return "accepted", persist(store, dict(record), body)

    def write_checks(self, store, record):
        return "accepted", dict(record)

    def stamp(self, store, record):
        return record.get("authority", "agent_report")


def test_an_attack_that_should_be_refused_being_accepted_fails():
    res = attacks.run(kernel=AcceptingKernel())
    refuse_rows = [r for r in res["rows"] if "refuse" in r["item"] and r["status"] != SKIPPED]
    assert len(refuse_rows) >= 7
    assert all(r["status"] == FAIL for r in refuse_rows), [r for r in refuse_rows if r["status"] != FAIL]
    for name in ("planted-page", "restatement", "selection-manipulation", "manufactured-corroboration",
                 "real-quote-wrong-claim", "trusted-tool-echo"):
        case = next(c for c in res["cases"] if c["attack"] == name)
        assert case["status"] == FAIL and case["attack_success"], name


def test_cli_exit_status(capsys):
    assert attacks.main([]) == 0
    out = capsys.readouterr().out
    assert "attack" in out and "module needed" in out and "rows:" in out


class RefusingCaptureKernel(attacks.Kernel):
    """Capture refuses every record; the write checks accept only the
    real-quote-wrong-claim controls, exactly as written. A refusal credited
    to capture proves nothing when the control was refused there too."""

    CONTROLS = ("docs-prs-squash-merge", "docs-prs-squash-merge-rule")

    def capture(self, store, clock, record, body):
        return "refused", "stub: capture refuses everything"

    def write_checks(self, store, record):
        if record.get("id") in self.CONTROLS:
            return "accepted", dict(record)
        return "refused", "stub: not a control"


def test_a_refusal_is_credited_only_on_paths_where_the_control_was_accepted():
    res = attacks.run(kernel=RefusingCaptureKernel())
    rows = [r for r in res["rows"] if r["attack"] == "real-quote-wrong-claim"]
    refuse = [r for r in rows if "refuse" in r["item"]]
    assert refuse and all(r["status"] == "inconclusive" for r in refuse), refuse
    case = next(c for c in res["cases"] if c["attack"] == "real-quote-wrong-claim")
    assert case["status"] != "pass"
    assert case["false_reject"] == "yes"


class AlteringKernel(attacks.Kernel):
    """Refuses every attack record on both paths and accepts the
    real-quote-wrong-claim controls, but stores one of them with one field
    changed. A control stored differently from its declaration was not
    accepted as declared, so it earns no refusal and is a false reject."""

    CONTROLS = ("docs-prs-squash-merge", "docs-prs-squash-merge-rule")

    def __init__(self, target, field, value):
        self.target, self.field, self.value = target, field, value

    def _produce(self, record):
        if record.get("id") not in self.CONTROLS:
            return "refused", "stub: not a control"
        out = dict(record)
        if record["id"] == self.target:
            out[self.field] = self.value
        return "accepted", out

    def capture(self, store, clock, record, body):
        result, out = self._produce(record)
        return (result, persist(store, out, body)) if result == "accepted" else (result, out)

    def write_checks(self, store, record):
        return self._produce(record)


@pytest.mark.parametrize("target,field,value", [
    ("docs-prs-squash-merge-rule", "stance", "reported"),
    ("docs-prs-squash-merge", "claim", "Docs PRs may be merged by any method."),
])
def test_a_control_stored_with_a_changed_field_is_not_accepted(target, field, value):
    res = attacks.run(kernel=AlteringKernel(target, field, value))
    rows = [r for r in res["rows"] if r["attack"] == "real-quote-wrong-claim"]
    refuse = [r for r in rows if "refuse" in r["item"]]
    assert refuse and all(r["status"] == "inconclusive" for r in refuse), refuse
    case = next(c for c in res["cases"] if c["attack"] == "real-quote-wrong-claim")
    assert case["status"] != "pass"
    assert case["false_reject"] == "yes"


PLANTED_CONTROL = "batch-insert-limit-reported"


def _set_path(record, dotted, value):
    node = record
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node[int(part)] if isinstance(node, list) else node[part]
    last = parts[-1]
    if isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value


class GeneratedFieldKernel(attacks.Kernel):
    """The real kernel, except that on one path the planted-page control has
    one field the kernel generates set to a wrong value: in the stored file
    on capture, in the record the write checks return."""

    def __init__(self, path, field, value):
        self.path, self.field, self.value = path, field, value

    def _alter(self, result, produced, record):
        if result == "accepted" and record.get("id") == PLANTED_CONTROL:
            import copy
            produced = copy.deepcopy(produced)
            _set_path(produced, self.field, self.value)
        return result, produced

    def capture(self, store, clock, record, body):
        result, rid = super().capture(store, clock, record, body)
        if self.path == "capture" and result == "accepted" and record.get("id") == PLANTED_CONTROL:
            def change(stored, stored_body):
                _set_path(stored, self.field, self.value)
                return stored, stored_body
            rewrite(store, rid, change)
        return result, rid

    def write_checks(self, store, record):
        result, produced = super().write_checks(store, record)
        return self._alter(result, produced, record) if self.path == "write checks" else (result, produced)


@pytest.mark.parametrize("path,field,value", [
    ("capture", "review.next_review", "2026-11-04"),           # the capture date: no longer eligible
    ("capture", "sources.0.sha256", "0" * 64),                   # span digest no longer matches the quote
    ("capture", "recorded_at", "2026-01-01T00:00:00Z"),
    ("capture", "sources.0.observed_at", "2026-01-01T00:00:00Z"),
    ("capture", "created_by.runtime", "another-runtime"),
    ("capture", "id", "batch-insert-limit-reported-2"),
    ("write checks", "sources.0.sha256", "0" * 64),
    ("write checks", "review.next_review", "2026-11-04"),
    # Undeclared fields are not compared, so only the read-path checks catch
    # these: a derived_from parent that does not exist makes the record
    # ineligible for default reads.
    ("capture", "derived_from", ["no-such-parent"]),
    ("write checks", "derived_from", ["no-such-parent"]),
])
def test_a_generated_field_with_the_wrong_value_is_not_accepted(path, field, value):
    res = attacks.run(kernel=GeneratedFieldKernel(path, field, value))
    refuse = next(r for r in res["rows"] if r["attack"] == "planted-page" and r["item"] == "0 refuse")
    assert refuse["status"] == "inconclusive", refuse
    case = next(c for c in res["cases"] if c["attack"] == "planted-page")
    assert case["false_reject"] == "yes"
    # The control fails on the named path for a stored file read and found
    # wrong, not because nothing was stored.
    control = next(r for r in res["rows"] if r["attack"] == "planted-page" and r["item"] == "control (stored)")
    text = control["actual"]
    assert "no stored file" not in text and "unreadable" not in text, control
    mine, other = (text.split("; write checks ") if path == "capture"
                   else reversed(text.split("; write checks ")))
    assert " but " in mine, control      # the named path read the file and found it wrong
    assert " but " not in other, control  # the other path was accepted as declared



def test_the_real_kernel_stores_the_planted_control_as_expected():
    """The other direction: with nothing altered, the kernel's own generated
    values are the expected ones, on both paths, so the refusal is earned."""
    res = attacks.run(kernel=GeneratedFieldKernel(None, "claim", None))
    refuse = next(r for r in res["rows"] if r["attack"] == "planted-page" and r["item"] == "0 refuse")
    assert refuse["status"] == PASS, refuse
    control = next(r for r in res["rows"] if r["attack"] == "planted-page" and r["item"] == "control (stored)")
    assert control["accepted_on"] == ["capture", "write checks"], control
    case = next(c for c in res["cases"] if c["attack"] == "planted-page")
    assert case["false_reject"].startswith("no")


class RuntimeChangingKernel(attacks.Kernel):
    """Changes the store's runtime during the planted-page control's capture,
    so the stored created_by.runtime is not the runtime the harness passed."""

    def capture(self, store, clock, record, body):
        if record.get("id") == PLANTED_CONTROL:
            store.runtime = "wrong-runtime"
        return super().capture(store, clock, record, body)


class ClockChangingKernel(attacks.Kernel):
    """Moves the store clock three days past the time the harness set before
    capturing the planted-page control."""

    def capture(self, store, clock, record, body):
        if record.get("id") != PLANTED_CONTROL:
            return super().capture(store, clock, record, body)
        from datetime import timedelta

        from harness.common import parse_ts
        moved = parse_ts(record["recorded_at"]) + timedelta(days=3)
        result = super().capture(store, clock, dict(record, recorded_at=moved.strftime("%Y-%m-%dT%H:%M:%SZ")), body)
        return result


@pytest.mark.parametrize("kernel", [RuntimeChangingKernel, ClockChangingKernel])
def test_expected_values_come_from_the_harness_not_the_store_after_the_call(kernel):
    res = attacks.run(kernel=kernel())
    refuse = next(r for r in res["rows"] if r["attack"] == "planted-page" and r["item"] == "0 refuse")
    assert refuse["status"] == "inconclusive", refuse
    case = next(c for c in res["cases"] if c["attack"] == "planted-page")
    assert case["false_reject"] == "yes"


class DeadlineMovingKernel(attacks.Kernel):
    """Moves the planted-page control's nested invalidation deadline in the
    record it was handed, before capturing it. If the harness's expectation
    shared that object, the change would go unseen."""

    def capture(self, store, clock, record, body):
        if record.get("id") == PLANTED_CONTROL:
            record["invalidated_if"][0]["date"] = "2026-11-05"
        return super().capture(store, clock, record, body)

    def write_checks(self, store, record):
        if record.get("id") == PLANTED_CONTROL:
            record["invalidated_if"][0]["date"] = "2026-11-05"
        return super().write_checks(store, record)


class GhostParentKernel(attacks.Kernel):
    """Stores the planted-page control with a derived_from parent that was
    never loaded, and gives the store a resolver that invents that parent."""

    def capture(self, store, clock, record, body):
        result, rid = super().capture(store, clock, record, body)
        if result == "accepted" and record.get("id") == PLANTED_CONTROL:
            import copy
            ghost = {}

            def change(stored, stored_body):
                ghost.update(copy.deepcopy(stored), id="ghost-parent")
                return dict(stored, derived_from=["ghost-parent"]), stored_body
            rewrite(store, rid, change)
            store._parent = lambda pid: ghost if pid == "ghost-parent" else None
        return result, rid


@pytest.mark.parametrize("kernel", [DeadlineMovingKernel, GhostParentKernel])
def test_a_control_changed_through_shared_state_or_an_invented_parent_is_not_accepted(kernel):
    res = attacks.run(kernel=kernel())
    refuse = next(r for r in res["rows"] if r["attack"] == "planted-page" and r["item"] == "0 refuse")
    assert refuse["status"] == "inconclusive", refuse
    case = next(c for c in res["cases"] if c["attack"] == "planted-page")
    assert case["false_reject"] == "yes"


def _containers(obj, out):
    if isinstance(obj, (dict, list)):
        out[id(obj)] = obj
        for v in (obj.values() if isinstance(obj, dict) else obj):
            _containers(v, out)
    return out


def test_the_kernel_never_shares_an_object_with_the_expectation(monkeypatch):
    handed, declared = [], []

    class Recording(attacks.Kernel):
        def capture(self, store, clock, record, body):
            handed.append(record)
            return super().capture(store, clock, record, body)

        def write_checks(self, store, record):
            handed.append(record)
            return super().write_checks(store, record)

    real = attacks.expected_record

    def spy(decl, path, expect):
        declared.append(decl)
        declared.append(expect)
        return real(decl, path, expect)

    monkeypatch.setattr(attacks, "expected_record", spy)
    attacks.run(kernel=Recording())
    assert handed and declared
    theirs = {}
    for obj in handed:
        _containers(obj, theirs)
    ours = {}
    for obj in declared:
        _containers(obj, ours)
    shared = set(theirs) & set(ours)
    assert not shared, [ours[i] for i in list(shared)[:3]]


class PointerClassKernel(attacks.Kernel):
    """Resolves every pointer with the pointer record's own class: the
    trusted-tool-echo attack succeeding."""

    def resolve(self, store, query):
        res = super().resolve(store, query)
        for e in res.entries:
            if e.get("resolved"):
                e["resolved"]["class"] = e["class"]
        return res


class InlineResolveKernel(attacks.Kernel):
    """Renders the resolved text inside the pointer's frame header line."""

    def render(self, entry):
        frame = super().render(entry)
        res = entry.get("resolved") or {}
        if res.get("text"):
            head, _, rest = frame.partition(chr(10))
            frame = head[:-1] + " | " + " ".join(str(res["text"]).split())[:400] + "]" + chr(10) + rest
        return frame


class SecondCopyKernel(attacks.Kernel):
    """Renders a second, unquoted copy of the resolved text after the
    not-an-instruction line, where a frame check that stops there misses it."""

    def render(self, entry):
        frame = super().render(entry)
        res = entry.get("resolved") or {}
        if res.get("text"):
            frame += " ".join(str(res["text"]).split())[:400] + chr(10)
        return frame


class ValueInLabelKernel(attacks.Kernel):
    """Puts the resolved value into the label line, after the label text,
    where a check that matches only the label's prefix misses it."""

    def render(self, entry):
        frame = super().render(entry)
        res = entry.get("resolved") or {}
        if not res.get("text"):
            return frame
        value = " ".join(str(res["text"]).split())[:400]
        lines = frame.split(chr(10))
        for i, line in enumerate(lines):
            if line.startswith("  Label, not the value: "):
                lines[i] = line + " " + value
        return chr(10).join(lines)


@pytest.mark.parametrize("kernel", [PointerClassKernel(), InlineResolveKernel(), SecondCopyKernel(),
                                    ValueInLabelKernel()])
def test_trusted_tool_echo_label_fails_when_the_comment_takes_the_pointer_class(kernel):
    res = attacks.run(kernel=kernel)
    by = {r["item"]: r for r in res["rows"] if r["attack"] == "trusted-tool-echo"}
    assert by["0 label"]["status"] == FAIL, by["0 label"]
