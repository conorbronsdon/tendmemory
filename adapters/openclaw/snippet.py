"""Emit a read-only OpenClaw MCP entry without opening any paths."""
import argparse
import json
from pathlib import PurePosixPath, PureWindowsPath


def path_style(value):
    """Validate pasted local paths for the Gateway host, including WSL."""
    if (not value or value.strip() != value or not value.isprintable()
            or value[:2].replace("\\", "/") == "//" or "${" in value):
        raise ValueError("use literal local paths without control characters or substitutions")
    path = PurePosixPath(value) if value.startswith("/") else PureWindowsPath(value)
    if isinstance(path, PureWindowsPath) and not (
            len(path.drive) == 2 and path.drive[0].isascii() and path.drive[0].isalpha()):
        raise ValueError("use a local drive path on Windows")
    if not path.is_absolute() or ".." in path.parts or not path.name:
        raise ValueError("use absolute paths without parent segments")
    return type(path)


def snippet(executable, store):
    if path_style(executable) is not path_style(store):
        raise ValueError("both paths must use the Gateway host's path style")
    leaf = executable.replace("\\", "/").rsplit("/", 1)[-1]
    if not leaf.rstrip(". ") or leaf.rstrip(". ").lower().endswith((".bat", ".cmd")):
        raise ValueError("use the tendmem executable directly")
    return {"mcp": {"servers": {"tendmemory": {
        "command": executable,
        "args": ["--store", store, "mcp"],
        "env": {"TENDMEM_REMOTE_OFFLINE": "1"},
        "toolFilter": {"include": ["recall", "get", "why", "history"]},
    }}}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True)
    parser.add_argument("--store", required=True)
    args = parser.parse_args()
    try:
        config = snippet(args.executable, args.store)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(config, indent=2))


if __name__ == "__main__":
    main()
