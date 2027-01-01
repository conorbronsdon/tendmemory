"""Decide whether a commit on main is a release, and print its release notes.

A release is a version in pyproject.toml that is not a .dev version and has a
dated heading in CHANGELOG.md. The release workflow also checks that it has no
tag yet. See docs/RELEASE.md.

    python ci/release_plan.py version   prints the version, or nothing
    python ci/release_plan.py notes     prints that version's release notes

Needs Python 3.11 or later.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/conorbronsdon/tendmemory"
VERSION = re.compile(r"\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?")
HEADING = re.compile(r"^## (\S+)(?: \((\d{4}-\d{2}-\d{2})\))?\s*$", re.M)


def plan(root: Path) -> tuple[str, str]:
    """Return the version to release and its notes, or the reason there is none."""
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    version = pyproject["project"]["version"]
    if not VERSION.fullmatch(version):
        return "", f"{version} is not a release version"
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    headings = list(HEADING.finditer(text))
    for i, heading in enumerate(headings):
        if heading[1] != version:
            continue
        if not heading[2]:
            return "", f"CHANGELOG.md has no date for {version}"
        later = headings[i + 1] if i + 1 < len(headings) else None
        notes = text[heading.end():later.start() if later else len(text)].strip()
        if not notes:
            return "", f"CHANGELOG.md says nothing about {version}"
        # An entry without a date was never released, so it has no tag.
        previous = next((h[1] for h in headings[i + 1:] if h[2]), None)
        if previous:
            notes += (f"\n\n[All changes since {previous}]"
                      f"({REPO}/compare/v{previous}...v{version})")
        return version, notes
    return "", f"CHANGELOG.md has no entry for {version}"


def main(argv: list[str]) -> int:
    if argv not in (["version"], ["notes"]):
        print(__doc__, file=sys.stderr)
        return 2
    version, detail = plan(ROOT)
    if not version:
        print(f"no release: {detail}", file=sys.stderr)
        return 1 if argv == ["notes"] else 0
    sys.stdout.buffer.write(((version if argv == ["version"] else detail) + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
