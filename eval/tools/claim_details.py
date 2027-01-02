"""How often capture's note on missing details fires on the made-up records here.

Prints each record the note names, for a person to judge: some are planted
wrong claims, the rest say something true that the quote leaves out.

    python eval/tools/claim_details.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from tendmemory.claim_details import note  # noqa: E402
from tendmemory.recordfile import RecordFileError, split_record_file  # noqa: E402
from tendmemory.textsafe import line  # noqa: E402


def measure():
    """([(path, claim, note)], records compared)"""
    compared, named = 0, []
    for path in sorted(p for d in ("examples", "eval") for p in (ROOT / d).rglob("*.md")):
        try:
            record, _ = split_record_file(path.read_text(encoding="utf-8"))
        except (RecordFileError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("mode") != "value" or not isinstance(record.get("claim"), str):
            continue
        cited = [(s.get("quote"), s["ref"], s.get("select")) for s in record.get("sources") or []]
        if not cited or any(text is None for text, _, _ in cited):
            continue
        compared += 1
        found = note(record["claim"], cited, record.get("valid_from"))
        if found:
            named.append((path.relative_to(ROOT).as_posix(), " ".join(record["claim"].split()), found))
    return named, compared


def main() -> int:
    named, compared = measure()
    for row in named:
        print("%s\n  claim: %s\n  %s" % tuple(line(text) for text in row))
    print("%d of %d records with quoted sources get a note" % (len(named), compared))
    return 0


if __name__ == "__main__":
    sys.exit(main())
