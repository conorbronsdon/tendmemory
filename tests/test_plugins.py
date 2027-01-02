"""The Claude Code and Codex plugins: each is its adapter directory plus a
manifest, listed by a marketplace file at the root of the repository."""
import io
import json
import re
import shlex
from importlib.resources import files
from pathlib import Path

import pytest

from tendmemory import demo as dm
from tendmemory.cli import build_parser, main
from test_transcripts import RESTATED, claude_code_sample

REPO = Path(__file__).resolve().parents[1]
CLAUDE = REPO / "adapters" / "claude-code"
CODEX = REPO / "adapters" / "codex"
STORE_OPTION = "${user_config.store}"
SKILLS = ("start", "close", "off", "curate", "review")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def hook_commands():
    return [(event, hook) for event, groups in load(CLAUDE / "hooks" / "hooks.json")["hooks"].items()
            for group in groups for hook in group["hooks"]]


@pytest.mark.parametrize("market, manifest, source", [
    (REPO / ".claude-plugin/marketplace.json", CLAUDE / ".claude-plugin/plugin.json", "./adapters/claude-code"),
    (REPO / ".agents/plugins/marketplace.json", CODEX / ".codex-plugin/plugin.json",
     {"source": "local", "path": "./adapters/codex"}),
])
def test_marketplace_lists_the_plugin(market, manifest, source):
    entry, = load(market)["plugins"]
    assert entry["source"] == source
    assert (load(market)["name"], entry["name"], load(manifest)["name"]) == ("tendmemory",) * 3


def test_plugin_versions_match_the_launcher():
    # npm/check_version.py ties the launcher's version to the Python package.
    expected = load(REPO / "npm" / "package.json")["version"]
    for path in (CLAUDE / ".claude-plugin/plugin.json", CODEX / ".codex-plugin/plugin.json"):
        assert load(path)["version"] == expected


def test_claude_plugin_runs_the_same_hooks_as_the_manual_setup():
    """Same events, matchers, commands and timeouts. The plugin names its
    store and runtime in the arguments, since it cannot set variables."""
    plugin = load(CLAUDE / "hooks" / "hooks.json")["hooks"]
    for groups in plugin.values():
        for group in groups:
            for hook in group["hooks"]:
                args = hook.pop("args")
                assert args[:4] == ["--runtime", "claude-code", "--store", STORE_OPTION]
                hook["command"] = " ".join([hook["command"], *args[4:]])
    assert plugin == load(CLAUDE / "settings.json")["hooks"]


def test_claude_plugin_commands_parse():
    server = load(CLAUDE / ".mcp.json")["mcpServers"]["tendmemory"]
    assert server["command"] == "tendmem" and server["env"] == {"TENDMEM_REMOTE_OFFLINE": "1"}
    assert server["args"][-1] == "mcp"  # no --allow-requests: read tools only
    for args in [server["args"]] + [hook["args"] for _, hook in hook_commands()]:
        parsed = build_parser().parse_args(args)
        assert (parsed.store, parsed.runtime) == (STORE_OPTION, "claude-code")


def test_claude_start_hook_hands_its_store_to_later_calls(tmp_path, monkeypatch, capsys):
    demo = dm.build(tmp_path / "it's a demo")
    env_file = tmp_path / "env.sh"
    monkeypatch.setenv("CLAUDE_ENV_FILE", str(env_file))
    # The shell already points somewhere else. The plugin's choice wins.
    monkeypatch.setenv("TENDMEM_STORE", str(tmp_path / "another"))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "s-1"})))
    args = [hook["args"] for event, hook in hook_commands() if event == "SessionStart"][0]
    assert main([str(demo.store.root) if a == STORE_OPTION else a for a in args]) == 0
    assert "corvane-approval-pending" in capsys.readouterr().out
    exported = dict(shlex.split(line)[1].split("=", 1) for line in env_file.read_text(encoding="utf-8").splitlines())
    assert exported == {"TENDMEM_SESSION": "s-1", "TENDMEM_STORE": str(demo.store.root),
                        "TENDMEM_RUNTIME": "claude-code"}


@pytest.mark.parametrize("env_file", [None, "a directory"])
def test_claude_start_hook_says_when_later_calls_would_use_another_store(tmp_path, monkeypatch, capsys, env_file):
    demo = dm.build(tmp_path / "demo")
    monkeypatch.delenv("CLAUDE_ENV_FILE", raising=False)
    if env_file:  # it cannot be written
        monkeypatch.setenv("CLAUDE_ENV_FILE", str(tmp_path))
    monkeypatch.setenv("TENDMEM_STORE", str(tmp_path / "another"))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "s-1"})))
    assert main(["--store", str(demo.store.root), "adapter", "claude-code-start"]) == 0
    out = capsys.readouterr().out
    assert "Right after tendmem, add --store %s. Do this" % shlex.quote(str(demo.store.root)) in out


def test_claude_capture_without_an_env_file_still_sees_a_restated_page(tmp_path, monkeypatch, capsys):
    """The options the start hook prints give a later capture its trust check."""
    demo = dm.build(tmp_path / "a $HOME `demo`")
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(claude_code_sample(), encoding="utf-8")
    monkeypatch.delenv("CLAUDE_ENV_FILE", raising=False)
    monkeypatch.setenv("TENDMEM_STORE", str(tmp_path / "another"))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "s-1",
                                                             "transcript_path": str(transcript)})))
    assert main(["--store", str(demo.store.root), "adapter", "claude-code-start"]) == 0
    out = capsys.readouterr().out
    store = shlex.split(re.search(r"add (--store .+?) and after tendmem capture", out)[1])
    extra = shlex.split(re.search(r"tendmem capture add (--transcript .+?)\. Do this", out)[1])
    assert main([*store, "capture", *extra, "--claim", RESTATED, "--subject", "project/infra/ttl",
                 "--source", "session:x", "--invalidated-if", "event:It changes."]) == 0
    assert demo.store.get("project-infra-ttl").record["authority"] == "untrusted"


def test_claude_plugin_commands_name_their_store():
    """The manual commands, with the store in every call: a shell that never
    got the hook's exports still uses the store chosen in the plugin. Claude
    Code does not fill in options in `allowed-tools`, so that line is left out. Single quotes
    keep a `$` or a backtick in the path literal."""
    prefix = "tendmem --runtime claude-code --store '%s' " % STORE_OPTION
    assert load(CLAUDE / ".claude-plugin/plugin.json")["commands"] == "./plugin-commands/"
    manual = {p.name: re.sub(r"^allowed-tools: .*\n", "", p.read_text(encoding="utf-8"), flags=re.M)
              for p in (CLAUDE / "commands").iterdir()}
    plugin = {p.name: p.read_text(encoding="utf-8") for p in (CLAUDE / "plugin-commands").iterdir()}
    assert {name: text.replace(prefix, "tendmem ") for name, text in plugin.items()} == manual
    for text in plugin.values():
        calls = re.findall(r"(?:^ *|`)(tendmem [^\n]*)", text, re.M)
        assert calls and all(call.startswith(prefix) for call in calls)


def test_codex_skills_match_the_packaged_ones():
    assert sorted(p.name for p in (CODEX / "skills").iterdir()) == sorted("tendmem-" + n for n in SKILLS)
    for name in SKILLS:
        folder = CODEX / "skills" / ("tendmem-" + name)
        assert (folder / "agents/openai.yaml").read_text(encoding="utf-8") == (
            "policy:\n  allow_implicit_invocation: false\n")
        if name == "close":
            continue  # reads the Codex transcript, so it follows the prompt instead
        template = files("tendmemory").joinpath("skills", name + ".md").read_text(encoding="utf-8")
        assert (folder / "SKILL.md").read_text(encoding="utf-8") == template.replace("RUNTIME_NAME", "codex")


def test_codex_close_skill_matches_the_close_prompt():
    def body(path):
        return path.read_text(encoding="utf-8").split("---\n", 2)[2]

    skill = body(CODEX / "skills/tendmem-close/SKILL.md")
    assert skill.count("tendmem --runtime codex ") == 3
    assert skill.replace("tendmem --runtime codex ", "tendmem ") == body(CODEX / "prompts/tendmem-close.md")


def test_codex_skill_commands_parse():
    parser, count = build_parser(), 0
    for path in sorted((CODEX / "skills").rglob("SKILL.md")):
        for block in re.findall(r"```sh\n(.*?)```", path.read_text(encoding="utf-8"), re.S):
            for line in block.strip().splitlines():
                tokens = shlex.split(line.replace('"event:CONDITION"', '"event:It changes."'))
                assert tokens[0] == "tendmem" and parser.parse_args(tokens[1:]).runtime == "codex"
                count += 1
    assert count == 11
