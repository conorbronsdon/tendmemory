"""Capture's per-session off switch (DESIGN section 5, Capture; store test 33).

A session with capture off reads and recalls, and capture writes nothing to
records/, inbox/ or proposals/. Turning it off adds protection, so it applies
at once, and it lasts for the session only: there is no command that turns
it back on inside the session."""
import pytest

from conftest import basic_input, make_store
from tendmemory import session
from tendmemory.cli import build_parser, main
from tendmemory.recall import recall


def run(*args):
    return main(list(args))


def written(store):
    return {d: sorted(p.name for p in (store.root / d).iterdir()) for d in ("records", "inbox", "proposals")}


def git_head(store):
    import subprocess

    return subprocess.run(["git", "-C", str(store.root), "rev-parse", "HEAD"], capture_output=True,
                          text=True).stdout.strip()


@pytest.mark.parametrize("value", ["off", "OFF", "0", "false", "no", "maybe"])
def test_env_switch_refuses_capture_and_writes_nothing(standard, monkeypatch, value):
    keep = standard.capture(basic_input(subject="project/infra/kept")).id
    before, head = written(standard), git_head(standard)
    monkeypatch.setenv("TENDMEM_CAPTURE", value)
    with pytest.raises(session.CaptureOff):
        standard.capture(basic_input(subject="project/infra/new"))
    assert written(standard) == before and git_head(standard) == head
    # It still reads and recalls.
    assert standard.get(keep).record is not None
    assert recall(standard, "make test-fast").entries


@pytest.mark.parametrize("value", ["on", "1", "true", "yes", ""])
def test_env_switch_on_values_allow_capture(standard, monkeypatch, value):
    monkeypatch.setenv("TENDMEM_CAPTURE", value)
    assert standard.capture(basic_input()).id


def test_session_marker_refuses_capture_in_that_session_only(standard, monkeypatch):
    monkeypatch.setenv("TENDMEM_SESSION", "s-1")
    session.turn_off(standard, "s-1")
    before = written(standard)
    with pytest.raises(session.CaptureOff, match="s-1"):
        standard.capture(basic_input())
    assert written(standard) == before
    # Another session is unaffected: the switch lasts for the session only.
    monkeypatch.setenv("TENDMEM_SESSION", "s-2")
    assert standard.capture(basic_input()).id
    # The marker is local state, never committed.
    assert ".local/" in (standard.root / ".gitignore").read_text(encoding="utf-8")


def test_marker_off_applies_in_an_inbox_store(tmp_path, clock, monkeypatch):
    several = make_store(tmp_path, clock, "standard", writers="several")
    monkeypatch.setenv("TENDMEM_CAPTURE", "off")
    before = written(several)
    with pytest.raises(session.CaptureOff):
        several.capture(basic_input())
    assert written(several) == before


def test_bad_session_id_fails_closed(standard, monkeypatch):
    monkeypatch.setenv("TENDMEM_SESSION", "../escape")
    with pytest.raises(session.CaptureOff):
        standard.capture(basic_input())
    with pytest.raises(ValueError):
        session.turn_off(standard, "../escape")


def test_unreadable_marker_state_fails_closed(standard, monkeypatch):
    monkeypatch.setenv("TENDMEM_SESSION", "s-1")

    def boom(path):
        raise OSError("denied")

    monkeypatch.setattr(session.os.path, "lexists", boom)
    with pytest.raises(session.CaptureOff):
        standard.capture(basic_input())


def test_cli_session_capture_off(standard, capsys, monkeypatch):
    s = str(standard.root)
    monkeypatch.setenv("TENDMEM_SESSION", "abc-123")
    assert run("--store", s, "session", "status") == 0
    assert "capture: on" in capsys.readouterr().out
    assert run("--store", s, "session", "capture-off") == 0
    assert "abc-123" in capsys.readouterr().out
    assert run("--store", s, "session", "status") == 0
    assert "capture: off" in capsys.readouterr().out
    assert run("--store", s, "capture", "--claim", "X is y.", "--subject", "project/x",
               "--source", "session:a") == 1
    assert "capture is off" in capsys.readouterr().err


def test_cli_session_capture_off_needs_a_session(standard, capsys, monkeypatch):
    monkeypatch.delenv("TENDMEM_SESSION", raising=False)
    assert run("--store", str(standard.root), "session", "capture-off") == 1
    assert "TENDMEM_SESSION" in capsys.readouterr().err


def test_there_is_no_command_that_turns_capture_back_on():
    p = build_parser()
    sub = next(a for a in p._actions if getattr(a, "choices", None) and "session" in a.choices)
    actions = next(a for a in sub.choices["session"]._actions if getattr(a, "choices", None))
    assert set(actions.choices) == {"capture-off", "status"}
