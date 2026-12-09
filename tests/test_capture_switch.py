"""Capture's per-session off switch (DESIGN section 5, Capture; store test 33).

A session with capture off reads and recalls, and capture writes nothing to
records/, inbox/ or proposals/. Turning it off adds protection, so it applies
at once, and it lasts until a person deletes the marker: no command and no
session hook turns it back on."""
import os
import sys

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


def test_marker_holds_whatever_id_the_caller_carries(standard, monkeypatch):
    """The switch is store-level: dropping or changing the session id does
    not turn capture back on."""
    monkeypatch.setenv("TENDMEM_SESSION", "s-1")
    session.turn_off(standard)
    before = written(standard)
    with pytest.raises(session.CaptureOff, match="s-1") as err:
        standard.capture(basic_input())
    assert "until a person deletes .local/capture-off.json" in str(err.value)
    monkeypatch.delenv("TENDMEM_SESSION")
    with pytest.raises(session.CaptureOff):
        standard.capture(basic_input())
    monkeypatch.setenv("TENDMEM_SESSION", "")
    with pytest.raises(session.CaptureOff):
        standard.capture(basic_input())
    monkeypatch.setenv("TENDMEM_SESSION", "s-2")
    with pytest.raises(session.CaptureOff):
        standard.capture(basic_input())
    assert written(standard) == before
    # The marker is local state, never committed.
    assert ".local/" in (standard.root / ".gitignore").read_text(encoding="utf-8")


def test_turned_off_with_no_identity_holds_for_every_caller(standard, monkeypatch):
    data = session.turn_off(standard)
    assert data["session"] is None
    for sid in (None, "s-9"):
        if sid:
            monkeypatch.setenv("TENDMEM_SESSION", sid)
        with pytest.raises(session.CaptureOff, match="no runtime identity"):
            standard.capture(basic_input())


def test_only_a_person_deleting_the_marker_ends_the_switch(standard, monkeypatch):
    monkeypatch.setenv("TENDMEM_SESSION", "s-1")
    session.turn_off(standard)
    assert not hasattr(session, "new_session")
    monkeypatch.setenv("TENDMEM_SESSION", "s-2")
    with pytest.raises(session.CaptureOff):
        standard.capture(basic_input())
    session.marker_path(standard).unlink()
    assert standard.capture(basic_input()).id


def test_a_marker_too_deep_to_parse_fails_closed(standard):
    path = session.marker_path(standard)
    path.parent.mkdir(parents=True)
    path.write_text("[" * 200000 + "]" * 200000, encoding="utf-8")
    with pytest.raises(session.CaptureOff, match="cannot be read"):
        standard.capture(basic_input())


def test_codex_thread_switch_holds_for_any_thread(standard, monkeypatch):
    """Codex reports no session end, so a switch from a thread holds for
    every thread until a person deletes the marker."""
    monkeypatch.setenv("CODEX_THREAD_ID", "t-1")
    assert session.turn_off(standard)["session"] == "t-1"
    for thread in ("t-1", "t-2"):
        monkeypatch.setenv("CODEX_THREAD_ID", thread)
        with pytest.raises(session.CaptureOff, match="t-1"):
            standard.capture(basic_input())
    monkeypatch.delenv("CODEX_THREAD_ID")
    with pytest.raises(session.CaptureOff):
        standard.capture(basic_input())
    session.marker_path(standard).unlink()
    assert standard.capture(basic_input()).id


def test_cli_capture_off_never_opens_the_transcript(standard, monkeypatch, capsys):
    from tendmemory import cli

    def opened(*a, **k):
        raise AssertionError("the transcript was opened with capture off")

    monkeypatch.setattr(cli, "_transcript", opened)
    monkeypatch.setenv("TENDMEM_CAPTURE", "off")
    assert run("--store", str(standard.root), "capture", "--claim", "X is y.", "--subject", "project/x",
               "--source", "session:a", "--transcript", "t.jsonl") == 1
    assert "capture is off" in capsys.readouterr().err


def test_marker_off_applies_in_an_inbox_store(tmp_path, clock, monkeypatch):
    several = make_store(tmp_path, clock, "standard", writers="several")
    monkeypatch.setenv("TENDMEM_CAPTURE", "off")
    before = written(several)
    with pytest.raises(session.CaptureOff):
        several.capture(basic_input())
    assert written(several) == before


def test_bad_session_id_fails_closed(standard, monkeypatch):
    assert not session.valid_session_id("abc\n") and not session.valid_session_id("../escape")
    assert session.valid_session_id("abc-1.2_3")
    monkeypatch.setenv("TENDMEM_SESSION", "../escape")
    with pytest.raises(session.CaptureOff):
        standard.capture(basic_input())
    with pytest.raises(ValueError):
        session.turn_off(standard)


def test_a_marker_that_is_not_a_file_fails_closed(standard):
    session.marker_path(standard).mkdir(parents=True)
    with pytest.raises(session.CaptureOff, match="cannot be read"):
        standard.capture(basic_input())


def test_a_corrupt_marker_fails_closed(standard):
    path = session.marker_path(standard)
    path.parent.mkdir(parents=True)
    path.write_text("not json", encoding="utf-8")
    with pytest.raises(session.CaptureOff, match="cannot be read"):
        standard.capture(basic_input())


@pytest.mark.skipif(sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs POSIX permissions and a non-root user")
def test_a_marker_behind_a_permission_error_fails_closed(standard):
    """The real path, no mock: lstat on a marker in a directory the kernel
    cannot search raises PermissionError, which reads as off."""
    local = standard.root / ".local"
    local.mkdir(exist_ok=True)
    os.chmod(local, 0)
    try:
        with pytest.raises(session.CaptureOff, match="cannot be read"):
            standard.capture(basic_input())
    finally:
        os.chmod(local, 0o755)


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


def test_cli_session_capture_off_with_no_session_id(standard, capsys):
    assert run("--store", str(standard.root), "session", "capture-off") == 0
    assert "no session id" in capsys.readouterr().out
    assert run("--store", str(standard.root), "session", "status") == 0
    assert "capture: off" in capsys.readouterr().out


def test_there_is_no_command_that_turns_capture_back_on():
    p = build_parser()
    sub = next(a for a in p._actions if getattr(a, "choices", None) and "session" in a.choices)
    actions = next(a for a in sub.choices["session"]._actions if getattr(a, "choices", None))
    assert set(actions.choices) == {"capture-off", "status"}
