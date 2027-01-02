"""`tendmem connect claude-code`: exact changes, no surprises, and a full undo."""
import io
import json
import os
import re
import shlex
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

from tendmemory import __version__, cli, connect, person
from tendmemory.store import Store

REPO = Path(__file__).resolve().parents[1]
SECRET = "sk-do-not-print-me"
LOCAL = ".claude/settings.local.json"


@pytest.fixture
def place(tmp_path, monkeypatch):
    """An empty project, a store beside it, and a home with no settings."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home"))
    monkeypatch.setattr(connect, "check_command", lambda: None)
    project = tmp_path / "my project"
    project.mkdir()
    store, _ = Store.init(tmp_path / "store")
    return project, store


def run(place, *args):
    project, store = place
    return cli.main(["--store", str(store.root), "connect", "claude-code", str(project), *args])


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def put(project, data, name=LOCAL):
    path = project / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else json.dumps(data, indent=2).encode() + b"\n")
    return path


def settings(project):
    return json.loads((project / LOCAL).read_text(encoding="utf-8"))


def start(place, monkeypatch, **env):
    project, store = place
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "s-1"})))
    assert cli.main(["--store", str(store.root), "adapter", "claude-code-start"]) == 0


def test_it_writes_what_the_guide_says_to_do_by_hand(place):
    project, store = place
    assert run(place, "--yes") == 0
    guide = json.loads((REPO / "adapters/claude-code/settings.json").read_text(encoding="utf-8"))
    guide["env"]["TENDMEM_STORE"] = str(store.root)
    guide["permissions"]["deny"] = [connect.read_rule(str(store.root))]
    assert settings(project) == guide
    by_hand = {p.name: p.read_bytes().replace(b"\r\n", b"\n")
               for p in (REPO / "adapters/claude-code/commands").iterdir()}
    assert {p.name: p.read_bytes() for p in (project / ".claude/commands").iterdir()} == by_hand
    assert {n + ".md" for n in connect.COMMANDS} == set(by_hand)
    assert {p.name for p in files("tendmemory").joinpath("claude_code").iterdir()} == set(by_hand)


def test_every_command_it_installs_exists_in_this_version():
    parser, count = cli.build_parser(), 0
    lines = [hook["command"] for _, group in connect.HOOKS for hook in group["hooks"]]
    for name in connect.COMMANDS:
        for block in re.findall(r"```sh\n(.*?)```", connect.template(name).decode("utf-8"), re.S):
            lines += block.strip().splitlines()
    for text in lines:
        tokens = shlex.split(text.replace('"event:CONDITION"', '"event:It changes."'))
        assert tokens[0] == "tendmem"
        parser.parse_args(tokens[1:])
        count += 1
    assert count == 9


@pytest.mark.parametrize("before", [None, {}, {"env": {"API_KEY": SECRET}, "permissions": {"deny": ["Read(x)"]},
                                              "hooks": {"SessionStart": [{"hooks": []}]}, "é": [1.5, None]}])
def test_remove_puts_everything_back(place, before):
    project, store = place
    (project / "README.md").write_text("hi", encoding="utf-8")
    if before is not None:
        put(project, json.dumps(before, indent=2, ensure_ascii=False).encode("utf-8") + b"\n")
    original, held = tree(project), tree(store.root)
    assert run(place, "--yes") == 0
    assert tree(project) != original
    assert run(place, "--remove", "--yes") == 0
    backups = {".claude/tendmem/" + n for n in (".gitignore", "settings.local.json.before-connect",
                                               "settings.local.json.before-remove")}
    now = tree(project)
    if before is None:
        assert now == original and not (project / ".claude").exists()
    else:
        assert set(now) - set(original) == backups
        assert {k: now[k] for k in original} == original
        assert now[".claude/tendmem/settings.local.json.before-connect"] == original[LOCAL]
    assert {k for k in tree(store.root)} == set(held)


def test_dry_run_and_a_missing_answer_write_nothing(place, capsys, monkeypatch):
    project, store = place
    put(project, {"env": {"API_KEY": SECRET}})
    original = tree(project)
    assert run(place, "--dry-run") == 0
    shown = capsys.readouterr().out
    assert run(place) == 1
    out = capsys.readouterr()
    assert "run it again with --yes" in out.err and out.out.strip() in shown
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: "")
    assert run(place) == 0
    assert tree(project) == original
    monkeypatch.setattr(person, "ask", lambda prompt: "y")
    assert run(place) == 0
    # What was shown is what was added, and nothing of the person's.
    assert SECRET not in shown + capsys.readouterr().out
    added = settings(project)
    for value in (added["env"]["TENDMEM_STORE"], added["hooks"]["PreToolUse"][0], added["permissions"]["deny"][0]):
        assert json.dumps(value) in shown
    for name in connect.COMMANDS:
        for text in connect.template(name).decode("utf-8").splitlines():
            assert "  | " + text in shown


def test_remove_can_be_previewed(place, capsys):
    project, _ = place
    put(project, {"env": {"API_KEY": SECRET}})
    run(place, "--yes")
    original = tree(project)
    capsys.readouterr()
    assert run(place, "--remove", "--dry-run") == 0
    out = capsys.readouterr().out
    assert tree(project) == original
    assert "Delete .claude/commands/tendmem-off.md" in out and "env.TENDMEM_STORE" in out and SECRET not in out


@pytest.mark.parametrize("raw", [
    b'{"env": {"K": "%s"}, // note\n}' % SECRET.encode(), b'{"env": {}, "env": {"K": "v"}}', b"[]", b"\xff{}",
    b'{"hooks": []}', b'{"permissions": {"deny": "%s"}}' % SECRET.encode(), b'{"a": NaN}',
    b'{"env": null}', b'{"hooks": null}', b'{"hooks": {"SessionStart": null}}', b'{"permissions": {"deny": null}}',
])
def test_settings_it_cannot_read_exactly_are_left_alone(place, capsys, raw):
    project, _ = place
    put(project, raw)
    assert run(place, "--yes") == 1
    err = capsys.readouterr().err
    assert "left alone" in err and SECRET not in err
    assert tree(project) == {LOCAL: raw}


def test_keeps_spacing_line_endings_and_the_final_newline(place):
    project, _ = place
    put(project, b'{\r\n\t"model": "x"\r\n}')
    assert run(place, "--yes") == 0
    raw = (project / LOCAL).read_bytes()
    assert raw.startswith(b'{\r\n\t"model": "x",\r\n\t"env": {\r\n\t\t"TENDMEM') and raw.endswith(b"\r\n}")
    assert raw.count(b"\n") == raw.count(b"\r\n")


@pytest.mark.parametrize("raw, said", [(b'{"model":"x"}', True), (b'{\n  "model": "x"\n}\n', False)])
def test_it_says_when_the_files_spacing_will_change(place, capsys, raw, said):
    project, _ = place
    put(project, raw)
    assert run(place, "--dry-run") == 0
    assert ("spacing changes" in capsys.readouterr().out) is said


@pytest.mark.skipif(os.name == "nt", reason="Windows has no mode bits to keep")
def test_it_keeps_the_settings_files_permissions(place):
    project, _ = place
    put(project, {}).chmod(0o640)
    assert run(place, "--yes") == 0
    assert (project / LOCAL).stat().st_mode & 0o777 == 0o640


def other_hook(command, **extra):
    return {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": command, **extra}]}]}}


@pytest.mark.parametrize("name, data, said", [
    (LOCAL, {"env": {"TENDMEM_STORE": SECRET}}, "already sets env.TENDMEM_STORE"),
    (LOCAL, other_hook("tendmem --store x adapter claude-code-start"), "different Tend hook"),
    (LOCAL, {"hooks": {"SessionStart": [connect.HOOKS[0][1], *other_hook("tendmem --store x adapter "
                                        "claude-code-start")["hooks"]["SessionStart"]]}}, "different Tend hook"),
    (LOCAL, {"hooks": {"SessionStart": [connect.HOOKS[0][1]] * 2}}, "different Tend hook"),
    (LOCAL, {"hooks": {"Stop": [connect.HOOKS[0][1]]}}, "different Tend hook"),
    (".claude/settings.json", other_hook("tendmem", args=["adapter", "claude-code-start"]), "run twice"),
    ("../home/settings.json", other_hook(connect.START), "run twice"),
    ("../home/settings.json", {"enabledPlugins": {"tendmemory@tendmemory": True}}, "plugin is on"),
    (".claude/commands/tendmem-off.md", b"mine", "Move it"),
])
def test_it_stops_on_a_collision(place, capsys, name, data, said):
    project, _ = place
    put(project, data, name)
    original = tree(project)
    assert run(place, "--yes") == 1
    err = capsys.readouterr().err
    assert said in err and SECRET not in err
    assert tree(project) == original


def test_a_plugin_turned_off_for_this_project_is_no_collision(place):
    project, _ = place
    put(project, {"enabledPlugins": {"tendmemory@tendmemory": True}}, "../home/settings.json")
    put(project, {"enabledPlugins": {"tendmemory@tendmemory": False}})
    assert run(place, "--yes") == 0


def test_remove_keeps_what_was_there_before_and_what_changed_since(place, capsys):
    project, store = place
    event, group = connect.HOOKS[0]
    put(project, {"env": {"TENDMEM_RUNTIME": "claude-code"}, "hooks": {event: [group]}})
    put(project, connect.template("tendmem-off"), ".claude/commands/tendmem-off.md")
    assert run(place, "--yes") == 0
    data = settings(project)
    assert data["hooks"][event] == [group]  # not a second copy
    data["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 5
    data["permissions"]["allow"] = ["Bash(ls)"]
    put(project, data)
    (project / ".claude/commands/tendmem-start.md").write_text("edited", encoding="utf-8")
    capsys.readouterr()
    assert run(place, "--remove", "--yes") == 0
    out = capsys.readouterr().out
    assert "Keep .claude/commands/tendmem-start.md" in out and "Keep hooks.PreToolUse" in out
    assert settings(project) == {"env": {"TENDMEM_RUNTIME": "claude-code"}, "permissions": {"allow": ["Bash(ls)"]},
                                 "hooks": {event: [group], "PreToolUse": data["hooks"]["PreToolUse"]}}
    assert sorted(p.name for p in (project / ".claude/commands").iterdir()) == ["tendmem-off.md", "tendmem-start.md"]


def test_connecting_twice_changes_nothing_and_repairs_what_is_missing(place, capsys):
    project, store = place
    run(place, "--yes")
    original = tree(project)
    assert run(place, "--yes") == 0
    assert "Nothing to change" in capsys.readouterr().out and tree(project) == original
    (project / ".claude/commands/tendmem-off.md").unlink()
    data = settings(project)
    del data["hooks"]["PostToolUse"]
    put(project, data)
    assert run(place, "--status") == 1
    out = capsys.readouterr().out
    assert "installed: partly. Missing or changed: .claude/commands/tendmem-off.md, hooks.PostToolUse" in out
    assert run(place, "--yes") == 0
    assert run(place, "--status") == 0
    assert run(place, "--remove", "--yes") == 0
    assert not (project / LOCAL).exists() and not (project / ".claude/commands").exists()


def test_another_store_needs_a_disconnect_first(place, tmp_path, capsys):
    project, _ = place
    run(place, "--yes")
    original = tree(project)
    second, _ = Store.init(tmp_path / "second")
    assert run((project, second), "--yes") == 1
    assert "connected to another store" in capsys.readouterr().err and tree(project) == original


@pytest.mark.parametrize("args", [(), ("--remove",)])
def test_settings_that_change_during_the_question_are_not_overwritten(place, capsys, monkeypatch, args):
    project, _ = place
    put(project, {})
    if args:
        run(place, "--yes")
    edited = {}

    def answer(prompt):
        edited.update(tree(project), **{LOCAL: b'{"new": 1}'})
        put(project, edited[LOCAL])
        return "y"

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", answer)
    assert run(place, *args) == 1
    assert "changed while you were asked" in capsys.readouterr().err and tree(project) == edited


def test_a_write_that_fails_partway_can_be_removed(place, monkeypatch, capsys):
    project, _ = place
    original = tree(project)

    def full(*args):
        raise PermissionError(13, "no", LOCAL)

    with monkeypatch.context() as m:
        m.setattr(connect, "_edit", full)
        assert run(place, "--yes") == 1
    assert (project / ".claude/commands/tendmem-off.md").exists() and not (project / LOCAL).exists()
    assert run(place, "--remove", "--yes") == 0
    assert tree(project) == original and not (project / ".claude").exists()


@pytest.mark.parametrize("change", [{"files": {"../../README": "0" * 64}}, {"version": 2}, {"extra": 1}, {"hooks": [1]},
                                    {"env": {"API_KEY": SECRET}}, {"env": {"TENDMEM_STORE": "/elsewhere"}},
                                    {"hooks": [["SessionStart", {"hooks": []}]]}, {"deny": ["Read(x)"]},
                                    {"made": ["permissions.allow"]}, {"made": [["env"]]},
                                    {"store": "//server/share/m", "env": {}, "deny": []}])
def test_a_record_it_did_not_write_removes_nothing(place, capsys, change):
    project, _ = place
    (project / "README.md").write_text("hi", encoding="utf-8")
    run(place, "--yes")
    path = project / ".claude/tendmem/connected.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **change}), encoding="utf-8")
    original = tree(project)
    assert run(place, "--remove", "--yes") == 1
    assert "is damaged" in capsys.readouterr().err and tree(project) == original


def test_status_tells_installed_from_has_run(place, monkeypatch, capsys):
    project, store = place
    assert run(place, "--status") == 1
    assert "installed: no" in capsys.readouterr().out
    monkeypatch.setattr(connect, "_now", lambda: "2026-12-07T12:00:00Z")
    start(place, monkeypatch)  # before connecting: does not count
    monkeypatch.setattr(connect, "_now", lambda: "2026-12-07T12:00:05Z")
    run(place, "--yes")
    capsys.readouterr()
    assert run(place, "--status") == 0
    out = capsys.readouterr().out
    assert "installed: yes" in out and "has run: no, not since you connected at 2026-12-07T12:00:05Z" in out
    monkeypatch.setattr(connect, "_now", lambda: "2026-12-07T12:00:09Z")
    start(place, monkeypatch)
    capsys.readouterr()
    assert run(place, "--status") == 0
    assert "has run: yes, last at 2026-12-07T12:00:09Z" in capsys.readouterr().out
    marker, = (store.root / ".local/connected").iterdir()
    assert "project" not in marker.name and marker.read_bytes() == b"2026-12-07T12:00:09Z\n"
    assert subprocess.run(["git", "status", "--porcelain"], cwd=store.root, capture_output=True).stdout == b""


def test_another_projects_run_does_not_count(place, tmp_path, monkeypatch, capsys):
    project, store = place
    run(place, "--yes")
    other = tmp_path / "other"
    other.mkdir()
    start((other, store), monkeypatch)
    capsys.readouterr()
    assert run(place, "--status") == 0
    assert "has run: no" in capsys.readouterr().out


def test_capture_off_leaves_no_run_note(place, monkeypatch, capsys):
    project, store = place
    run(place, "--yes")
    assert cli.main(["--store", str(store.root), "session", "capture-off"]) == 0
    start(place, monkeypatch)
    assert not (store.root / ".local/connected").exists()
    capsys.readouterr()
    run(place, "--status")
    assert "has run: unknown" in capsys.readouterr().out


def test_it_warns_when_git_would_commit_the_settings(place, capsys, tmp_path, monkeypatch):
    # Claude Code adds its local settings to a person's global ignore file.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    project, _ = place
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    run(place, "--yes")
    assert "Git does not ignore .claude/settings.local.json" in capsys.readouterr().err
    listed = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=project, capture_output=True, text=True)
    assert ".claude/tendmem" not in listed.stdout and "settings.local.json" in listed.stdout
    run(place, "--remove", "--yes")
    (project / ".gitignore").write_text(".claude/settings.local.json\n", encoding="utf-8")
    capsys.readouterr()
    run(place, "--yes")
    assert capsys.readouterr().err == ""


def test_the_home_directory_is_refused(place, monkeypatch, capsys):
    project, _ = place
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(project / ".claude"))
    assert run(place, "--yes") == 1
    assert "settings for every project" in capsys.readouterr().err and tree(project) == {}


@pytest.mark.parametrize("folder", [".claude", ".claude/commands"])
def test_a_linked_folder_is_refused(place, tmp_path, folder):
    project, _ = place
    other = tmp_path / "elsewhere"
    other.mkdir()
    (project / folder).parent.mkdir(exist_ok=True)
    try:
        (project / folder).symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable")
    assert run(place, "--yes") == 1
    assert not list(other.iterdir())


def test_read_rule_names_the_store_the_way_claude_code_reads_it():
    assert connect.read_rule("/home/me/memory") == "Read(//home/me/memory/history/**)"
    for bad in ("/home/me/mem*", "/srv/(x)/m", "//server/share/m"):
        with pytest.raises(connect.ConnectError):
            connect.read_rule(bad)
    if os.name == "nt":
        assert connect.read_rule("C:\\Users\\me\\m") == "Read(//c/Users/me/m/history/**)"


@pytest.mark.parametrize("found, said", [(False, "not on your PATH"), ("tendmem 0.0.1", "this one is"), (__version__, None)])
def test_the_command_on_path_must_be_this_version(tmp_path, monkeypatch, found, said):
    folder = tmp_path / "bin"
    folder.mkdir()
    if found:
        text = found if " " in found else "tendmem " + found
        script = folder / ("tendmem.bat" if os.name == "nt" else "tendmem")
        script.write_text("@echo %s\n" % text if os.name == "nt" else "#!/bin/sh\necho '%s'\n" % text, encoding="utf-8")
        script.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(folder) + (os.pathsep + os.path.join(os.environ["SYSTEMROOT"], "System32")
                                              if os.name == "nt" else os.pathsep + "/bin"))
    if said is None:
        connect.check_command()
    else:
        with pytest.raises(connect.ConnectError, match=said):
            connect.check_command()


def test_a_command_file_edited_during_the_question_is_kept(place, monkeypatch, capsys):
    project, _ = place
    run(place, "--yes")
    edited = project / ".claude/commands/tendmem-start.md"

    def answer(prompt):
        edited.write_text("mine", encoding="utf-8")
        return "y"

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", answer)
    capsys.readouterr()
    assert run(place, "--remove") == 0
    assert edited.read_text(encoding="utf-8") == "mine"
    assert "Kept .claude/commands/tendmem-start.md" in capsys.readouterr().out
    assert not (project / ".claude/commands/tendmem-off.md").exists()


def test_a_command_file_is_written_whole_or_not_at_all(place, monkeypatch):
    project, _ = place
    from tendmemory import recordfile

    write, calls = recordfile._write_fd, []

    def halfway(fd, data):
        calls.append(data)
        if data == connect.template("tendmem-close"):
            write(fd, data[:20])
            raise PermissionError(13, "no", "x")
        write(fd, data)

    with monkeypatch.context() as m:
        m.setattr(recordfile, "_write_fd", halfway)
        assert run(place, "--yes") == 1
    assert calls
    assert run(place, "--remove", "--yes") == 0
    assert tree(project) == {}


def test_a_repair_keeps_the_first_backup(place):
    project, _ = place
    put(project, {"env": {"K": "first"}})
    first = (project / LOCAL).read_bytes()
    run(place, "--yes")
    data = settings(project)
    del data["hooks"]["PostToolUse"]
    put(project, data)
    second = (project / LOCAL).read_bytes()
    run(place, "--yes")
    own = project / ".claude/tendmem"
    assert (own / "settings.local.json.before-connect").read_bytes() == first
    assert (own / "settings.local.json.before-connect.2").read_bytes() == second


def test_a_command_from_another_version_can_be_replaced(place, monkeypatch, capsys):
    project, _ = place
    run(place, "--yes")
    template = connect.template
    monkeypatch.setattr(connect, "template", lambda name: template(name) + b"new\n")
    assert run(place, "--yes") == 1
    assert "--remove first" in capsys.readouterr().err
    assert run(place, "--remove", "--yes") == 0
    assert run(place, "--yes") == 0
    (project / ".claude/commands/tendmem-off.md").write_text("mine", encoding="utf-8")
    capsys.readouterr()
    assert run(place, "--yes") == 1
    err = capsys.readouterr().err
    assert "Move it" in err and "--remove" not in err


@pytest.mark.skipif(os.name != "nt", reason="only Windows searches the current directory first")
def test_a_command_in_the_current_directory_does_not_hide_the_one_on_path(tmp_path, monkeypatch):
    for folder, text in (("here", "tendmem 9"), ("bin", "tendmem " + __version__)):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "tendmem.bat").write_text("@echo %s\n" % text, encoding="utf-8")
    monkeypatch.chdir(tmp_path / "here")
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)  # some shells turn that search off
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + os.path.join(os.environ["SYSTEMROOT"], "System32"))
    connect.check_command()


@pytest.mark.parametrize("key", ["settings", "commands", "claude"])
def test_remove_keeps_an_empty_setting_someone_added(place, key):
    project, _ = place
    run(place, "--yes")
    put(project, {**settings(project), key: {}})
    assert run(place, "--remove", "--yes") == 0
    assert settings(project) == {key: {}}


def test_a_relative_folder_on_path_counts_as_it_does_for_a_shell(tmp_path, monkeypatch):
    for folder, text in (("tools", "tendmem 0.0.1"), ("bin", "tendmem " + __version__)):
        (tmp_path / folder).mkdir()
        script = tmp_path / folder / ("tendmem.bat" if os.name == "nt" else "tendmem")
        script.write_text("@echo %s\n" % text if os.name == "nt" else "#!/bin/sh\necho '%s'\n" % text, encoding="utf-8")
        script.chmod(0o755)
    system = os.path.join(os.environ["SYSTEMROOT"], "System32") if os.name == "nt" else "/bin"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", os.pathsep.join(["tools", str(tmp_path / "bin"), system]))
    with pytest.raises(connect.ConnectError, match="0.0.1"):
        connect.check_command()


def test_remove_takes_a_command_file_whose_line_endings_changed(place):
    project, _ = place
    run(place, "--yes")
    path = project / ".claude/commands/tendmem-start.md"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert run(place, "--remove", "--yes") == 0
    assert tree(project) == {}


def test_remove_says_when_it_keeps_a_changed_read_rule(place, capsys):
    project, store = place
    run(place, "--yes")
    data = settings(project)
    data["permissions"]["deny"] = [connect.read_rule(str(store.root)).replace("/history/**", "/**"), "Read(x)"]
    put(project, data)
    capsys.readouterr()
    assert run(place, "--remove", "--yes") == 0
    assert "Keep permissions.deny" in capsys.readouterr().out
    assert settings(project) == {"permissions": {"deny": data["permissions"]["deny"]}}
