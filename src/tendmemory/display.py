"""Text shown to a person at a terminal.

Bundle and record text is data. Shown raw, a control sequence in it could
clear the screen, rewrite a line, or reorder what the person reads before
they type a confirmation. ``escape`` makes every such character visible as
an escape instead.

TODO: switch to tendmemory/textsafe.py once slice B (PR #10) merges.
"""
from __future__ import annotations

# Zero-width and bidirectional formatting characters, and the Unicode line
# and paragraph separators.
_INVISIBLE = {0x00AD, 0x061C, 0x180E, 0x2028, 0x2029, 0xFEFF}
_INVISIBLE |= set(range(0x200B, 0x2010))   # zero-width space .. right-to-left mark
_INVISIBLE |= set(range(0x202A, 0x202F))   # bidi embeddings and overrides
_INVISIBLE |= set(range(0x2060, 0x2070))   # word joiner .. bidi isolates and deprecated formats


def _unsafe(cp: int) -> bool:
    return cp < 0x20 or 0x7F <= cp <= 0x9F or cp in _INVISIBLE


def escape(text, keep_newlines: bool = False) -> str:
    """``text`` with C0 and C1 controls (ESC, NEL among them), DEL, zero-width,
    bidi and line-separator characters written as ``\\xNN`` or ``\\uNNNN``.
    With ``keep_newlines``, LF is kept as a line break."""
    if not isinstance(text, str):
        text = str(text)
    out = []
    for ch in text:
        cp = ord(ch)
        if keep_newlines and ch == "\n":
            out.append(ch)
        elif _unsafe(cp):
            out.append("\\x%02x" % cp if cp < 0x100 else "\\u%04x" % cp)
        else:
            out.append(ch)
    return "".join(out)
