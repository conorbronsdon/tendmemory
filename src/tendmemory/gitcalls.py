"""How the kernel calls git on a store: the environment and the pinned
arguments. It imports only the standard library, so receipt_log can start a
call before the rest of the package loads."""
from __future__ import annotations

import os
from pathlib import Path


class StoreError(Exception):
    """An operation was refused. The message says why."""


# Variables that make git act on a repository, index or object store other
# than the one named by -C, or inject configuration for one invocation.
_GIT_REDIRECT_VARS = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_PREFIX",
    "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM", "GIT_SHALLOW_FILE",
    "GIT_GRAFT_FILE", "GIT_REPLACE_REF_BASE", "GIT_NO_REPLACE_OBJECTS", "GIT_QUARANTINE_PATH",
)


def _without_redirects() -> dict:
    return {k: v for k, v in os.environ.items()
            if k not in _GIT_REDIRECT_VARS and k != "GIT_CONFIG_PARAMETERS"
            and k != "GIT_CONFIG" and not k.startswith("GIT_CONFIG_")}


def git_env() -> dict:
    """The environment every kernel git call runs in.

    No redirection variables, no configuration injected through the
    environment, and no system or global configuration file: settings there
    (hooks, a moved work tree, filters, fsmonitor) could change what a store
    commit does. Only the store's own .git/config is read, and the commands
    pin the git dir, the work tree and the hooks path on top of it.
    """
    env = _without_redirects()
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    # A missing object in a partial clone is an unavailable local read.
    # Do not let Git silently reach a remote during a local-only operation.
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["GIT_ALLOW_PROTOCOL"] = ""
    # Paths handed to git are names, never patterns: `inbox/new[1].json`
    # cannot match `inbox/new1.json` in any kernel git call.
    for k in ("GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"):
        env.pop(k, None)
    env["GIT_LITERAL_PATHSPECS"] = "1"
    return env


def _store_git_args(root) -> list:
    dot_git = Path(root) / ".git"
    if not dot_git.exists() and not dot_git.is_symlink():
        return []
    if dot_git.is_symlink() or not dot_git.is_dir():
        raise StoreError("the store's .git is not a directory; refusing to follow it")
    return ["--git-dir", str(dot_git), "--work-tree", str(root),
            # HEAD is always a regular file in a git dir, so nothing can exist
            # under this absolute path on any OS: no hook can be found there.
            "-c", "core.hooksPath=" + str(dot_git / "HEAD" / "no-hooks"),
            "-c", "core.fsmonitor=false",
            # Keep any automatic Git maintenance inside the writer's
            # lifetime. Detached jobs outlive the lock and accumulate in
            # containers whose PID 1 does not collect exited children.
            "-c", "maintenance.autoDetach=false", "-c", "gc.autoDetach=false"]
