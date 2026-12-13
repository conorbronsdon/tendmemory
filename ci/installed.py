"""Exercise an installed tendmemory wheel offline. See docs/INSTALL.md."""
from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tempfile


class SmokeError(Exception):
    pass


def require(ok, message):
    if not ok:
        raise SmokeError(message)


def package_files(dist, prefix: Path):
    # Editable installs can read assets from the checkout even if omitted
    # from a wheel. Require the files in the installed distribution's RECORD.
    files = {f.as_posix() for f in dist.files or ()}
    package = "tendmemory/__init__.py"
    require(package in files, "install the wheel in a fresh virtual environment without -e")
    origin = Path(dist.locate_file(package)).resolve()
    spec = importlib.util.find_spec("tendmemory")
    require(origin.is_relative_to(prefix) and spec and spec.origin and Path(spec.origin).resolve() == origin,
            "tendmemory is being imported from outside this installation")
    assets = {}
    for name in ("index.html", "style.css", "app.js"):
        rel = "tendmemory/web/" + name
        path = Path(dist.locate_file(rel))
        require(rel in files and path.is_file() and path.resolve().is_relative_to(prefix),
                "missing wheel asset " + rel)
        assets[name] = path.read_text(encoding="utf-8")
        require(assets[name].strip(), "empty wheel asset " + rel)
    require(all("/" + name in assets["index.html"] for name in ("style.css", "app.js")),
            "the explorer page must reference its packaged CSS and JavaScript")


def environment(root: Path):
    # Never inherit a real store, session, transcript, Python checkout, hook
    # export target, Git redirect or user identity from the invoking shell.
    env = {k: v for k, v in os.environ.items() if k.upper() in
           {"PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT"}}
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMPDIR", "TEMP", "TMP"):
        env[key] = str(root)
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = "Tend installation check"
        env[f"GIT_{role}_EMAIL"] = "install@example.invalid"
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
               TENDMEM_REMOTE_OFFLINE="1", TENDMEM_KEYS="dir", TENDMEM_KEY_DIR=str(root / "keys"),
               CLAUDE_ENV_FILE=str(root / "hook.env"))
    return env


def exercise(command: list[str], version: str):
    with tempfile.TemporaryDirectory(prefix="tend-install-") as folder:
        root = Path(folder).resolve()
        env = environment(root)

        def run(*args, stdin=""):
            result = subprocess.run([*command, *args], cwd=root, env=env, input=stdin,
                                    capture_output=True, encoding="utf-8", timeout=120)
            require(result.returncode == 0, "tendmem %s failed (%d) %s" %
                    (" ".join(args), result.returncode, result.stderr.strip()[-1000:]))
            return result.stdout

        require(run("--version").strip() == "tendmem " + version, "CLI and package versions differ")
        help_text = run("--help")
        require(all(word in help_text for word in ("init", "recall", "ui", "adapter")),
                "expected commands missing from --help")
        require("--demo" in run("ui", "--help"), "missing ui --demo")
        require("source changed" in run("init", "demo", "--demo"), "demo missed the source change")
        store = ("--store", "demo/store")
        old = json.loads(run(*store, "recall", "Corvane", "--json"))["results"]
        require(any(r["id"] == "corvane-approval-pending" and r["read_state"] == "source changed" for r in old),
                "recall did not flag the stale approval")
        summary = json.loads(run(*store, "status", "--json"))
        queue = json.loads(run(*store, "review", "--queue", "--format", "json"))
        require(not queue["partial"] and summary["pending"]["reviews"] == queue["counts"]["open_flags"] == 1,
                "the demo changed a source but its review was missing or incomplete")

        pointer = ("--store", "demo/pointer-store", "recall", "Corvane", "--resolve", "--json")
        live = json.loads(run(*pointer))["results"]
        require(any(r["id"] == "corvane-approval-status-pointer" and r["resolved"]["status"] == "read"
                    and "Approved" in r["resolved"]["text"] for r in live),
                "the pointer did not resolve to the new approval")
        # Exercise the same installed command after the source disappears.
        # Never mistake the previous successful read for a current answer.
        register = root / "demo" / "src" / "ops" / "approvals.md"
        held = register.rename(register.with_suffix(".held"))
        try:
            missing = json.loads(run(*pointer))["results"]
            require(any(r["id"] == "corvane-approval-status-pointer"
                        and r["read_state"] == "unverifiable" and r["resolved"]["status"] == "unreadable"
                        and "Approved" not in json.dumps(r["resolved"]) for r in missing),
                    "an unavailable register must not produce a live approval")
        finally:
            held.rename(register)
        require("# tendmem hot set" in run(*store, "adapter", "session-start"), "session-start failed")
        hook = run(*store, "adapter", "claude-code-start", stdin='{"session_id":"install-check"}')
        # Hooks deliberately return zero even on failure. Check the result
        # and the session export without executing anything from that file.
        require("# tendmem hot set" in hook and "capture: on" in hook, "Claude Code hook failed")
        exports = (root / "hook.env").read_text(encoding="utf-8").splitlines()
        require("export TENDMEM_SESSION=install-check" in exports, "hook did not export its session")

        exercise_pilot(root, env, run)


def exercise_pilot(root, env, invoke):
    """Rehearse the pilot on a fictional schedule using the installed command."""
    def run(*args, store="Local memory", stdin=""):
        flags = ["--store", store] if store else []
        return invoke(*flags, *args, stdin=stdin)

    def read(*args, **kwargs):
        return json.loads(run(*args, "--json", **kwargs))

    def head(folder="Local memory"):
        return subprocess.check_output(["git", "-C", folder, "rev-parse", "HEAD"],
                                       cwd=root, env=env, timeout=10)

    project = root / "project"
    project.mkdir()
    source = project / "schedule.md"
    table = "| Service | Cadence |\n|---|---|\n| Reports | weekly |\n"
    source.write_text(table, encoding="utf-8")
    run("init", "Local memory", "--source-root", "../project", store=None)
    run("capture", "--id", "pilot-reports", "--subject", "releases/reports",
        "--claim", "Reports run weekly.", "--source", "schedule.md", "--select",
        '{"kind":"table_row","key_column":"Service","key":"Reports"}',
        "--invalidated-if", "source_changed:The reporting schedule changes.")
    require(read("recall", "reports")["results"][0]["read_state"] == "verified", "Initial check")
    source.write_text(table.replace("weekly", "daily"), encoding="utf-8")
    batch = read("recall", "--batch", "--match", "all", "--subject", "releases",
                 stdin=json.dumps(["reports weekly", "other", ""]))
    require([len(row["results"]) for row in batch] == [1, 0, 1], "Batch search")
    require(batch[0]["results"][0]["read_state"] == "source changed", "Changed evidence")
    run("curate", "rot")
    queue = json.loads(run("review", "--queue", "--format", "json"))
    require(queue["counts"]["open_flags"] == 1 and not queue["partial"], "Review queue")
    print("PASS  Source comparison, batch search and review queue")

    calls = [{"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18",
              "capabilities": {}, "clientInfo": {"name": "sample", "version": "1"}}},
             {"method": "notifications/initialized"},
             {"id": 2, "method": "tools/call", "params": {"name": "recall", "arguments":
              {"query": "Reports weekly", "match": "all", "subject": "releases"}}}]
    stdin = "".join(json.dumps({"jsonrpc": "2.0", **request}) + "\n" for request in calls)
    responses = [json.loads(line) for line in run("mcp", stdin=stdin).splitlines()]
    tool = responses[-1]["result"]["content"][0]["text"]
    require("source changed" in tool and "open flag" in tool, "MCP framing")
    print("PASS  MCP preserves both warnings")

    notes = project / "notes.md"
    notes.write_text("# Schedule\n- Build with make.\n- Release builds run on Friday.\n", encoding="utf-8")
    commit = head()
    preview = read("import", "notes.md")
    require(head() == commit and len(preview["items"]) == 2, "Import preview")
    run("import", "notes.md", "--stage", preview["sha256"], "--item", "2")
    require(len(read("inbox", "list")) == 1, "Selective staging")
    require(not read("recall", "Friday")["results"], "Draft visibility")
    require(read("status")["pending"]["drafts"] == 1, "Draft count")
    require(read("import", "notes.md")["items"][1]["state"] == "duplicate", "Repeat import")
    print("PASS  Import preview, selective staging, draft exclusion and duplicate recognition")

    run("export", "--out", "backup.json")
    run("init", "Empty store", "--source-root", "../project", store=None)
    initial = head("Empty store")
    plan = read("restore", "backup.json", "--preview", store="Empty store")
    require(plan["records"] == 1 and head("Empty store") == initial, "Restore preview")
    require(read("status", store="Empty store")["records"]["active"] == 0, "Empty destination")
    support = json.loads(run("doctor", "--support"))
    require(support["result"] == "basic_checks_passed" and "pilot-reports" not in json.dumps(support),
            "Support report")
    print("PASS  Export, non-writing restore preview and basic diagnostics")


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    try:
        require(sys.prefix != sys.base_prefix, "run inside a fresh virtual environment")
        dist = importlib.metadata.distribution("tendmemory")
        prefix = Path(sys.prefix).resolve()
        package_files(dist, prefix)
        cli = Path(sysconfig.get_path("scripts")) / ("tendmem.exe" if os.name == "nt" else "tendmem")
        require(cli.is_file() and cli.resolve().is_relative_to(prefix), "missing installed tendmem command")
        exercise([str(cli)], dist.version)
    except (SmokeError, importlib.metadata.PackageNotFoundError, OSError, subprocess.TimeoutExpired,
            IndexError, KeyError, TypeError, ValueError) as exc:
        print(f"Installation check failed: {exc}", file=sys.stderr)
        return 1
    print(f"tendmemory {dist.version} on Python {sys.version.split()[0]} passed CLI, demo, recall, UI assets and adapters")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
