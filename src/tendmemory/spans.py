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
