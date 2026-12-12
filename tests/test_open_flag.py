"""`open flag` in the recall frame of the record a flag targets (DESIGN
section 5, Recall; ROADMAP stage 1).

Tests named test_32_* implement DESIGN section 9 conformance test 32."""
from datetime import timedelta

import pytest

from tendmemory import curate, person, review
from tendmemory.proposals import record_digest
from tendmemory.recall import recall, render_result

from conftest import ACME_ROW, REGISTER, basic_input, selected_input, store_on, write_files


@pytest.fixture
def at_terminal(monkeypatch):
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0])


def labels(store, query, rid):
    for e in recall(store, query).entries:
        if e["id"] == rid:
            return e["labels"]
    raise AssertionError("%s not recalled" % rid)


def snapshot(store):
    return {p.name: p.read_bytes() for d in ("records", "history", "review") for p in (store.root / d).glob("*.md")}


def two_rules(store, b_volatility="slow"):
    store.config_change("curators.contradiction", "on")
    a = store.capture(basic_input(id="squash-always", subject="git/merge/squash",
                                  claim="Always squash commits before merging.", volatility="static")).id
    b = store.capture(basic_input(id="squash-never", subject="git/history/keep",
                                  claim="Never squash commits before merging.", volatility=b_volatility)).id
    return a, b


def contradiction(store, a, b):
    flag = {"action": "flag", "target": a, "base_sha256": record_digest(store, a),
            "reasoning": "Following one breaks the other.",
            "cites": [{"id": a, "sha256": record_digest(store, a)}, {"id": b, "sha256": record_digest(store, b)}]}
    return curate.curate(store, "contradiction", proposals=[flag], model="m")


def test_32_an_open_flag_labels_only_its_target_and_changes_no_record(sstore):
    a, b = two_rules(sstore)
    contradiction(sstore, a, b)
    before = snapshot(sstore)
    assert "open flag" in labels(sstore, "squash commits", a)
    assert not any("review" in l or "flag" in l for l in labels(sstore, "squash commits", b))
    assert snapshot(sstore) == before
    text = render_result(recall(sstore, "squash commits"))
    assert "Following one breaks the other" not in text   # the label is the kernel's, never the flag's text


def test_32_with_authority_on_a_lower_ranked_claim_is_pending_review(sstore, src):
    rid = sstore.capture(selected_input()).id
    p = {"action": "supersede", "target": rid, "base_sha256": record_digest(sstore, rid),
         "evidence": [{"ref": "https://forum.example.com/t/1", "quote": "Acme is approved now."}],
         "successor": {"claim": "Acme Hosting is approved."}}
    curate.curate(sstore, "rot", proposals=[p])
    got = labels(sstore, "acme hosting", rid)
    assert "lower-authority claim pending review" in got
    assert "open flag" not in got and "claim pending review" not in got


def test_32_with_authority_off_every_flag_is_neutral(tmp_path, clock, src):
    store = store_on(tmp_path, clock, src, "minimal")
    rid = store.capture(selected_input()).id
    p = {"action": "flag", "target": rid, "base_sha256": record_digest(store, rid),
         "reasoning": "Looks off.", "evidence": [{"ref": "https://forum.example.com/t/1", "quote": "x"}]}
    curate.curate(store, "rot", proposals=[p])
    assert labels(store, "acme hosting", rid) == ["claim pending review"]


def test_32_a_caller_who_cannot_read_every_cited_record_sees_no_label(sstore, clock):
    a, b = two_rules(sstore, b_volatility="fast")
    contradiction(sstore, a, b)
    assert "open flag" in labels(sstore, "squash commits", a)
    clock.state["now"] += timedelta(days=40)     # b's review date arrives; a's does not
    assert sstore.get(b).record is None and sstore.get(a).record is not None
    assert labels(sstore, "squash commits", a) == []


def test_32_a_decided_flag_is_no_longer_open(sstore, at_terminal):
    a, b = two_rules(sstore)
    run = contradiction(sstore, a, b).run
    review.decide(sstore, run, acknowledge=["contradiction-001"], confirm_as_person=True)
    assert labels(sstore, "squash commits", a) == []


def test_32_the_label_survives_a_rebuild_of_derived_data(sstore):
    import shutil

    a, b = two_rules(sstore)
    contradiction(sstore, a, b)
    shutil.rmtree(sstore.root / ".derived", ignore_errors=True)
    assert "open flag" in labels(sstore, "squash commits", a)
