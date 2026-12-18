"""Install portable tendmem skills into one existing project's runtime directory."""
from __future__ import annotations

import argparse
from importlib.resources import files
from pathlib import Path

from .store import _is_junction
from .textsafe import line

RUNTIMES = {"cursor": ".cursor", "copilot-cli": ".github", "opencode": ".opencode"}
SKILLS = ("start", "close", "off", "curate", "review")


def _exists(path: Path, *, directory: bool) -> bool:
    """Do not redirect an install through a linked skill or configuration folder."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    if path.is_symlink() or _is_junction(path):
        raise ValueError(f"linked path at {path}")
    if not (path.is_dir() if directory else path.is_file()):
        raise ValueError(f"unexpected file type at {path}")
    return True


def install(runtime: str, project: Path, *, check: bool = False) -> list[Path]:
    """Preflight all destinations, then create only missing files."""
    project = project.expanduser().resolve(strict=True)
    if not project.is_dir():
        raise ValueError(f"expected a project directory at {project}")
    root = project / RUNTIMES[runtime]
    skills = root / "skills"
    _exists(root, directory=True)
    _exists(skills, directory=True)
    missing = {}
    for name in SKILLS:
        folder = skills / ("tendmem-" + name)
        _exists(folder, directory=True)
        path = folder / "SKILL.md"
        template = files("tendmemory").joinpath("skills", name + ".md").read_text(encoding="utf-8")
        content = template.replace("RUNTIME_NAME", runtime)
        if _exists(path, directory=False):
            if path.read_text(encoding="utf-8") != content:
                raise ValueError(f"{path} differs from the packaged skill. Back it up and move it first.")
        else:
            missing[path] = content
    if check:
        if missing:
            raise ValueError("missing skills: " + ", ".join(p.parent.name for p in missing))
        return []
    for path, content in missing.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8", newline="\n") as f:
            f.write(content)
    return list(missing)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", choices=RUNTIMES)
    parser.add_argument("project", type=Path, help="project root, e.g. .")
    parser.add_argument("--check", action="store_true", help="verify installed files without writing")
    args = parser.parse_args(argv)
    try:
        created = install(args.runtime, args.project, check=args.check)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"refused: {line(exc)}\n")
    for path in created:
        print(f"Created {line(path)}")
    print(f"{args.runtime}: {len(SKILLS)} skills ready. Set TENDMEM_STORE for the agent's shell.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
