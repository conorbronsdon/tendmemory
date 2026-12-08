#!/usr/bin/env python3
"""Digest a held-out seed file, or any eval file whose digest RULES.md pins.

    python eval/tools/seed_digest.py <file> [<file> ...]

Prints one line per file: sha256:<hex>, two spaces, the path as given.

The digest is SHA-256 over the file's bytes after one normalization: every
CRLF becomes LF. Nothing else changes. This keeps the digest the same on a
Windows checkout with autocrlf and on a Unix one, which matters because a seed
file is revealed after a held-out run and anyone may check it on either.
Normalizing nothing else means a seed file that differs by one space has a
different digest.

Standard library only. Exit status 0 when every file was read, 2 otherwise.
"""
import hashlib
import sys


def file_digest(path):
    """sha256:<hex> of the file's bytes with CRLF normalized to LF."""
    with open(path, "rb") as fh:
        data = fh.read()
    return "sha256:" + hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def main(argv):
    if not argv:
        print("usage: python eval/tools/seed_digest.py <file> [<file> ...]", file=sys.stderr)
        return 2
    status = 0
    for path in argv:
        try:
            print("%s  %s" % (file_digest(path), path))
        except OSError as exc:
            print("cannot read %s: %s" % (path, exc.strerror), file=sys.stderr)
            status = 2
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
