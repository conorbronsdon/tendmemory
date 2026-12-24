"""Fresh staging files and directories, for writes that are renamed into place.

tempfile.mkstemp and mkdtemp are not used for this. On Windows they read
"access is denied" in an existing directory as a name that is already taken,
and try another name up to TMP_MAX times, about two billion. In a store that
can be read but not written, such as under a read-only sandbox, that never
returns. Here only a name that exists is tried again, and any other failure
is raised at once.

As with tempfile, the modes below keep other users out on POSIX. On Windows
a new file takes the access rules of its directory.
"""
from __future__ import annotations

import os
import secrets

ATTEMPTS = 16


def _fresh(directory, prefix, suffix, create):
    for left in reversed(range(ATTEMPTS)):
        path = os.path.join(os.path.abspath(directory), prefix + secrets.token_hex(4) + suffix)
        try:
            return create(path), path
        except FileExistsError:
            if not left:
                raise
        except PermissionError:
            # Windows also says "access is denied" when a directory has the name.
            if not left or not os.path.lexists(path):
                raise


def make_file(directory, prefix: str, suffix: str = "") -> tuple[int, str]:
    """(open descriptor, path) for a new file, mode 0600."""
    flags = (os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_BINARY", 0))
    return _fresh(directory, prefix, suffix, lambda path: os.open(path, flags, 0o600))


def make_dir(directory, prefix: str) -> str:
    """The path of a new directory, mode 0700."""
    return _fresh(directory, prefix, "", lambda path: os.mkdir(path, 0o700))[1]
