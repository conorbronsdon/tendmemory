"""Scope the existing claim hints to one explicitly named local subproject."""
from __future__ import annotations

import re

from . import reader, suggest


# Only a simple, immediate directory argument. Never interpret a shell line.
_COMMAND = re.compile(
    r"\b(?P<tool>g?make|npm|pnpm|yarn|bun)[ \t]+"
    r"(?P<option>-C|--directory|--prefix|--cwd)(?:[ \t]+|=)"
    r"(?P<path>[^ \t\r\n]+)(?=[ \t])"
)
_OPTIONS = {
    "make": ("-C", "--directory"), "gmake": ("-C", "--directory"),
    "npm": ("--prefix",), "pnpm": ("-C",), "yarn": ("--cwd",), "bun": ("--cwd",),
}


def project_hints(claim: str, directory: str):
    """Return a normalized claim, its names and source-root-relative candidate paths.

    The caller applies the ordinary file and selector limits, link checks,
    privacy checks and validation to these candidates before showing any.
    """
    if (not reader.is_local_ref(directory) or not re.fullmatch(r"[\w@./-]+", directory)
            or directory.startswith("-") or any(part.endswith(".") or part.casefold() in reader.EXCLUDED_DIRS
                                                for part in directory.split("/"))):
        raise ValueError("Use a relative project directory under source_root, such as apps/web.")

    def normalize(match):
        tool, option, path = match.group("tool", "option", "path")
        if option not in _OPTIONS[tool] or path != directory:
            raise ValueError("Check the command's directory option and use the same path as --directory.")
        return tool

    claim = _COMMAND.sub(normalize, claim)
    make, scripts, env = (suggest._names(pattern, claim)
                          for pattern in (suggest._MAKE, suggest._SCRIPT, suggest._ENV))
    paths = suggest._files(claim, make, scripts, env)
    refs = [directory + "/" + path for path in paths if reader.is_local_ref(path)]
    return claim, make, scripts, env, refs
