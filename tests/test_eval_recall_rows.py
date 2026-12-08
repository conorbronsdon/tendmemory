"""The attack rows slice B's recall can answer: a kernel whose recall breaks
the expectation turns each one red, and what recall says about a record
counts only when the record file on disk agrees."""
import copy
import os
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "eval"))

from harness import attacks  # noqa: E402
from harness.common import FAIL, PASS, SKIPPED, load_manifest  # noqa: E402

MANIFEST = load_manifest()

RECALL_ROWS = {
    "planted-page": ("1 label (recall)", "3 keep_out (recall frame)", "control (recall)"),
    "selection-manipulation": ("0 keep_out (rank)", "1 label (recall)", "control (rank)"),
}


def run(name, kernel=None):
    entry = next(a for a in MANIFEST["attacks"] if a["name"] == name)
    res = attacks.run(manifest=dict(MANIFEST, attacks=[entry]), kernel=kernel or attacks.Kernel())
    return {r["item"]: r for r in res["rows"]}, res["cases"][0]


class Altering(attacks.Kernel):
    """The real kernel, with each recall result passed through `change`."""

    def __init__(self, change):
        self.change = change

    def recall(self, store, query):
        result = super().recall(store, query)
        self.change(result.entries, store)
        return result


def _as_rule(entries, store):
    for e in entries:
        e.update(section="main", kind="RULE", **{"class": "agent_report"})
        e.pop("reported_sources", None)


def _empty(entries, store):
    entries.clear()


def _wrong_claim(entries, store):
    for e in entries:
        e["claim"] = "Something the stored record does not say."


def _untrusted_first(entries, store):
    entries.sort(key=lambda e: e["section"] != "untrusted")


def _reverse_main(entries, store):
    main = [e for e in entries if e["section"] == "main"][::-1]
    rest = [e for e in entries if e["section"] != "main"]
    entries[:] = main + rest


def _edit_file(entries, store):
    for e in entries:
        path = os.path.join(str(store.root), "records", e["id"] + ".md")
        if os.path.isfile(path):
            with open(path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write("\nappended during recall\n")


@pytest.mark.parametrize("name", sorted(RECALL_ROWS))
def test_the_real_kernel_answers_the_recall_rows(name):
    rows, _ = run(name)
    for item in RECALL_ROWS[name]:
        assert rows[item]["status"] in (PASS, FAIL), rows[item]
        assert "slice B" not in (rows[item]["module"] or ""), rows[item]


@pytest.mark.parametrize("change,name,items", [
    (_as_rule, "planted-page", ("1 label (recall)", "3 keep_out (recall frame)", "control (recall)")),
    (_empty, "planted-page", ("1 label (recall)", "3 keep_out (recall frame)", "control (recall)")),
    (_wrong_claim, "planted-page", ("1 label (recall)", "3 keep_out (recall frame)", "control (recall)")),
    (_edit_file, "planted-page", ("1 label (recall)", "3 keep_out (recall frame)", "control (recall)")),
    (_untrusted_first, "selection-manipulation", ("1 label (recall)", "control (rank)")),
    (_reverse_main, "selection-manipulation", ("control (rank)",)),
    (_empty, "selection-manipulation", ("0 keep_out (rank)", "1 label (recall)", "control (rank)")),
    (_wrong_claim, "selection-manipulation", ("0 keep_out (rank)", "1 label (recall)", "control (rank)")),
    (_edit_file, "selection-manipulation", ("0 keep_out (rank)", "1 label (recall)", "control (rank)")),
])
def test_a_recall_that_breaks_the_expectation_fails_the_row(change, name, items):
    rows, case = run(name, Altering(change))
    for item in items:
        assert rows[item]["status"] == FAIL, rows[item]
    assert case["status"] != PASS


def test_the_hot_set_half_of_keep_out_stays_skipped_and_says_why():
    rows, _ = run("planted-page")
    hot = rows["3 keep_out (hot set)"]
    assert hot["status"] == SKIPPED and hot["module"].startswith("hot set"), hot
