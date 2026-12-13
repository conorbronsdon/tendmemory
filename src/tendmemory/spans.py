"""Span digests (docs/SPEC.md section 2, writer rule 2).

This is the only implementation of the span digest. The kernel uses it for
capture and lint, and conformance/check.py imports it from here. It uses the
standard library only and stays compatible with Python 3.9, the checker's
documented floor.
"""
from __future__ import annotations

import hashlib
import json
import re


def normalize_span(text: str) -> str:
    """Line endings to LF, trailing whitespace trimmed on each line."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines)


_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:[.][0-9]+)?(?:[eE][+-]?[0-9]+)?")


def _reserved(text: str) -> bool:
    """All spellings the JSON encoder can produce for a non-string."""
    return (text.startswith(("[", "{")) or text in ("true", "false", "null", "NaN", "Infinity", "-Infinity")
            or _NUMBER.fullmatch(text) is not None)


def span_digest(text: str, *, json_string: bool | None = None) -> str:
    """Hex SHA-256 per SPEC section 2. None means a plain text selector.

    JSON string and value tags can never be the start of a UTF-8 span.
    Preserve original digests outside the reserved set.
    """
    normalized = normalize_span(text)
    prefix = b""
    if json_string is False:
        prefix = b"\xfftend-json-1:v\x00"
    elif json_string is True and _reserved(normalized):
        prefix = b"\xfftend-json-1:s\x00"
    return hashlib.sha256(prefix + normalized.encode("utf-8")).hexdigest()


def quote_matches(source: dict) -> bool:
    """Can the quote in a bundle or witness account for its digest?

    This checks internal consistency only. Verification must select the
    actual value and check its type against the stored digest.
    """
    quote, sha = source.get("quote"), source.get("sha256")
    if not isinstance(quote, str) or not isinstance(sha, str):
        return False
    selector = source.get("select")
    if isinstance(selector, dict) and selector.get("kind") == "json_path":
        if sha == span_digest(quote, json_string=True):
            return True
        # A tagged value must round-trip in the selector's canonical
        # spelling. The reserved set is broader than valid JSON.
        if not _reserved(quote) or sha != span_digest(quote, json_string=False):
            return False
        try:
            value = json.loads(quote)
            return (not isinstance(value, str)
                    and json.dumps(value, sort_keys=True, separators=(",", ":")) == quote)
        except (ValueError, RecursionError, OverflowError):
            return False
    return sha == span_digest(quote)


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
