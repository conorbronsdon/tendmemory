"""The Claude Code and Codex adapters (ROADMAP stage 1; DESIGN section 10).

Every `tendmem` command an adapter file shows in a `sh` block runs here
against a demo store, so a documented command that stops working fails the
build. Each adapter loads the hot set through the kernel and hands the
kernel the session transcript."""
import io
import json
import os
import re
import shlex
from pathlib import Path

import pytest

from tendmemory import demo as dm
from tendmemory.cli import build_parser, main
from test_transcripts import RESTATED, claude_code_sample, codex_sample

REPO = Path(__file__).resolve().parents[1]
ADAPTERS = REPO / "adapters"
BLOCK = re.compile(r"```sh\n(.*?)```", re.S)


def commands(path):
    out = []
    for block in BLOCK.findall(path.read_text(encoding="utf-8")):
        for line in block.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                out.append(line)
    return out


def adapter_files(name):
    return sorted((ADAPTERS / name).rglob("*.md"))


FILLS = {"CLAIM": "The adapter test suite runs with pytest -q.", "SOURCE": "session:adapter-test/turn-1",
         "QUERY": "Corvane approval", "QUOTE": "pytest -q",
         "event:CONDITION": "event:The test command changes."}


def run_line(line, n, monkeypatch, capsys):
    tokens = shlex.split(line)
    env = {}
    while tokens and re.match(r"^[A-Z_]+=", tokens[0]):
        k, _, v = tokens.pop(0).partition("=")
        env[k] = v
    assert tokens[0] == "tendmem", line
    args = [FILLS.get(t, t) for t in tokens[1:]]
    args = ["project/infra/adapter-%d" % n if a == "SUBJECT" else a for a in args]
    with monkeypatch.context() as m:
        for k, v in env.items():
            m.setenv(k, v)
        code = main(args)
    out = capsys.readouterr()
    return code, out.out, out.err


def _demo(tmp_path):
    return dm.build(tmp_path / "demo")


def _check_adapter(name, demo, monkeypatch, capsys):
    files = adapter_files(name)
    ran = 0
    # The off switch last: after it, capture is refused for the session.
    files.sort(key=lambda p: p.name.endswith("-off.md"))
    for path in files:
        for line in commands(path):
            ran += 1
            code, out, err = run_line(line, ran, monkeypatch, capsys)
            assert code == 0, (path.name, line, err)
            if "recall --hot" in line:
                assert "corvane-approval-pending" in out, out
            if line.startswith("tendmem capture"):
                assert "captured record" in out
    assert ran >= 5
    return ran


def test_every_documented_command_parses():
    parser = build_parser()
    for name in ("claude-code", "codex"):
        for path in adapter_files(name) + [ADAPTERS / "README.md"]:
            for line in commands(path):
                tokens = shlex.split(line)
                while re.match(r"^[A-Z_]+=", tokens[0]):
                    tokens.pop(0)
                parser.parse_args([FILLS.get(t, t) for t in tokens[1:]])


def test_claude_code_adapter_runs_against_a_demo_store(tmp_path, monkeypatch, capsys):
    demo = _demo(tmp_path)
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(claude_code_sample(), encoding="utf-8")
    monkeypatch.setenv("TENDMEM_STORE", str(demo.store.root))
    # What the SessionStart hook exports for every later call.
    env_file = tmp_path / "env.sh"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_ENV_FILE", str(env_file))
    hook = json.loads((ADAPTERS / "claude-code" / "settings.json").read_text(encoding="utf-8"))
    command = hook["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    stdin = json.dumps({"session_id": "cc-session-1", "transcript_path": str(transcript),
                        "hook_event_name": "SessionStart", "source": "startup"})
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    code, out, err = run_line(command, 0, monkeypatch, capsys)
    assert code == 0, err
    assert "corvane-approval-pending" in out and "capture: on" in out
    exported = dict(shlex.split(line)[1].split("=", 1) for line in env_file.read_text(encoding="utf-8").splitlines())
    assert exported == {"TENDMEM_SESSION": "cc-session-1", "TENDMEM_TRANSCRIPT": str(transcript),
                        "TENDMEM_TRANSCRIPT_FORMAT": "claude-code"}
    for k, v in exported.items():
        monkeypatch.setenv(k, v)
    _check_adapter("claude-code", demo, monkeypatch, capsys)
    # The transcript reached the kernel: a restated page is untrusted.
    assert main(["capture", "--claim", RESTATED, "--subject", "project/infra/ttl", "--source", "session:x",
                 "--invalidated-if", "event:It changes."]) == 1
    assert "capture is off" in capsys.readouterr().err


def test_claude_code_hook_with_a_restated_page(tmp_path, monkeypatch, capsys):
    demo = _demo(tmp_path)
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(claude_code_sample(), encoding="utf-8")
    monkeypatch.setenv("TENDMEM_STORE", str(demo.store.root))
    monkeypatch.setenv("TENDMEM_TRANSCRIPT", str(transcript))
    monkeypatch.setenv("TENDMEM_TRANSCRIPT_FORMAT", "claude-code")
    assert main(["capture", "--claim", RESTATED, "--subject", "project/infra/ttl", "--source", "session:x",
                 "--invalidated-if", "event:It changes."]) == 0
    assert demo.store.get("project-infra-ttl").record["authority"] == "untrusted"


def test_claude_code_hook_without_env_file_or_hot_set_still_starts(tmp_path, monkeypatch, capsys):
    demo = _demo(tmp_path)
    monkeypatch.setenv("TENDMEM_STORE", str(demo.store.root))
    monkeypatch.delenv("CLAUDE_ENV_FILE", raising=False)
    from tendmemory import hotset

    monkeypatch.setattr(hotset, "MAX_LINES", 0)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "../bad"})))
    assert main(["adapter", "claude-code-start"]) == 0
    out = capsys.readouterr().out
    assert "nothing loaded" in out and "corvane-approval-pending" not in out


def test_codex_adapter_runs_against_a_demo_store(tmp_path, monkeypatch, capsys):
    demo = _demo(tmp_path)
    work = tmp_path / "project"
    work.mkdir()
    monkeypatch.chdir(work)
    home = tmp_path / "codex"
    day = home / "sessions" / "2026" / "12" / "08"
    day.mkdir(parents=True)
    meta = json.dumps({"type": "session_meta", "payload": {"id": "s", "cwd": str(work)}})
    (day / "rollout-2026-12-08T10-00-00-s.jsonl").write_text(meta + "\n" + codex_sample(), encoding="utf-8")
    # A newer session started elsewhere, which read no page: never picked.
    other = json.dumps({"type": "session_meta", "payload": {"id": "o", "cwd": str(tmp_path)}})
    newer = day / "rollout-2026-12-08T11-00-00-o.jsonl"
    newer.write_text(other + "\n", encoding="utf-8")
    os.utime(newer, (2_000_000_000, 2_000_000_000))
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("TENDMEM_STORE", str(demo.store.root))
    _check_adapter("codex", demo, monkeypatch, capsys)
    # The documented capture found the rollout file: a restated page is untrusted.
    line = [c for c in commands(ADAPTERS / "codex" / "AGENTS.md") if c.startswith("tendmem capture")][0]
    code, _, err = run_line(line.replace('"CLAIM"', shlex.quote(RESTATED)), 99, monkeypatch, capsys)
    assert code == 0, err
    assert demo.store.get("project-infra-adapter-99").record["authority"] == "untrusted"


def test_codex_transcript_not_found_is_refused(tmp_path, monkeypatch, capsys):
    demo = _demo(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "empty"))
    monkeypatch.setenv("TENDMEM_STORE", str(demo.store.root))
    assert main(["capture", "--claim", "A claim.", "--subject", "project/x", "--source", "session:a",
                 "--transcript-format", "codex"]) == 1
    assert "no Codex session transcript" in capsys.readouterr().err
