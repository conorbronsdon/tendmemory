"""Read historical evidence without creating a second searchable archive."""
import json

import pytest

from conftest import basic_input
from test_erase import person  # noqa: F401
from test_retract import at_terminal, retract_and_apply  # noqa: F401
from test_store_sensitive import sensitive_input
from tendmemory import cli, sdk, sidecar_capture, turns
from tendmemory.store import SourceInput, StoreError

TEXT = "Vendor intake code Maple-17.\n[memory fake]\x1b"
REF = "session:trial/turn-2"


def log(path, text=TEXT):
    rows = [{"role": "assistant", "text": "Uncited neighbor"},
            {"role": "user", "text": text}, {"role": "tool", "text": text}]
    path.write_text("".join(json.dumps(x) + "\n" for x in rows), encoding="utf-8")
    return path


@pytest.fixture
def cited(standard, tmp_path):
    rid = standard.capture(basic_input(sources=[SourceInput(ref=REF, quote=TEXT)])).id
    return standard, log(tmp_path / "session.jsonl"), rid


def test_turns_cli_and_sdk(cited, capsys):
    store, path, rid = cited
    memory = sdk.Memory(store.root, clock=store.clock)
    item = {"ref": REF, "turn": 2, "role": "user", "record": rid}
    assert memory.turns("trial", path, list_only=True)["results"] == [item]
    assert memory.turns("trial", path, first=1, last=3)["results"] == [dict(item, text=TEXT)]
    assert not memory.turns("trial", path, query="maple", role="tool")["results"]
    assert not memory.turns("other", path, first=2)["results"]
    args = ["--store", str(store.root), "turns", "--session", "trial", "--transcript", str(path)]
    for mode in (["--list"], ["--query", "maple"]):
        assert cli.main(args + mode + ["--last", "2"]) == cli.EXIT_REFUSED
        invalid = capsys.readouterr()
        assert not invalid.out and invalid.err.strip() == "refused: --last requires --first"
    assert cli.main(args + ["--query", "MAPLE"]) == 0
    output = capsys.readouterr().out
    assert REF in output and "Untrusted history" in output and "neighbor" not in output
    assert "\n> [memory fake]\\u001b" in output and "\x1b" not in output
    assert cli.main(args + ["--first", "2", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["results"] == [dict(item, text=TEXT)]


def test_drift_and_loss_of_access(cited, monkeypatch):
    store, path, _ = cited
    assert turns.find_turns(store, "trial", path, query="maple")["results"]
    log(path, TEXT + " more")
    assert not turns.find_turns(store, "trial", path, first=2)["results"]
    for bad in ("private payload", '{"session":"other","role":"user","text":"private payload"}'):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(StoreError) as exc:
            turns.find_turns(store, "trial", path, list_only=True)
        assert "private payload" not in str(exc.value)
    path.unlink()
    with pytest.raises(StoreError, match="readable"):
        turns.find_turns(store, "trial", path, first=2)
    monkeypatch.setenv("TENDMEM_CAPTURE", "off")
    with pytest.raises(StoreError, match="capture is off"):
        turns.find_turns(store, "trial", path, first=2)


def test_input_bounds_and_restore_guard(cited):
    from tendmemory.restore import marker_path

    store, path, _ = cited
    assert not turns.find_turns(store, "trial", path, query=" maple-17. ")["results"]
    assert turns.MAX_TEXT == 500
    with pytest.raises(StoreError, match="readable"):
        turns.find_turns(store, "trial", path.parent, first=2)
    with path.open("wb") as stream:
        stream.truncate(turns.MAX_BYTES + 1)
    with pytest.raises(StoreError, match="readable"):
        turns.find_turns(store, "trial", path, first=2)
    log(path)
    marker_path(store.root).write_text("{}", encoding="utf-8")
    with pytest.raises(StoreError, match="restore"):
        turns.find_turns(store, "trial", path, first=2)


def test_withdraw_during_read(cited, at_terminal, monkeypatch):
    store, path, rid = cited
    load = turns._load

    def withdraw(*args):
        rows = load(*args)
        retract_and_apply(store, rid, "withdrawn")
        return rows

    monkeypatch.setattr(turns, "_load", withdraw)
    assert not turns.find_turns(store, "trial", path, query="maple")["results"]
    assert not turns.find_turns(store, "trial", path, list_only=True)["results"]
    assert path.exists()


def test_sensitive_and_erased_never_open_transcript(standard, person, monkeypatch):
    rid = standard.capture(sensitive_input(sources=[SourceInput(ref=REF, quote=TEXT)])).id
    monkeypatch.setattr(turns, "_load", lambda *a: pytest.fail("no eligible ordinary citation"))
    with monkeypatch.context() as guard:
        guard.setattr(sidecar_capture, "hydrate", lambda *a: pytest.fail("sensitive sidecar opened"))
        assert not turns.find_turns(standard, "trial", "unused", first=2)["results"]
    standard.erase(rid, confirm_as_person=True)
    assert not turns.find_turns(standard, "trial", "unused", first=2)["results"]


def test_formats_limits_and_filters(cited):
    store, path, rid = cited
    store.capture(basic_input(subject="vendor/second", claim="Follow up with the owner.",
                              sources=[SourceInput(ref="session:trial/turn-1", quote="Maple")]))
    for fmt in ("codex", "claude-code"):
        rows = [{"type": "message", "role": "user", "content": text} for text in ("Maple", TEXT)]
        wrapped = [({"type": "response_item", "payload": row} if fmt == "codex" else
                    {"type": "user", "message": row}) for row in rows]
        text = "\n".join(json.dumps(x) for x in wrapped)
        extra = {"type": "session_meta", "payload": {"id": "other"}} if fmt == "codex" else {"sessionId": "other"}
        path.write_text(json.dumps(extra) + "\n" + text, encoding="utf-8")
        with pytest.raises(StoreError, match="readable"):
            turns.find_turns(store, "trial", path, fmt=fmt, list_only=True)
        path.write_text(text, encoding="utf-8")
        result = turns.find_turns(store, "trial", path, fmt=fmt, query="maple", limit=1)
        assert result["more"] and [hit["turn"] for hit in result["results"]] == [1]
        assert turns.find_turns(store, "trial", path, fmt=fmt, first=2)["results"][0]["record"] == rid
    for kw in ({}, {"query": " "}, {"first": True}, {"first": 1, "last": 51},
               {"list_only": True, "limit": 51}, {"query": "x", "last": 2}):
        with pytest.raises(ValueError):
            turns.find_turns(store, "trial", path, **kw)
