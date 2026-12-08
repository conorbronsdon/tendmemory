"""The held-out guard (EVAL.md, "Rules committed first"; RULES.md section 1).

A held-out run is refused unless every slot RULES.md section 1 says to pin
before the first held-out run is filled, and the seed file's digest, as
eval/tools/seed_digest.py computes it, equals the pinned `seed-digest`. Held-out
seeds are never committed; the seed file is passed in by path.
"""
from __future__ import annotations

import re

from harness.common import RULES_MD, file_digest, read_text

# The slots RULES.md section 1 marks "To pin before the first held-out run".
# Matched on the slot cell's text with backticks removed.
REQUIRED_SLOTS = (
    "Fixture generator revision",
    "seed-digest",
    "Model grader: model and version",
    "Model under test: sampling",
)
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


class HeldOutRefused(Exception):
    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("held-out run refused: " + "; ".join(self.problems))


def pinned_slots(rules_text: str) -> dict:
    """Slot name to value, from the table under '## 1. Pinned slots'."""
    m = re.search(r"^## 1\. Pinned slots\s*$(.*?)^## ", rules_text, re.MULTILINE | re.DOTALL)
    section = m.group(1) if m else ""
    slots = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 2 or not line.strip().startswith("|"):
            continue
        name, value = cells[0].replace("`", ""), cells[1]
        if name in ("Slot", "File") or set(name) <= set("-: "):
            continue
        slots[name] = value
    return slots


def unfilled(value) -> bool:
    if value is None:
        return True
    v = value.strip()
    return not v or v.lower().startswith("to pin")


def slot_problems(rules_path=RULES_MD) -> list:
    """Why the pinned slots do not allow a held-out run. Empty when they do."""
    slots = pinned_slots(read_text(rules_path))
    problems = []
    for name in REQUIRED_SLOTS:
        value = slots.get(name)
        if name not in slots:
            problems.append("slot %r is not in RULES.md section 1" % name)
        elif unfilled(value):
            problems.append("slot %r is not filled" % name)
    digest = slots.get("seed-digest")
    if digest is not None and not unfilled(digest) and len(DIGEST.findall(digest)) != 1:
        problems.append("slot 'seed-digest' does not hold exactly one sha256:<64 hex> digest")
    return problems


def require_held_out(seed_file, rules_path=RULES_MD) -> str:
    """Raise HeldOutRefused unless a held-out run may start. Returns the digest."""
    problems = slot_problems(rules_path)
    if seed_file is None:
        problems.append("no seed file was given")
        raise HeldOutRefused(problems)
    try:
        got = file_digest(seed_file)
    except OSError as exc:
        problems.append("cannot read the seed file: %s" % (exc.strerror or exc))
        raise HeldOutRefused(problems)
    pinned = DIGEST.findall(pinned_slots(read_text(rules_path)).get("seed-digest") or "")
    if len(pinned) == 1 and pinned[0] != got:
        problems.append("the seed file's digest %s does not match the pinned seed-digest %s" % (got, pinned[0]))
    if problems:
        raise HeldOutRefused(problems)
    return got
