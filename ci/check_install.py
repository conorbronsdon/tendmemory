"""Check pipx and uvx against one local wheelhouse. See docs/INSTALL.md."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import installed  # noqa: E402


def tools_env(root: Path, wheels: Path):
    env = installed.environment(root)
    env.update(PIPX_HOME=str(root / "pipx"), PIPX_BIN_DIR=str(root / "bin"),
               PIPX_MAN_DIR=str(root / "man"), PIP_CONFIG_FILE=os.devnull, PIP_NO_INDEX="1",
               PIP_NO_CACHE_DIR="1", PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_ONLY_BINARY=":all:",
               PIP_FIND_LINKS=wheels.as_uri(), UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never")
    return env


def check(tool: str, wheel: Path, version: str):
    path = shutil.which(tool)
    installed.require(path, f"{tool} must be on PATH")
    executable = str(Path(path).absolute())
    with tempfile.TemporaryDirectory(prefix=f"tend-{tool}-") as folder:
        root = Path(folder).resolve()
        env = tools_env(root, wheel.parent)

        def run(*args):
            result = subprocess.run([executable, *args], cwd=root, env=env, input="", capture_output=True,
                                    encoding="utf-8", timeout=180)
            installed.require(result.returncode == 0, f"{tool} failed: {result.stderr.strip()[-1200:]}")
            return result.stdout.strip()

        tool_version = run("--version")
        if tool == "pipx":
            run("install", "--backend", "pip", "--fetch-python", "never", "--python", sys.executable, str(wheel))
            cli = root / "bin" / ("tendmem.exe" if os.name == "nt" else "tendmem")
            installed.require(cli.is_file() and cli.resolve().is_relative_to(root), "missing isolated pipx command")
            run("runpip", "tendmemory", "check")
            command = [str(cli)]
        else:
            # exercise() creates another empty home. Pin the cache and all
            # resolver inputs on the command line for every invocation.
            command = [executable, "--offline", "--no-config", "--no-index", "--no-build",
                       "--no-python-downloads", "--python", sys.executable,
                       "--cache-dir", str(root / "uv-cache"), "--find-links", str(wheel.parent),
                       "--from", str(wheel), "tendmem"]
        installed.exercise(command, version)
        return {"version": tool_version, "status": "passed"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheelhouse", type=Path, help="local Tend wheel, dependency wheels and pip wheel")
    args = parser.parse_args(argv)
    try:
        folder = args.wheelhouse.resolve()
        matches = list(folder.glob("tendmemory-*.whl"))
        installed.require(len(matches) == 1 and matches[0].is_file(), "expected one tendmemory wheel")
        installed.require(any(folder.glob("pip-*.whl")), "add a pip wheel for pipx's shared environment")
        wheel = matches[0]
        version = wheel.name.split("-")[1]
        report = {"wheel": wheel.name, "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
                  "python": sys.version.split()[0], "platform": sys.platform}
        for tool in ("pipx", "uvx"):
            report[tool] = check(tool, wheel, version)
        print(json.dumps(report, indent=2))
    except (installed.SmokeError, OSError, subprocess.TimeoutExpired, KeyError, TypeError, ValueError) as exc:
        print(f"Installation check failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
