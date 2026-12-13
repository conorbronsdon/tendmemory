"""Cross-query boundaries for optional indexing, budget limits and local receipts."""
import hashlib
import json

import pytest

from conftest import ACME_ROW, basic_input, selected_input
from tendmemory.recall import recall, recall_many, render
from tendmemory.sdk import Memory
from tendmemory.store import SourceInput


def receipts(store):
    path = store.root / ".local" / "reads" / "batch-test.jsonl"
    return [json.loads(line) for line in path.read_bytes().splitlines()] if path.exists() else []


def digest(entry):
    return hashlib.sha256(render(entry).encode("utf-8")).hexdigest()


@pytest.mark.parametrize("indexed", [False, True])
def test_repeated_pointer_never_reuses_live_answer_or_logs_it(sstore, monkeypatch, indexed):
    if indexed:
        sstore.config_change("modules.hybrid-index", True)
    pointer = sstore.capture(selected_input(
        mode="pointer", claim="Read Acme Hosting approval in the register.",
        pointer={"ref": "ops/approvals.md", "select": dict(ACME_ROW, columns=["Status"])}))
    private = sstore.capture(basic_input(
        sensitive=True, subject="project/sensitive", claim="The privatecanary is blue."))
    monkeypatch.setenv("TENDMEM_SESSION", "batch-test")
    first, hidden, last = Memory(sstore.root, clock=sstore.clock).recall_many(
        ["acme", "privatecanary", "acme"], resolve=True, read_budget=2, token_budget=3000)
    assert first.reads_left == hidden.reads_left == last.reads_left == 0
    entry, = first.entries
    assert entry["read_state"] == "verified"
    assert entry["resolved"]["class"] == "untrusted" and "Pending" in entry["resolved"]["text"]
    repeated, = last.entries
    assert repeated["read_state"] == "unverifiable"
    assert repeated["resolved"]["status"] == "unreadable"
    assert repeated["resolved"]["text"] is None and "Pending" not in render(repeated)
    assert [row["id"] for row in hidden.entries] == [private.id]
    assert receipts(sstore) == [
        {"id": pointer.id, "digest": digest(dict(entry, resolved=None))},
        {"id": private.id},
        {"id": pointer.id, "digest": digest(dict(repeated, resolved=None))},
    ]


@pytest.mark.parametrize("indexed", [False, True])
def test_unused_token_share_survives_omitted_frame_and_only_served_frame_logs(standard, monkeypatch, indexed):
    if indexed:
        standard.config_change("modules.hybrid-index", True)
    item = standard.capture(basic_input())
    entry, = recall(standard, "quick").entries
    cost = (len(render(entry)) + 3) // 4
    monkeypatch.setenv("TENDMEM_SESSION", "batch-test")
    with pytest.raises(ValueError):
        recall_many(standard, ["quick", "!!!"])
    assert not receipts(standard)

    first, second = recall_many(standard, ["quick", "quick"], token_budget=2 * cost - 1)
    assert first.token_budget == cost - 1 and first.omitted == 1 and not first.entries
    assert second.token_budget == 2 * cost - 1 and second.omitted == 0 and second.entries == [entry]
    assert receipts(standard) == [{"id": item.id, "digest": digest(entry)}]
    monkeypatch.setenv("TENDMEM_CAPTURE", "off")
    repeated = recall_many(standard, ["quick", "missing", "quick"])
    assert [r.entries for r in repeated] == [[entry], [], [entry]]
    assert len(receipts(standard)) == 1


@pytest.mark.parametrize("indexed", [False, True])
def test_untrusted_hits_cannot_reorder_main_hits_across_queries(standard, indexed):
    if indexed:
        standard.config_change("modules.hybrid-index", True)
    standard.capture(basic_input(subject="ops/rollout", claim="Deploy staging."))
    standard.capture(basic_input(subject="ops/tools", claim="Staging deploy."))
    queries = ["deploy staging", "staging deploy", "", "deploy staging"]
    prior = recall_many(standard, queries, subject="ops", token_budget=8000)
    extra = standard.capture(basic_input(
        subject="ops/deploy/staging", entities=["deploy staging"], claim="Deploy staging repeatedly.",
        sources=[SourceInput(ref="https://forum.example.com/t/1", channel="external")]))
    after = recall_many(standard, queries, subject="ops", token_budget=8000)
    for before, current in zip(prior, after):
        assert len(before.entries) == 2
        assert current.entries[:-1] == before.entries
        assert current.entries[-1]["id"] == extra.id
        assert current.entries[-1]["section"] == "untrusted"
