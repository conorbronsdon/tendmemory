"""Check that the npm launcher pins the Python package's version.

The single source is `version` in pyproject.toml. This script checks that:

- `src/tendmemory/__init__.py` has the same `__version__`;
- `npm/package.json` pins it in `tendmemory.pythonVersion`, which is the
  version the launcher passes to uvx or pipx;
- `npm/package.json` `version` is the same release written as semver, since
  npm cannot hold a PEP 440 version such as `0.1.0.dev0`.

Exit 0 when everything matches, 1 otherwise. Needs Python 3.11 or later.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The subset of PEP 440 this project publishes: X.Y.Z, then at most one of
# aN, bN, rcN, then optionally .devN.
PEP440 = re.compile(
    r"^(?P<release>\d+\.\d+\.\d+)"
    r"(?:(?P<pre>a|b|rc)(?P<pre_n>\d+))?"
    r"(?:\.dev(?P<dev>\d+))?$"
)
PRE_NAMES = {"a": "alpha", "b": "beta", "rc": "rc"}


def to_semver(version: str) -> str:
    """Map a PEP 440 version to the semver string npm publishes.

    0.1.0 -> 0.1.0, 0.1.0rc2 -> 0.1.0-rc.2, 0.1.0.dev0 -> 0.1.0-dev.0,
    0.1.0b1.dev3 -> 0.1.0-beta.1.dev.3. Semver orders these the way PEP 440
    does except for X.Y.Z.devN against X.Y.ZaN, which this project does not
    publish side by side.
    """
    m = PEP440.match(version)
    if not m:
        raise ValueError(
            f"{version!r} is outside the supported PEP 440 subset "
            "(X.Y.Z, optional aN/bN/rcN, optional .devN)"
        )
    parts = []
    if m["pre"]:
        parts += [PRE_NAMES[m["pre"]], m["pre_n"]]
    if m["dev"] is not None:
        parts += ["dev", m["dev"]]
    return m["release"] + ("-" + ".".join(parts) if parts else "")


def read_versions(root: Path) -> dict[str, str]:
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    init = (root / "src" / "tendmemory" / "__init__.py").read_text(encoding="utf-8")
    m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', init, re.M)
    pkg = json.loads((root / "npm" / "package.json").read_text(encoding="utf-8"))
    return {
        "pyproject": pyproject["project"]["version"],
        "init": m[1] if m else "<missing>",
        "npm_pin": pkg.get("tendmemory", {}).get("pythonVersion", "<missing>"),
        "npm_version": pkg.get("version", "<missing>"),
    }


def check(root: Path) -> list[str]:
    v = read_versions(root)
    source = v["pyproject"]
    errors = []
    if v["init"] != source:
        errors.append(
            f"src/tendmemory/__init__.py __version__ is {v['init']!r}, "
            f"pyproject.toml has {source!r}"
        )
    if v["npm_pin"] != source:
        errors.append(
            f"npm/package.json tendmemory.pythonVersion is {v['npm_pin']!r}, "
            f"pyproject.toml has {source!r}"
        )
    try:
        expected = to_semver(source)
    except ValueError as exc:
        errors.append(f"pyproject.toml version: {exc}")
    else:
        if v["npm_version"] != expected:
            errors.append(
                f"npm/package.json version is {v['npm_version']!r}, "
                f"expected {expected!r} (semver form of {source!r})"
            )
    return errors


def main() -> int:
    errors = check(ROOT)
    if errors:
        for e in errors:
            print(f"version mismatch: {e}", file=sys.stderr)
        return 1
    v = read_versions(ROOT)
    print(f"ok: Python {v['pyproject']}, npm {v['npm_version']}, launcher pins {v['npm_pin']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
