"""The tendmem command, and python -m tendmemory.

A recall spends most of its start loading the package and waiting for one git
log. This starts the log first, so the two overlap. Only a well-formed recall
does: it always opens its store.
"""
from __future__ import annotations

import os
import sys

from . import recall_args, receipt_log


def main(argv=None) -> int:
    try:
        try:
            args = recall_args.parse(argv)
            receipt_log.start(args.store or os.environ.get("TENDMEM_STORE") or os.getcwd())
        except (recall_args.NotRecall, OSError):
            pass
        from .cli import main as run

        return run(argv)
    finally:
        receipt_log.discard()


if __name__ == "__main__":
    sys.exit(main())
