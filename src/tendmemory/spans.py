"""Span digests (docs/SPEC.md section 2, writer rule 2).

This is the only implementation of the span digest. The kernel uses it for
capture and lint, and conformance/check.py imports it from here. It uses the
standard library only and stays compatible with Python 3.9, the checker's
documented floor.
"""
from __future__ import annotations

import hashlib


def normalize_span(text: str) -> str:
    """Line endings to LF, trailing whitespace trimmed on each line."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines)


def span_digest(text: str) -> str:
    """Hex SHA-256 of the normalized span."""
    return hashlib.sha256(normalize_span(text).encode("utf-8")).hexdigest()


def lf_bytes(data: bytes) -> bytes:
    """A store file's bytes with CRLF line endings read back as LF. A clone
    with core.autocrlf, of a store made before it had .gitattributes, checks
    files out as CRLF; every digest a receipt binds is taken over these bytes
    so such a checkout still matches (choice 70). Only CRLF pairs change: a
    lone CR is content."""
    return data.replace(b"\r\n", b"\n")


def file_digest(data: bytes) -> str:
    """The digest of a store file a receipt binds (config.yaml, sources.yaml,
    renewed and attested files): sha256 of `lf_bytes`."""
    return hashlib.sha256(lf_bytes(data)).hexdigest()
