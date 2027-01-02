"""`tendmem connect claude-code`: set up one project for Claude Code, and undo it.

It makes the changes adapters/claude-code/README.md describes by hand: the
slash commands in `.claude/commands/`, and the store, hooks and read rule in
`.claude/settings.local.json`, the settings file Claude Code keeps per machine.

`.claude/tendmem/` holds a record of what was added and a copy of each edited
file, and ignores itself in Git. The record is how `--remove` takes out only
what connect added: something that was there before is never listed, and
something a person changed since no longer matches.

Settings can hold secrets. Output names only the values connect adds or takes
out, never the lines around them.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path

from . import __version__, person, session
from .install_skills import _exists
from .read_receipts import _local_only
from .recordfile import replace_file
from .store import StoreError
from .textsafe import line

COMMANDS = ("tendmem-start", "tendmem-close", "tendmem-off")
START = "tendmem adapter claude-code-start"
QUESTION = "tendmem adapter claude-code-question"
_ASK = {"matcher": "AskUserQuestion", "hooks": [{"type": "command", "command": QUESTION, "timeout": 120}]}
HOOKS = (
    ("SessionStart", {"hooks": [{"type": "command", "command": START}]}),
    ("PreToolUse", _ASK),
    ("PostToolUse", _ASK),
)
RECORD_KEYS = {"version", "connected", "store", "files", "env", "hooks", "deny", "made"}
# What connect can create: files and folders first, then keys in the settings.
PLACES = {"settings", "commands", ".claude"}
MADE = PLACES | {"env", "hooks", "permissions", "permissions.deny",
        *("hooks." + event for event, _ in HOOKS)}
_TIME = "%Y-%m-%dT%H:%M:%SZ"


class ConnectError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).strftime(_TIME)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _show(value) -> str:
    return line(json.dumps(value, ensure_ascii=False))


def template(name: str) -> bytes:
    text = files("tendmemory").joinpath("claude_code", name + ".md").read_text(encoding="utf-8")
    return text.encode("utf-8")


def _env(store: str) -> dict:
    return {"TENDMEM_STORE": store, "TENDMEM_RUNTIME": "claude-code"}


def read_rule(store: str) -> str:
    """The permission rule that keeps Claude Code's Read tool out of history/."""
    path = store.replace("\\", "/") if os.name == "nt" else store
    if path.startswith("//") or re.search(r"[*?\[\](){}!\\]", path):
        raise ConnectError("the store path %s has a character, or a network location, that a Claude Code "
                           "permission rule cannot name safely. Use another path, or set it up by hand" % path)
    drive = re.match(r"([A-Za-z]):/", path)
    if drive:
        path = "/%s/%s" % (drive[1].lower(), path[3:])
    return "Read(/%s/history/**)" % path.rstrip("/")


class Project:
    """The files connect may touch in one project. Never through a link."""

    def __init__(self, path):
        self.root = Path(path).expanduser().resolve(strict=True)
        if not self.root.is_dir():
            raise ConnectError("expected a project directory at %s" % self.root)
        self.claude = self.root / ".claude"
        self.commands = self.claude / "commands"
        self.settings = self.claude / "settings.local.json"
        self.own = self.claude / "tendmem"
        self.record = self.own / "connected.json"
        if self.claude == _user_dir():
            raise ConnectError("%s holds your settings for every project. Name one project's directory"
                               % self.claude)
        for folder in (self.claude, self.commands, self.own):
            _exists(folder, directory=True)

    def name(self, path) -> str:
        return path.relative_to(self.root).as_posix()

    def read(self, path):
        """The file's bytes, or None when there is none."""
        return path.read_bytes() if _exists(path, directory=False) else None


def _user_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").resolve()


def _unique(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key appears twice")
    return out


def _constant(name):
    raise ValueError("%s is not JSON" % name)


def _parse(raw, name) -> dict:
    """Settings as an object. A file this cannot read exactly is left alone:
    writing it back could lose a comment or a repeated key."""
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_constant)
    except (ValueError, RecursionError) as exc:
        # The error's own text can quote the file. Give only the place.
        where = " (line %d)" % exc.lineno if isinstance(exc, json.JSONDecodeError) else ""
        raise ConnectError("%s is not plain JSON%s, so it was left alone" % (name, where)) from None
    if not isinstance(data, dict):
        raise ConnectError("%s is not a JSON object, so it was left alone" % name)
    for path, kind in ((("env",), dict), (("hooks",), dict), (("permissions",), dict),
                       (("permissions", "deny"), list), *((("hooks", event), list) for event, _ in HOOKS)):
        value = data
        for key in path:
            value = value.get(key, kind()) if isinstance(value, dict) else kind()
        if not isinstance(value, kind):  # null included: removing could not put it back
            raise ConnectError("%s has an unexpected %s, so it was left alone" % (name, ".".join(path)))
    return data


def _render(data, raw) -> bytes:
    """Settings as bytes, in the indentation and line endings the file had."""
    text = (raw or b"").decode("utf-8")
    indent = re.match(r"\s*\{\r?\n([ \t]+)\"", text)
    out = json.dumps(data, ensure_ascii=False, indent=indent[1] if indent else 2)
    if not text or text.endswith("\n"):
        out += "\n"
    return (out.replace("\n", "\r\n") if "\r\n" in text else out).encode("utf-8")


def _load_record(project):
    raw = project.read(project.record)
    if raw is None:
        return None
    try:
        rec = json.loads(raw.decode("utf-8"))
        ok = (isinstance(rec, dict) and set(rec) == RECORD_KEYS and rec["version"] == 1
              and isinstance(rec["store"], str) and datetime.strptime(rec["connected"], _TIME)
              # A record can arrive with a cloned project. It may name only
              # what connect itself adds, so removing takes nothing else.
              # read_rule also refuses a store on another machine.
              and isinstance(rec["files"], dict) and set(rec["files"]) <= set(COMMANDS)
              and isinstance(rec["env"], dict) and rec["env"].items() <= _env(rec["store"]).items()
              and isinstance(rec["hooks"], list) and all(h in [list(own) for own in HOOKS] for h in rec["hooks"])
              and isinstance(rec["deny"], list) and read_rule(rec["store"]) and
              all(rule == read_rule(rec["store"]) for rule in rec["deny"])
              and isinstance(rec["made"], list) and set(rec["made"]) <= MADE)
    except (ValueError, TypeError):
        ok = False
    if not ok:
        raise ConnectError("%s is damaged. Undo the setup by hand, then delete that file"
                           % project.name(project.record))
    return rec


def _commands_in(groups) -> list:
    """Every hook command in one event's groups, arguments included."""
    out = []
    for group in groups if isinstance(groups, list) else []:
        for hook in (group.get("hooks") or []) if isinstance(group, dict) else []:
            if isinstance(hook, dict):
                args = hook.get("args")
                out.append(" ".join(map(str, [hook.get("command"), *(args if isinstance(args, list) else [])])))
    return out


def _is_ours(command) -> bool:
    return "claude-code-start" in command or "claude-code-question" in command


def _already_elsewhere(project, local) -> None:
    """Refuse a second setup: each hook would run twice."""
    plugin = {}
    user = _user_dir() / "settings.json"
    shared = project.claude / "settings.json"
    for path, name in ((user, str(user)), (shared, project.name(shared))):
        if not path.is_file():
            continue
        data = _parse(path.read_bytes(), name)
        if any(_is_ours(c) for groups in (data.get("hooks") or {}).values() for c in _commands_in(groups)):
            raise ConnectError("%s already has Tend's hooks, so each would run twice. Remove them first" % name)
        plugin.update(data.get("enabledPlugins") or {})
    plugin.update(local.get("enabledPlugins") or {})
    if any(on and str(key).startswith("tendmemory@") for key, on in plugin.items()):
        raise ConnectError("the tendmemory plugin is on here, so each hook would run twice. Use it, or turn it "
                           "off first")


def check_command() -> None:
    """The hooks and slash commands run `tendmem` from PATH, and nothing else.
    It has to be this version, which has every subcommand they name."""
    # One folder at a time, in order: on Windows a plain search starts in the
    # current directory, and the shell that runs the hooks does not. Elsewhere
    # an empty entry means the current directory.
    folders = [f or "." for f in os.environ.get("PATH", "").split(os.pathsep) if f or os.name != "nt"]
    found = next(filter(None, (shutil.which(os.path.join(f, "tendmem")) for f in folders)), None)
    if not found:
        raise ConnectError("tendmem is not on your PATH, so the hooks could not run. Install it with "
                           "uv tool install tendmemory or pipx install tendmemory")
    try:
        done = subprocess.run([found, "--version"], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=60, stdin=subprocess.DEVNULL)
        said = done.stdout.strip() if done.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        said = ""
    if said != "tendmem " + __version__:
        raise ConnectError("the tendmem on your PATH (%s) is %s, and this one is %s. Hooks use the one on PATH, so "
                           "run connect with that one or update it" % (found, said or "not working", __version__))


class Plan:
    """What connecting would add. Building it writes nothing."""

    def __init__(self, project, store):
        self.project = project
        self.old = _load_record(project)
        if self.old and self.old["store"] != store:
            raise ConnectError("this project is connected to another store, %s. Run tendmem connect claude-code "
                               "--remove first" % self.old["store"])
        self.raw = project.read(project.settings)
        name = project.name(project.settings)
        data = {} if self.raw is None else _parse(self.raw, name)
        _already_elsewhere(project, data)
        self.reformatted = self.raw is not None and _render(data, self.raw) != self.raw
        self.files, self.env, self.hooks, self.deny, self.made = {}, {}, [], [], []

        for command in COMMANDS:
            path, content = project.commands / (command + ".md"), template(command)
            there = project.read(path)
            if there is None:
                self.files[command] = content
            elif there.replace(b"\r\n", b"\n") != content:
                if self.old and self.old["files"].get(command) == _sha(there.replace(b"\r\n", b"\n")):
                    raise ConnectError("%s is from another version of tendmem. Run tendmem connect claude-code "
                                       "--remove first" % project.name(path))
                raise ConnectError("%s exists and is different. Move it, then run this again" % project.name(path))

        env = self._open(data, "env", {})
        for key, value in _env(store).items():
            if key not in env:
                env[key] = self.env[key] = value
            elif env[key] != value:
                raise ConnectError("%s already sets env.%s to something else" % (name, key))
        hooks = self._open(data, "hooks", {})
        for event, group in HOOKS:
            groups = self._open(hooks, event, [], "hooks.")
            if group not in groups:
                groups.append(group)
                self.hooks.append([event, group])
        # Exactly one of each, and nothing of ours under any other event.
        for event, groups in hooks.items():
            if sum(map(_is_ours, _commands_in(groups))) != sum(event == own for own, _ in HOOKS):
                raise ConnectError("%s already has a different Tend hook, or a second one, under %s" % (name, line(event)))
        deny = self._open(self._open(data, "permissions", {}), "deny", [], "permissions.")
        rule = read_rule(store)
        if rule not in deny:
            deny.append(rule)
            self.deny.append(rule)

        self.store = store
        self.edits = bool(self.env or self.hooks or self.deny)
        self.after = _render(data, self.raw) if self.edits else None
        self.empty = not (self.edits or self.files)

    def _open(self, data, key, default, prefix=""):
        if key not in data:
            data[key] = default
            self.made.append(prefix + key)
        return data[key]

    def describe(self) -> list:
        project, out = self.project, []
        for command, content in self.files.items():
            out.append("Create %s:" % project.name(project.commands / (command + ".md")))
            out += ["  | " + text for text in content.decode("utf-8").splitlines()]
        if self.edits:
            out.append("%s %s. Add:" % ("Create" if self.raw is None else "Change", project.name(project.settings)))
            out += _describe_settings(self.env, self.hooks, self.deny)
            if self.reformatted:
                out.append("  The file's spacing changes too. Its other values stay the same.")
        return out

    def record(self) -> dict:
        project, old = self.project, self.old or {}
        made = [*self.made]
        made += [n for n, p in (("settings", project.settings), ("commands", project.commands),
                                (".claude", project.claude)) if not p.exists()]
        return {
            "version": 1, "connected": _now(), "store": self.store,
            "files": {**old.get("files", {}), **{n: _sha(c) for n, c in self.files.items()}},
            "env": {**old.get("env", {}), **self.env},
            "hooks": [h for h in old.get("hooks", []) if h not in self.hooks] + self.hooks,
            "deny": [r for r in old.get("deny", []) if r not in self.deny] + self.deny,
            "made": sorted({*old.get("made", []), *made}),
        }

    def write(self) -> None:
        project = self.project
        if project.read(project.settings) != self.raw:
            raise ConnectError("%s changed while you were asked, so nothing was written. Run it again"
                               % project.name(project.settings))
        record = self.record()
        # The record goes first. If a later write fails, --remove still
        # knows what may be there.
        project.own.mkdir(parents=True, exist_ok=True)
        if project.read(project.own / ".gitignore") is None:
            replace_file(project.own / ".gitignore", b"*\n")
        replace_file(project.record, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        project.commands.mkdir(exist_ok=True)
        for command, content in self.files.items():
            path = project.commands / (command + ".md")
            if project.read(path) is not None:
                raise ConnectError("%s appeared while you were asked. Run tendmem connect claude-code --remove to "
                                   "undo what was written" % project.name(path))
            replace_file(path, content)
        if self.edits:
            _edit(project, self.raw, self.after, "before-connect")


def _describe_settings(env, hooks, deny) -> list:
    return (["  env.%s = %s" % (line(k), _show(v)) for k, v in env.items()]
            + ["  hooks.%s: %s" % (line(event), _show(group)) for event, group in hooks]
            + ["  permissions.deny: %s" % _show(rule) for rule in deny])


def _edit(project, before, after, label) -> None:
    if before is None:
        replace_file(project.settings, after)
        return
    mode = stat.S_IMODE(project.settings.stat().st_mode)
    replace_file(_backup(project, label), before)
    replace_file(project.settings, after)
    os.chmod(project.settings, mode)


def _backup(project, label) -> Path:
    """A new name each time, so an earlier copy is never overwritten."""
    path = first = project.own / ("settings.local.json.%s" % label)
    count = 1
    while os.path.lexists(path):
        count += 1
        path = first.with_name("%s.%d" % (first.name, count))
    return path


class Removal:
    """What removing would take out: each listed thing that still matches."""

    def __init__(self, project):
        self.project = project
        self.rec = rec = _load_record(project)
        if rec is None:
            raise ConnectError("tendmem connect has not set up this project, so there is nothing to remove")
        self.files, self.env, self.hooks, self.deny, self.kept = [], {}, [], [], []
        for command, digest in rec["files"].items():
            path = project.commands / (command + ".md")
            there = project.read(path)
            if there is not None and _sha(there.replace(b"\r\n", b"\n")) == digest:
                self.files.append((path, there))
            elif there is not None:
                self.kept.append(project.name(path))
        self.raw = project.read(project.settings)
        data = {} if self.raw is None else _parse(self.raw, project.name(project.settings))
        env, hooks = data.get("env") or {}, data.get("hooks") or {}
        for key, value in rec["env"].items():
            if env.get(key) == value:
                self.env[key] = env.pop(key)
            elif key in env:
                self.kept.append("env.%s" % key)
        for event, group in rec["hooks"]:
            groups = hooks.get(event) or []
            if group in groups:
                groups.remove(group)
                self.hooks.append([event, group])
            elif any(_is_ours(c) for c in _commands_in(groups)):
                self.kept.append("hooks.%s" % event)
        deny = (data.get("permissions") or {}).get("deny") or []
        for rule in rec["deny"]:
            if rule in deny:
                deny.remove(rule)
                self.deny.append(rule)
            elif any(rule[:-len("/history/**)")] in str(other) for other in deny):
                self.kept.append("permissions.deny")
        # Innermost first, and only what connect made and nobody filled.
        for name in sorted(set(rec["made"]) - PLACES, key=lambda n: -n.count(".")):
            holder, _, key = name.rpartition(".")
            inside = data.get(holder) if holder else data
            if isinstance(inside, dict) and key in inside and inside[key] in ({}, []):
                del inside[key]
        self.edits = bool(self.env or self.hooks or self.deny)
        self.delete = self.edits and not data and "settings" in rec["made"]
        self.after = _render(data, self.raw) if self.edits and not self.delete else None

    def describe(self) -> list:
        project = self.project
        out = ["Delete %s" % project.name(path) for path, _ in self.files]
        if self.edits:
            out.append("%s %s. Take out:" % ("Delete" if self.delete else "Change", project.name(project.settings)))
            out += _describe_settings(self.env, self.hooks, self.deny)
        out += ["Keep %s, which changed since connect wrote it" % line(name) for name in self.kept]
        return out or ["Nothing connect added is left. Only its own record goes."]

    def write(self) -> None:
        project, rec = self.project, self.rec
        if project.read(project.settings) != self.raw:
            raise ConnectError("%s changed while you were asked, so nothing was written. Run it again"
                               % project.name(project.settings))
        # Settings first, so no hook is left naming something already gone.
        if self.delete:
            project.settings.unlink()
        elif self.edits:
            _edit(project, self.raw, self.after, "before-remove")
        for path, there in self.files:
            now = project.read(path)
            if now == there:
                path.unlink()
            elif now is not None:
                print("Kept %s, which changed while you were asked" % project.name(path))
        project.record.unlink()
        if [p.name for p in project.own.iterdir()] == [".gitignore"]:
            (project.own / ".gitignore").unlink()
            project.own.rmdir()
        for name, folder in (("commands", project.commands), (".claude", project.claude)):
            if name in rec["made"] and folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()


def _marker(store_root, project_root) -> Path:
    key = os.path.normcase(os.path.realpath(project_root))
    return Path(store_root) / ".local" / "connected" / _sha(os.fsencode(key))


def hook_ran(store, session_id) -> None:
    """Note that the start hook ran for this project: one small local file per
    project, a digest of its path and a time. Never a reason to fail a start."""
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if not project or session.capture_off_reason(store, ("session", session_id) if session_id else None):
        return
    try:
        path = _marker(store.root, project)
        for folder in (path.parent.parent, path.parent):
            folder.mkdir(mode=0o700, exist_ok=True)
        if not store._crosses_a_link(path) and _local_only(store, path):
            replace_file(path, (_now() + "\n").encode("ascii"))
    except (OSError, StoreError, ValueError):
        pass


def _last_run(store_root, project_root):
    try:
        text = _marker(store_root, project_root).read_text(encoding="ascii").strip()
        datetime.strptime(text, _TIME)
        return text
    except (OSError, ValueError):
        return None


def status(project) -> int:
    rec = _load_record(project)
    if rec is None:
        print("installed: no. tendmem connect has not set up this project")
        return 1
    gone = []
    for command in COMMANDS:
        if project.read(project.commands / (command + ".md")) is None:
            gone.append(project.name(project.commands / (command + ".md")))
    raw = project.read(project.settings)
    data = {} if raw is None else _parse(raw, project.name(project.settings))
    if (data.get("env") or {}).get("TENDMEM_STORE") != rec["store"]:
        gone.append("env.TENDMEM_STORE")
    for event, group in HOOKS:
        if group not in ((data.get("hooks") or {}).get(event) or []):
            gone.append("hooks.%s" % event)
    if read_rule(rec["store"]) not in ((data.get("permissions") or {}).get("deny") or []):
        gone.append("permissions.deny")
    print("installed: %s" % ("partly. Missing or changed: " + ", ".join(gone) if gone else "yes"))
    print("store: %s" % line(rec["store"]))
    ran = _last_run(rec["store"], project.root)
    if ran and ran >= rec["connected"]:
        print("start hook has run: yes, last at %s" % ran)
    elif (Path(rec["store"]) / ".local" / "capture-off.json").exists():
        print("start hook has run: unknown. Capture is off for this store, so runs are not noted")
    else:
        print("start hook has run: no, not since you connected at %s. Start a new Claude Code session in this "
              "project" % rec["connected"])
    try:
        check_command()
    except ConnectError as exc:
        print("warning: %s" % exc)
        return 1
    return 1 if gone else 0


def _agreed(args) -> bool:
    if args.dry_run:
        print("Dry run. Nothing was written.")
        return False
    if args.yes:
        return True
    if not person.is_interactive():
        raise ConnectError("nothing was written. Show the changes above to the person, then run it again with --yes")
    if person.ask("Make these changes? [y/N] ").strip().lower() in ("y", "yes"):
        return True
    print("Nothing was written.")
    return False


def _unignored(project) -> bool:
    """Whether Git would pick up the settings file, which names a local path."""
    try:
        # Plain git, so a person's global ignore file counts. Outside a
        # repository it exits 128.
        return subprocess.run(["git", "check-ignore", "-q", "--", project.name(project.settings)],
                              cwd=project.root, capture_output=True, timeout=60).returncode == 1
    except (OSError, subprocess.SubprocessError):
        return False


def run(args, open_store) -> int:
    project = Project(args.project)
    if args.status:
        return status(project)
    if args.remove:
        removal = Removal(project)
        print("Disconnect Claude Code in %s" % line(project.root))
        print("\n".join(removal.describe()))
        if _agreed(args):
            removal.write()
            print("Disconnected. Your store was not touched.")
            if project.own.exists():
                print("Copies of your settings from before each edit are in %s/" % project.name(project.own))
        return 0
    store = str(open_store(args).root)
    check_command()
    plan = Plan(project, store)
    if plan.empty:
        print("Nothing to change. Claude Code in %s already uses this store." % line(project.root))
        return 0
    print("Connect Claude Code in %s to the store at %s" % (line(project.root), line(store)))
    print("\n".join(plan.describe()))
    if _agreed(args):
        plan.write()
        print("Connected. Start a new Claude Code session in this project, then run tendmem connect claude-code "
              "--status to see whether the hook ran.")
        if _unignored(project):
            print("Git does not ignore %s, which now names your store's path. Add it to .gitignore before you "
                  "commit." % project.name(project.settings), file=sys.stderr)
    return 0


def add_parser(sub, open_store) -> None:
    s = sub.add_parser("connect", help="set up a project for Claude Code, check the setup or undo it")
    s.add_argument("agent", choices=("claude-code",))
    s.add_argument("project", nargs="?", default=".", help="the project's directory (default: the current one)")
    what = s.add_mutually_exclusive_group()
    what.add_argument("--remove", action="store_true", help="take out what connect added, and nothing else")
    what.add_argument("--status", action="store_true", help="say whether it is installed and whether its hook has run")
    s.add_argument("--dry-run", action="store_true", help="print the exact changes and write nothing")
    s.add_argument("--yes", action="store_true", help="do not ask before writing")
    s.set_defaults(func=lambda args: run(args, open_store))
