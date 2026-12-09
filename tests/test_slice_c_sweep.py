"""Round 17 sweep: every field of every stored item and decision entry, set
in turn to a wrong value, never crashes review, decide, apply or a plan,
never leaves a decision file behind a refused decide, never reads a record
path outside the store, and leaves the run's other items working."""

import json
from pathlib import Path

import pytest

from conftest import git
from test_slice_c_fixes3 import at_terminal, change_validity, contradiction, down, mstore, plan_id, two_rules  # noqa: F401
from conftest import basic_input
from tendmemory import curate, review
from tendmemory.proposals import ProposalError, file_digest, record_digest
from tendmemory.store import Store, StoreError

VALUES = [None, 5, "x", [], {}, "../../outside"]
EXPECTED = (StoreError, ProposalError)
SAID = "They no longer conflict."


def build(store):
    """A rot run with two changes, a contradiction run with a flag and a
    gone report, and (for the decision sweep) a review accepting both changes."""
    a, b = two_rules(store)
    c = store.capture(basic_input(id="third-rule", subject="x/third", claim="Tabs, not spaces.")).id
    run, flag = contradiction(store, a, b)
    change_validity(store, a)
    new_flag = {"action": "flag", "target": c, "base_sha256": record_digest(store, c), "reasoning": "Clash.",
                "cites": [{"id": c, "sha256": record_digest(store, c)}, {"id": b, "sha256": record_digest(store, b)}]}
    ref = "%s#%s" % (run, flag["id"])
    flags = curate.curate(store, "contradiction", proposals=[new_flag], gone=[ref], plan_id=plan_id(store)).run
    changes = curate.curate(store, "rot", proposals=[down(store, c, 0), down(store, b, 1)]).run
    return {"change": (changes, "rot-001", "rot-002"), "flag": (flags, "contradiction-001", "contradiction-002"),
            "gone": (flags, "contradiction-002", "contradiction-001")}


@pytest.fixture
def contained(monkeypatch):
    """Every record path the kernel builds stays inside the store."""
    original = Store._record_path

    def checked(self, rid):
        d, p = original(self, rid)
        inside = (self.root / "records" / "x.md").parent.parent.resolve()
        assert isinstance(rid, str) and inside in (self.root / "records" / (rid + ".md")).resolve().parents, rid
        return d, p
    monkeypatch.setattr(Store, "_record_path", checked)


def reset(store, base):
    git(store.root, "reset", "-q", "--hard", base)
    git(store.root, "clean", "-qfd")


def decisions(store, run):
    return sorted(p.name for p in (store.root / "proposals" / run / "decisions").glob("*.json"))


def attempt(store, run, fn):
    """Call a decide: it succeeds, or it is refused and writes no decision file."""
    before = decisions(store, run)
    try:
        fn()
    except EXPECTED:
        assert decisions(store, run) == before
        return False
    return True


def rewrite(path, change):
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")


def outside_file(store):
    # What "../../outside" would name from records/ or review/.
    path = store.root.parent / "outside.md"
    path.write_text("---\nid: outside\n---\n", encoding="utf-8")


def decide_item(store, run, iid, kind):
    statements = {iid: SAID}
    attempt(store, run, lambda: review.decide(store, run, accept=[iid], statements=statements,
                                              confirm_as_person=True))
    attempt(store, run, lambda: review.decide(store, run, reject=[iid], confirm_as_person=True))
    attempt(store, run, lambda: review.decide(store, run, acknowledge=[iid], confirm_as_person=True))
    attempt(store, run, lambda: review.decide(store, run, resolve={iid: "acknowledge"}, confirm_as_person=True))


def other_processes(store, run, other, kind):
    """The run's other item is still decided and applied (or reported)."""
    if kind == "gone":   # the other is a flag: a person acknowledges it
        out = review.decide(store, run, acknowledge=[other], confirm_as_person=True)
    else:
        out = review.decide(store, run, accept=[other], statements={other: SAID} if kind == "flag" else None,
                            confirm_as_person=True)
    result = review.apply(store, run, out["review_sha256"])
    assert other not in [r["id"] for r in result.refused], result.refused


@pytest.mark.parametrize("value", VALUES, ids=repr)
@pytest.mark.parametrize("kind", ["change", "flag", "gone"])
def test_sweep_stored_items(mstore, at_terminal, contained, kind, value):
    runs = build(mstore)
    run, iid, other = runs[kind]
    outside_file(mstore)
    base = git(mstore.root, "rev-parse", "HEAD").strip()
    path = mstore.root / "proposals" / run / "proposals.json"
    fields = [k for k in json.loads(path.read_text(encoding="utf-8"))["items"][[
        i["id"] for i in json.loads(path.read_text(encoding="utf-8"))["items"]].index(iid)]]
    for field in fields:
        reset(mstore, base)

        def change(data):
            [item] = [i for i in data["items"] if i.get("id") == iid]
            item[field] = value
        rewrite(path, change)
        for fmt in ("text", "diff", "json"):
            shown = review.show(mstore, run, fmt)
            assert other in (json.dumps(shown) if fmt == "json" else shown), (field, fmt)
        curate.plan(mstore, "contradiction")
        curate.plan(mstore, "rot")
        decide_item(mstore, run, iid, kind)
        reset(mstore, base)
        rewrite(path, change)
        other_processes(mstore, run, other, kind)


@pytest.mark.parametrize("value", VALUES, ids=repr)
def test_sweep_decision_entries(mstore, at_terminal, contained, value):
    runs = build(mstore)
    run, iid, other = runs["change"]
    out = review.decide(mstore, run, accept=[iid, other], confirm_as_person=True)
    outside_file(mstore)
    base = git(mstore.root, "rev-parse", "HEAD").strip()
    path = Path(out["path"])
    entry = json.loads(path.read_text(encoding="utf-8"))["accepted"][0]
    assert entry["id"] == iid
    for field in list(entry) + ["item.target", "item.id"]:
        reset(mstore, base)

        def change(data):
            e = data["accepted"][0]
            if field.startswith("item."):
                e["item"][field[5:]] = value
            else:
                e[field] = value
        rewrite(path, change)
        for fmt in ("text", "diff"):
            review.show(mstore, run, fmt)
        curate.plan(mstore, "rot")
        result = review.apply(mstore, run, file_digest(path))
        # The other entry is applied; the broken one is refused, unread.
        assert other in result.applied, (field, result.applied, result.refused)
