"""Interactive, local-source capture from a suggestion. No new write path."""
from __future__ import annotations

import json
import re

from . import person, selectors, session, suggest
from .schema import RECORD_SCHEMA
from .similar import similar
from .store import CaptureInput, SourceInput


def _ask(prompt, default=None):
    answer = person.ask(prompt).strip()
    if not answer:
        if default is not None:
            return default
        raise EOFError
    if not answer.isprintable() or suggest._private(answer):
        raise ValueError("use ordinary, non-sensitive text for guided capture")
    return answer


def _manual(ref):
    """Let the user name evidence without listing potentially private fields."""
    name = ref.lower()
    if name.endswith((".json", ".yaml", ".yml")):
        return {"kind": "json_path", "path": _ask("Which field? Use a path such as $.scripts.test: ")}
    if name.endswith((".md", ".markdown")):
        kind = _ask("Choose a Markdown heading (1), first-column row key (2) or line range (3): ")
        if kind == "1":
            return {"kind": "heading", "heading": _ask("Exact heading such as Build: ")}
        if kind == "2":
            return {"kind": "table_row", "key": _ask("Exact row key: ")}
        if kind != "3":
            raise ValueError("choose 1, 2 or 3. Nothing was saved")
    answer = _ask("Which lines? Enter a line number or an inclusive range such as 4-7: ")
    match = re.fullmatch(r"([0-9]{1,9})(?: *- *([0-9]{1,9}))?", answer)
    if not match:
        raise ValueError("use a line number or a range such as 4-7. Nothing was saved")
    return {"kind": "lines", "from": int(match[1]), "to": int(match[2] or match[1])}


def _subject():
    rule = RECORD_SCHEMA["properties"]["subject"]
    while True:
        answer = _ask("Choose a subject such as project/tests/quick, or Enter to cancel: ")
        if len(answer) <= rule["maxLength"] and re.fullmatch(rule["pattern"], answer):
            return answer
        print("Use lowercase letters or digits to start each part. Separate parts with /.")
        print("Within a part you can also use . _ or -. Maximum %s characters." % rule["maxLength"])


def _choose(store, claim, source, selector):
    result = suggest.suggest(store, claim, source, selector, when_unmatched=_manual)
    for note in result["notes"]:
        print(note)
    if not result["suggestions"] and not source and not selector:
        source = _ask("Which file supports the claim? Enter a path relative to source_root: ")
        result = suggest.suggest(store, claim, source, when_unmatched=_manual)
        for note in result["notes"]:
            print(note)
    choices = result["suggestions"]
    if not choices:
        raise ValueError("no usable selection. Try tendmem suggest --source PATH --select JSON")
    for n, choice in enumerate(choices, 1):
        print("%d. %s · %s" % (n, choice["ref"], choice["reason"]))
        print("   " + json.dumps(choice["select"], ensure_ascii=False))
    answer = _ask("Choose a number to preview, or Enter to cancel: ")
    if answer not in {str(n) for n in range(1, len(choices) + 1)}:
        raise ValueError("choose a listed number. Nothing was saved")
    choice = choices[int(answer) - 1]
    ref, selector = choice["ref"], choice["select"]
    read = suggest._read(store, store.source_root(remote_sources=False), ref)
    if not read.ok or suggest._problem(read.text, ref, selector):
        raise ValueError("the selected span is unavailable. Start again")
    selection = selectors.select(read.text, selector, ref)
    if len(selection.span) > 2000:
        raise ValueError("the selection is over 2,000 characters. Choose a narrower selector")
    return SourceInput(ref, select=selector, expected_sha256=selection.sha256), selection


def _preview(store, args):
    session.require_capture_on(store)
    if not person.is_interactive():
        raise ValueError("guided capture needs an interactive terminal. For scripts use tendmem capture")
    store._require_receipted_config()
    config_digest = store._config_digest()
    if not store.config.get("source_root"):
        raise ValueError("configure source_root first with tendmem config set source_root PATH")
    print("1 · Choose a local source")
    print("Use a private terminal. Keep personal information and secrets out of this guide.")
    claim = args.claim or _ask("What should you remember? For example, Run tests with npm test.\nClaim: ")
    if suggest._private(claim) or not claim.isprintable() or not claim.strip():
        raise ValueError("enter a single non-sensitive claim")
    source, selection = _choose(store, claim, args.source, args.select)
    print("\n2 · Check the source against your claim")
    print("Selected text (data only, %s)" % (selection.value_type or "plain text"))
    for row in selection.span.split("\n"):
        print("  > " + row)
    print("Claim · " + claim)
    subject = _subject()
    readers = None
    if store.config["profile"] == "strict":
        readers = [_ask("One intended reader alias (file access still applies): ")]
    inp = CaptureInput(claim=claim, subject=subject, sources=[source], readers=readers,
                       invalidated_if=[{"kind": "source_changed", "ref": source.ref,
                                        "detail": "The selected source no longer supports this claim."}])
    alike = similar(store, claim, [{"ref": source.ref, "sha256": selection.sha256}])
    if alike:
        print("\nSimilar memories (for your information, data only)")
        for row in alike:
            print("  %s · %s · %s · %s" % (row["id"], row["status"], row["subject"], row["why"]))
            print("  > " + row["claim"])
    print("\n3 · Review before saving")
    print("Subject · " + subject)
    print("Claim · " + claim)
    print("Source · " + source.ref + " " + json.dumps(source.select, ensure_ascii=False))
    if readers:
        print("Reader · " + readers[0])
    print("Save the claim and source digest in Git. A change to the selection calls for review.")
    target = "an inbox draft" if store.config["writers"] == "several" else "a memory"
    if person.ask("Type save to create %s, or Enter to cancel: " % target).strip() != "save":
        raise EOFError
    return inp, config_digest


def run(store, args):
    from .cli import _save_capture, _transcript

    try:
        inp, digest = _preview(store, args)
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled. Nothing was saved.")
        return 1
    session.require_capture_on(store)
    inp.transcript = _transcript(None)
    return _save_capture(store, inp, expected_config=digest)
