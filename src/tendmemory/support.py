"""Opt-in support summary. Build from fixed checks, never redact doctor text."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import stat
import sys
import warnings

import yaml

from . import __version__, config
from .store import GITIGNORE_ENTRIES, LAYOUT, _crosses_a_link, _is_junction, plain_file_under

_LIMIT = 128 * 1024
_VERSION = re.compile(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:(?:a|b|rc|\.dev|\.post)[0-9]{1,3})?")
_ASSETS = ("index.html", "app.js", "style.css")


def _installation():
    env = {
        "os": {"linux": "linux", "win32": "windows", "darwin": "macos"}.get(sys.platform, "other"),
        "python": ".".join(map(str, sys.version_info[:3])),
        "tendmemory": __version__ if _VERSION.fullmatch(__version__) else "unknown",
        "git_on_path": None,
        "explorer_assets_present": None,
    }
    try:
        env["git_on_path"] = shutil.which("git") is not None
        web = Path(__file__).parent / "web"
        env["explorer_assets_present"] = sum((web / name).is_file() for name in _ASSETS)
    except (OSError, ValueError):
        pass
    return env


def _directory(root, name):
    path = root / name
    try:
        return (not _crosses_a_link(root, path) and stat.S_ISDIR(path.lstat().st_mode)
                and not _is_junction(path))
    except OSError:
        return False


def _read(root, name):
    path = root / name
    if not plain_file_under(root, path) or path.stat().st_nlink != 1:
        return None
    with path.open("rb") as stream:
        data = stream.read(_LIMIT + 1)
    return data.decode("utf-8") if len(data) <= _LIMIT else None


def _checks(selected):
    # Store.doctor may update the remote ledger and consult a keyring.
    # Check only fixed layout and configuration rules, without opening a
    # Store, running Git, walking records or resolving any configured path.
    checks = {"configuration": "unavailable", "missing_directories": None,
              "git_directory": None, "missing_ignore_entries": None, "module_dependency_errors": None}
    try:
        root = Path(selected or os.environ.get("TENDMEM_STORE") or ".")
        if not stat.S_ISDIR(root.lstat().st_mode) or _is_junction(root):
            return checks
        (root / "config.yaml").lstat()
    except FileNotFoundError:
        checks["configuration"] = "not_found"
        return checks
    except (OSError, ValueError):
        return checks
    try:
        checks["missing_directories"] = sum(not _directory(root, name) for name in LAYOUT)
        checks["git_directory"] = _directory(root, ".git")
        ignore = _read(root, ".gitignore")
        if ignore is not None:
            rules = set(ignore.splitlines())
            checks["missing_ignore_entries"] = sum(entry not in rules for entry in GITIGNORE_ENTRIES)
        raw = _read(root, "config.yaml")
        if raw is not None:
            checks["configuration"] = "invalid"
            data = config.without_retired(yaml.safe_load(raw))
            if not config.shape_problems(data):
                checks["module_dependency_errors"] = len(config.check_dependencies(data["modules"]))
                checks["configuration"] = "valid_shape"
    except Exception:
        # A parser or filesystem failure may quote any part of a private
        # document or path. Return only the checks that completed.
        pass
    return checks


def report(selected=None):
    """A closed JSON shape. All guidance is fixed and no raw errors escape."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        install = _installation()
        checks = _checks(selected)
    steps = []
    if not install["git_on_path"]:
        steps.append("Check that Git is installed and available on PATH.")
    if install["explorer_assets_present"] != len(_ASSETS):
        steps.append("Check the Tend installation in a fresh environment.")
    if checks["configuration"] == "not_found":
        steps.append("Select an existing store with --store before doctor.")
    elif (checks["configuration"] != "valid_shape" or checks["missing_directories"] != 0
          or not checks["git_directory"] or checks["missing_ignore_entries"] != 0
          or checks["module_dependency_errors"] != 0):
        steps.append("Inspect the store privately with tendmem doctor before making changes.")
    return {
        "schema_version": 1,
        "installation": install,
        "checks": checks,
        "result": "attention" if steps else "basic_checks_passed",
        "next_steps": steps or ["Review tendmem status privately."],
    }
