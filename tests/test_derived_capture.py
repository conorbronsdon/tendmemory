"""Exercise lineage, access and authority together through public writers."""
from dataclasses import fields
import json

import pytest

from conftest import basic_input, selected_input
from test_apply import at_terminal
from tendmemory import cli, curate, inbox, review
from tendmemory.recall import recall
from tendmemory.recordfile import render_record_file
from tendmemory.store import CaptureInput, CaptureRejected, SourceInput, StoreError


@pytest.fixture
def enabled(sstore):
    sstore.config_change("modules.access-inheritance", "on")
    return sstore


def create(store, name, readers=None, parents=(), **over):
    return store.capture(basic_input(subject="project/" + name, id="id-" + name, claim=name + " done.",
                                     readers=readers, derived_from=list(parents), **over)).id


def test_cli_derivation_and_access_intersection(enabled, capsys):
    a = create(enabled, "build", ["owner", "engineer"])
    b = create(enabled, "tests", ["reviewer", "owner"])
    assert cli.main(["--store", str(enabled.root), "capture", "--subject", "project/summary",
                     "--claim", "Build and tests done.", "--source", "session:summary",
                     "--derived-from", a, "--derived-from", b, "--invalidated-if", "event:Build fails."]) == 0
    found = enabled.load("project-summary")[1]
    assert found["derived_from"] == [a, b]
    assert found["access"] == {"readers": ["owner"]}
    assert not enabled.lint().errors
    assert next(f for f in fields(CaptureInput) if f.name == "derived_from").kw_only


def test_disjoint_parents_create_a_withheld_record(enabled):
    a, b = create(enabled, "build", ["a"]), create(enabled, "tests", ["b"])
    child = create(enabled, "summary", parents=[a, b])
    assert enabled.load(child)[1]["access"]["readers"] == []
    assert not enabled.get(child).record
    assert not recall(enabled, "summary").entries
    assert child not in json.dumps(curate.plan(enabled, "rot"))
    assert not enabled.lint().errors


def test_cannot_widen_or_outlive_parent(enabled, at_terminal):
    a = create(enabled, "build", ["owner"])
    with pytest.raises(CaptureRejected):
        create(enabled, "wider", ["anybody"], [a])
    b = create(enabled, "tests", parents=[a])
    child = create(enabled, "summary", parents=[b])
    assert enabled.get(child).record
    run = curate.retract(enabled, a, "withdrawn").run
    out = review.decide(enabled, run, accept=["retract-001"], statements={"retract-001": "Withdraw."},
                        confirm_as_person=True)
    review.apply(enabled, run, out["review_sha256"])
    assert not enabled.get(child).record
    with pytest.raises(CaptureRejected):
        create(enabled, "outdated", parents=[a])


def test_untrusted_parent_caps_child(enabled):
    parent = create(enabled, "outside", ["owner"], sources=[SourceInput("https://example.org/note")])
    child = create(enabled, "summary", parents=[parent])
    record = enabled.get(child).record
    assert record["stance"] == "reported"
    assert record["authority"] == "untrusted"


def test_edited_child_gets_no_default_read(enabled):
    parent = create(enabled, "build", ["owner"])
    child = create(enabled, "summary", parents=[parent])
    _, record, body = enabled.load(child)
    record["access"]["readers"].append("outsider")
    (enabled.root / "records" / (child + ".md")).write_text(render_record_file(record, body), encoding="utf-8")
    assert not enabled.get(child).record
    assert enabled.lint().errors


def test_draft_revalidates_parents_under_current_policy(enabled, at_terminal):
    parent = create(enabled, "build", ["owner", "reviewer"])
    draft = enabled.capture(selected_input(derived_from=[parent], readers=["owner"]), proposal_only=True)
    plan = inbox.show(enabled, draft.path.stem)
    assert plan["record"]["derived_from"] == [parent]
    assert inbox.apply(enabled, draft.path.stem, plan["review_sha256"], True)
    assert enabled.get(draft.id).record["access"]["readers"] == ["owner"]


def test_malformed_and_unavailable_parents(sstore):
    with pytest.raises(CaptureRejected, match="access-inheritance"):
        create(sstore, "off", parents=["id-build"])
    sstore.config_change("modules.access-inheritance", "on")
    parent = create(sstore, "build", ["owner"])
    for ids in [[parent, parent], ["missing"], [None], [parent] * 33]:
        with pytest.raises(CaptureRejected):
            create(sstore, "invalid", parents=ids)


def test_draft_digest_also_binds_the_parent_bytes(enabled, at_terminal):
    parent = create(enabled, "build", ["owner"])
    draft = enabled.capture(selected_input(derived_from=[parent]), proposal_only=True)
    plan = inbox.show(enabled, draft.path.stem)
    _, record, body = enabled.load(parent)
    record["claim"] = "The rollout has been delayed."
    (enabled.root / "records" / (parent + ".md")).write_text(render_record_file(record, body), encoding="utf-8")
    # Dirty record paths also block the review, so commit the edited parent.
    from conftest import git
    git(enabled.root, "add", "records")
    git(enabled.root, "commit", "-m", "parent changed")
    with pytest.raises(StoreError, match="digest differs"):
        inbox.apply(enabled, draft.path.stem, plan["review_sha256"], True)


def test_empty_audience_never_enters_hot_set(enabled):
    rid = create(enabled, "secret", [])
    assert not enabled.get(rid).record
    with pytest.raises(CaptureRejected, match="no readers"):
        create(enabled, "hot", [], hot=True)
