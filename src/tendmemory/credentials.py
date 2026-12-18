"""Credential shapes, rejected at capture in every scope (DESIGN section 8, rule 6).

This is a tripwire for common shapes, not a secret scanner. It deliberately
has no generic high-entropy rule, because records legitimately carry 64-hex
span digests. Messages name the kind of shape and where it was found, never
the matched text.
"""
from __future__ import annotations

import re

from .schema import key_label

SHAPES = (
    ("private key block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("cloud access key id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("code host token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("code host fine-grained token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("code host access token", re.compile(
        r"\bgl(?:pat|oas|dt|rtr|rt|cbt|jsrt|ptt|ft|imt|agent|wt|soat|ffct)-[A-Za-z0-9_.-]{20,}")),
    ("code host runner registration token", re.compile(r"\bGR1348941[A-Za-z0-9_-]{20,}")),
    ("code host session cookie", re.compile(r"\b_gitlab_session=[0-9a-f]{32}")),
    ("chat workspace token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("secret API key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("browser API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("signed web token", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("password in a URL", re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@")),
    ("bearer token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}=*")),
    (
        "secret assignment",
        re.compile(
            r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?key|auth[_-]?token|"
            r"client[_-]?secret|private[_-]?key)\s*[:=]\s*[\"']?[^\s\"']{8,}"
        ),
    ),
)


def find_credentials(text: str) -> list:
    """Names of the credential shapes found in text."""
    return [name for name, pattern in SHAPES if pattern.search(text or "")]


def _leaves(value, path):
    if isinstance(value, dict):
        for k, v in value.items():
            # A key is data: printed by its label, never as its text.
            yield from _leaves(v, path + (key_label(k),))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _leaves(v, path + (str(i),))
    elif isinstance(value, str):
        yield "/".join(path), value


def credential_findings(record: dict, body: str = "") -> list:
    """(field path, shape name) for every string leaf and the body."""
    found = []
    for where, text in _leaves(record, ()):
        for name in find_credentials(text):
            found.append((where, name))
    for name in find_credentials(body):
        found.append(("body", name))
    return found
