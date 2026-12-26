"""recall's command line, on its own so that it can be read before the rest
of the package loads."""
from __future__ import annotations

import argparse


def add_globals(p) -> None:
    p.add_argument("--store", help="store directory (default: $TENDMEM_STORE or the current directory)")
    p.add_argument("--runtime", help="runtime name for created_by and receipts (default: $TENDMEM_RUNTIME or cli)")


def add_recall(sub, func=None) -> None:
    s = sub.add_parser("recall", help="look up eligible records, with read states")
    s.add_argument("query", nargs="*",
                   help="words to find: the question plus other likely words for the same thing")
    s.add_argument("--batch", action="store_true",
                   help="with --json, read 1 to 32 queries as a JSON array on stdin. Budgets cover the whole batch")
    s.add_argument("--subject", metavar="PREFIX", help="search within one subject subtree")
    s.add_argument("--match", choices=("any", "all"), default="any", help="match any or all query words")
    s.add_argument("--hot", action="store_true",
                   help="load the hot set through the kernel (session start); takes no query")
    s.add_argument("--resolve", action="store_true", help="read pointer targets now")
    s.add_argument("--fresh", action="store_true", help="withhold unverified matches and read pointer targets now")
    s.add_argument("--budget", type=int, default=2000, metavar="TOKENS")
    s.add_argument("--read-budget", type=int, default=10, metavar="READS",
                   help="source reads for read-time checks (default 10)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=func)


class NotRecall(Exception):
    """The full parser has to read this command line."""


class RecallParser(argparse.ArgumentParser):
    """No help and no shortened options, so what this accepts, cli.build_parser()
    reads the same way. It exits and prints nothing."""

    def __init__(self, **kwargs):
        super().__init__(**dict(kwargs, add_help=False, allow_abbrev=False))

    def error(self, message):
        raise NotRecall


def parse(argv, func=None):
    """The parsed command line, or NotRecall for anything but a well-formed
    recall."""
    quick = RecallParser()
    add_globals(quick)
    add_recall(quick.add_subparsers(dest="cmd", required=True), func)
    return quick.parse_args(argv)
