"""The recall check on outside data, on rows made up here. The real data is
non-commercial and is never committed, and these tests need no network."""
import hashlib
import json
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval" / "tools"))

import outside_recall  # noqa: E402
from tendmemory.recall import recall  # noqa: E402

from conftest import basic_input  # noqa: E402

QUESTION = "Which database stores the invoices?"
# Two words in common, then one ("database" is longer than "stores"), then none.
RECORDS = [("chat-1:0", "The database holds invoices."), ("chat-1:1", "Invoices go out on Friday."),
           ("chat-1:2", "The database moved."), ("chat-1:3", "The shop stores paint."),
           ("chat-1:4", "Lunch is at noon.")]


def _row(records, evidence, question=QUESTION):
    return {"target_sample_id": "chat-1", "record_budget": len(records),
            "records": [{"record_id": rid, "text": text} for rid, text in records],
            "questions": [{"question_id": "q", "question": question, "evidence_record_ids": evidence}]}


def _archive(tmp_path, rows):
    path = tmp_path / "data.zip"
    with zipfile.ZipFile(path, "w") as out:
        out.writestr(outside_recall.MEMBER, "".join(json.dumps(row) + "\n" for row in rows))
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_only_the_pinned_file_is_read(tmp_path, monkeypatch, capsys):
    path, digest = _archive(tmp_path, [_row(RECORDS, ["chat-1:0"])])
    with monkeypatch.context() as patched:
        patched.setattr(outside_recall.zipfile, "ZipFile", lambda *a: pytest.fail("opened before the check"))
        with pytest.raises(SystemExit) as stopped:
            outside_recall.main([str(path)])
    assert stopped.value.code == 2
    out = capsys.readouterr()
    assert out.out == "" and "not the pinned" in out.err
    assert outside_recall.load(path, digest) == [_row(RECORDS, ["chat-1:0"])]


def test_the_score_is_the_share_of_evidence_in_the_top_five():
    # chat-1:4 shares no word with the question, so half the evidence is found.
    small = _row(RECORDS, ["chat-1:0", "chat-1:4"])
    # Five better matches push the only evidence out of the top five.
    better = [("chat-2:%d" % i, "The database stores invoices, copy %d." % i) for i in range(5)]
    large = _row(RECORDS + better, ["chat-1:0"])
    assert outside_recall.measure([large, small, _row(RECORDS, ["chat-1:0"])]) == [
        {"records": 5, "questions": 2, "recall_at_5": 0.75},
        {"records": 10, "questions": 1, "recall_at_5": 0.0}]


def test_the_order_is_the_one_recall_gives_a_real_store(sstore):
    # Many records level on every rule but the last, among better and worse ones.
    records = RECORDS + [("chat-3:%d" % i, "Invoices, part %d." % i) for i in range(12)]
    for rid, text in records:
        name = outside_recall.opaque(rid)
        sstore.capture(basic_input(id=name, subject=name, claim=text))
    served = recall(sstore, QUESTION, token_budget=100_000)
    assert served.omitted == 0
    order = outside_recall.rank([{"record_id": rid, "text": text} for rid, text in records], QUESTION)
    assert order == [entry["id"] for entry in served.entries]
    assert len(order) == len(records) - 1


def test_recall_never_sees_the_data_s_own_ids():
    names = ["chat-1:%d" % i for i in range(20)]
    order = outside_recall.rank([{"record_id": rid, "text": "Invoices."} for rid in names], QUESTION)
    assert sorted(order) == order and len(set(order)) == 20
    assert order != [outside_recall.opaque(rid) for rid in names]
    assert not any("chat" in rid for rid in order)
    # A question naming the conversation finds nothing by its ID.
    assert outside_recall.rank([{"record_id": "chat-1:0", "text": "Invoices."}], "chat 1") == []
