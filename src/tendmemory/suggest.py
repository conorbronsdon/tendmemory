"""Suggest source selectors before capture (DESIGN section 5).

Read only named local files and a few conventional definitions. A suggestion
must pass the record schema and the same selector engine as capture. It
contains no excerpt or digest and never becomes a source automatically.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex

import jsonschema

from . import gate, reader, selectors
from .credentials import find_credentials
from .schema import RECORD_SCHEMA
from .sidecar import personal_data_shapes
from .store import refuses_unfinished_restore

_SELECTOR = jsonschema.Draft202012Validator(RECORD_SCHEMA["$defs"]["selector"])
# The schema has a shared pool of fields. A selector in a suggestion
# should never carry an option its own kind would silently ignore.
_FIELDS = {
    "whole": set(), "regex": {"pattern"}, "heading": {"heading"},
    "lines": {"from", "to"}, "json_path": {"path"},
    "table_row": {"key", "key_column", "columns"},
}
_ENV_EXAMPLES = (".env.example", ".env.sample", ".env.template")
_MAX_FILES = 8
_MAX_CHOICES = 12
_END = r"(?=$|[\s`'\"),;!?]|[.:](?:$|\s))"
_MAKE = re.compile(r"\bg?make[ \t]+([A-Za-z0-9_][\w./-]*)" + _END)
_SCRIPT = re.compile(r"(?:\b(?:(?:npm|pnpm|yarn|bun)\s+(?:run|run-script)\s+|(?:pnpm|yarn)\s+)"
                     r"([A-Za-z0-9_][\w.:-]*)|\bnpm\s+(start|stop|test|restart))" + _END)
_ENV = re.compile(r"(?:\$\{?|%|\bprocess\.env\.|(?i:\b(?:set|export|env(?:ironment)?(?: variable)?) +))"
                  r"([A-Z][A-Z0-9_]*)\b|\b([A-Z][A-Z0-9]*_[A-Z0-9_]+)\b")
_PATH = re.compile(r"(?:\./)?(?:[\w.-]+/)*(?:[\w.-]+\.[A-Za-z0-9_-]+|GNUmakefile|[Mm]akefile|Dockerfile)")
_JSON_PATH = re.compile(r"\$[.\[][^\s`'(),;]*")
_PRIVATE = "Possible credentials or personal information. Choose a narrower, non-sensitive source."
_LOCAL = "Use a relative path below source_root with forward slashes. Remote and private files are skipped."


def _private(text):
    return bool(find_credentials(text) or personal_data_shapes(text))


def _names(pattern, claim):
    return list(dict.fromkeys(m.group(m.lastindex).rstrip(".:") for m in pattern.finditer(claim)))


def _files(claim, make, scripts, env):
    # No repository walks, glob expansion, command execution or environment lookup.
    paths = []
    for token in re.findall(r"[^\s`'\"()<>{},;]+", claim):
        token = token.rstrip(".:!?")
        if (_PATH.fullmatch(token) and not token.startswith("process.env.")
                and token not in make and token not in scripts):
            paths.append(token.removeprefix("./"))
    if make and not any(p.endswith((".mk", "Makefile", "makefile")) for p in paths):
        paths.append("Makefile")
    if scripts and not any(p.split("/")[-1] == "package.json" for p in paths):
        paths.append("package.json")
    if env and not any(p.split("/")[-1] in _ENV_EXAMPLES for p in paths):
        paths.extend(_ENV_EXAMPLES)
    return list(dict.fromkeys(paths))


def _mentions(claim, label):
    if not label or len(label) > 160 or label.casefold() not in claim.casefold():
        return False
    return re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", claim, re.IGNORECASE) is not None


def _candidates(ref, text, claim, make, scripts, env):
    name = ref.split("/")[-1]
    if name in ("Makefile", "makefile", "GNUmakefile") or name.endswith(".mk"):
        for target in make:
            # Bind a simple target, prerequisites and contiguous tabbed recipe.
            # In particular, do not select an assignment using ':='.
            pattern = r"^(" + re.escape(target) + r"[ \t]*:(?:[^=:\n].*)?(?:\n\t.*)*)$"
            yield "Make target and recipe", {"kind": "regex", "pattern": pattern}
    elif name in _ENV_EXAMPLES:
        for var in env:
            pattern = r"^((?:export[ \t]+)?" + var + r"[ \t]*=.*)$"
            yield "Environment template assignment", {"kind": "regex", "pattern": pattern}
    elif name.lower().endswith((".json", ".yml", ".yaml")):
        if name == "package.json":
            for script in scripts:
                step = "." + script if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", script) else (
                    "[" + json.dumps(script) + "]")
                yield "Package script", {"kind": "json_path", "path": "$.scripts" + step}
        for path in _JSON_PATH.findall(claim):
            yield "Named field", {"kind": "json_path", "path": path.rstrip(".!?")}
    elif name.lower().endswith((".md", ".markdown")):
        lines = selectors.normalize_newlines(text).split("\n")
        # Use the kernel's interpretation of fences, headings and escaped pipes.
        for _, rows in selectors._tables(lines):
            for _, cells in rows:
                if cells and _mentions(claim, cells[0]):
                    yield "Markdown row", {"kind": "table_row", "key": cells[0]}
        for _, _, heading in selectors._headings(lines):
            if _mentions(claim, heading):
                yield "Markdown section", {"kind": "heading", "heading": heading}
    elif len(text) <= 8192 and text.count("\n") < 100:
        yield "Small file (any edit changes the span)", {"kind": "whole"}


def _with_fallback(choices, ref, when_unmatched):
    # Offer a manual choice only if no candidates were inferred. A
    # rejected candidate must never trigger a less specific fallback.
    found = False
    for choice in choices:
        found = True
        yield choice
    if not found:
        yield "Your selection", when_unmatched(ref)


def _advice(ref):
    if ref.endswith((".json", ".yaml", ".yml")):
        return "Name a field such as $.scripts.test in the claim or supply --select with a json_path."
    if ref.endswith((".md", ".markdown")):
        return "Name a Markdown heading or a first-column row key in the claim, or supply --select."
    if ref.endswith(("Makefile", "makefile", ".mk")):
        return "Include make followed by a simple target name in the claim."
    if ref.endswith(_ENV_EXAMPLES):
        return "Name the environment variable as $NAME in the claim."
    return "Choose a smaller source or use --select to identify the exact span."


def _read(store, root, ref):
    leaf = ref.split("/")[-1]
    if (not reader.is_local_ref(ref) or not ref.isprintable() or ref.startswith("-")
            or ":" in ref or (leaf.casefold().startswith(".env") and leaf not in _ENV_EXAMPLES)):
        return reader.Read(None, _LOCAL)
    if _private(ref):
        return reader.Read(None, _PRIVATE)
    try:
        problem = root.ref_problem(ref) or root.link_problem(ref)
        if problem:
            return reader.Read(None, problem)
        where, problem, _ = gate.locate(store, ref)
        if where != "ok":
            return reader.Read(None, problem)
        return root.read(ref)
    except (OSError, RuntimeError, ValueError):
        return reader.Read(None, "The file could not be read. Check its path under source_root.")


def _diagnose(kind, reason):
    # Never interpolate untrusted input, source values or parser errors.
    if kind == "heading":
        if "needs heading text" in reason:
            return "Give a nonempty Markdown heading."
        return ("Heading matched more than once. Include its Markdown level, such as ## Setup."
                if "matched 0" not in reason else "Heading not found. Check spelling and Markdown level.")
    if kind == "table_row":
        if "column " in reason:
            return "A requested column is missing. Check the exact header names."
        return ("No matching row. Check the key and key_column, including case."
                if "matched 0" in reason else "Several rows match. Choose a unique key and key_column.")
    if kind == "json_path":
        if "more than once" in reason:
            return "The path uses a duplicate key. Remove duplicate keys in the source before capture."
        if "matched nothing" in reason:
            return "No field at this path. Check key spelling, case and array indexes."
        return "Check the JSON or YAML. Use string keys and avoid YAML aliases."
    if kind == "regex":
        return ("Several matches. Anchor the pattern or narrow the target."
                if "2 or more" in reason else "No unique captured value. Check the name and the first group.")
    return "Check the line range. Line numbers start at 1 and both endpoints must exist."


def _problem(text, ref, selector):
    """Return safe, actionable feedback, or None for a usable selector."""
    if not isinstance(selector, dict) or selector.get("kind") not in selectors.KINDS:
        return "Choose a selector kind from " + ", ".join(selectors.KINDS) + "."
    kind = selector["kind"]
    if selector.keys() - _FIELDS[kind] - {"kind"}:
        fields = ", ".join(["kind", *sorted(_FIELDS[kind])])
        return "Remove unsupported fields. The %s selector accepts %s." % (kind, fields)
    if not _SELECTOR.is_valid(selector):
        return {
            "regex": "Give pattern as a string of up to 200 characters.",
            "json_path": "Give path as a string beginning with $.",
            "table_row": "Give a text key, optional key_column and an optional list of columns.",
            "heading": "Give the heading text in heading.",
            "lines": "Give positive integer line numbers in from and to.",
            "whole": "Use only kind for a whole-file selector.",
        }[kind]
    metadata = json.dumps(selector, ensure_ascii=False)
    if _private(metadata):
        return _PRIVATE
    if not metadata.isprintable():
        return "Avoid invisible or control characters in selectors."
    try:
        if selectors.validate(selector):
            if kind == "regex":
                return "Use a bounded regex with a capture group. Omit lookaround and backreferences."
            if kind == "json_path":
                return 'Use $ with .name, [index] or ["key"] steps. Wildcards are unsupported.'
            return "Use a line range with 1 <= from <= to."
        selected = selectors.select(text, selector, ref)
    except (ValueError, TypeError, RecursionError, OverflowError):
        return "Simplify the selector or source. The kernel could not parse it."
    if not selected.ok:
        return _diagnose(kind, selected.reason or "")
    if not selected.span.strip():
        return "The selected span is empty. Choose a nonempty definition."
    try:
        selected.span.encode("utf-8")
    except UnicodeEncodeError:
        return "The selected value cannot be encoded as UTF-8. Check Unicode escapes in the source."
    if _private(selected.span):
        return _PRIVATE
    return None


@refuses_unfinished_restore
def suggest(store, claim="", source=None, selector=None, *, when_unmatched=None, directory=None):
    """Propose selectors without reading remote sources or changing the store."""
    if directory is not None and (source is not None or selector is not None):
        raise ValueError("--directory cannot be combined with --source or --select")
    if selector is not None and source is None:
        raise ValueError("--select needs --source PATH")
    if not claim.strip() and source is None:
        raise ValueError("give --claim TEXT or --source PATH")
    if store.config_warning:
        raise ValueError("check the store configuration with tendmem doctor before looking for sources")
    if len(claim) > 4096:
        raise ValueError("shorten the claim to 4096 characters or fewer")
    if _private(claim):
        return {"suggestions": [], "notes": [_PRIVATE]}
    try:
        root = store.source_root(remote_sources=False)
        problem = root.problem()
    except (OSError, ValueError, RuntimeError):
        problem = "Cannot open the configured source root"
    if problem:
        return {"suggestions": [], "notes": [problem + ". Check source_root with tendmem config get."]}
    if directory is not None:
        from .selector_hints import project_hints
        claim, make, scripts, env, refs = project_hints(claim, directory)
    else:
        make, scripts, env = (_names(pattern, claim) for pattern in (_MAKE, _SCRIPT, _ENV))
        refs = [source] if source is not None else _files(claim, make, scripts, env)
    notes, suggestions, seen = [], [], set()
    prefix = directory + "/" if directory is not None else ""
    defaults = {prefix + name for name in _ENV_EXAMPLES if name not in claim}
    if directory is not None:
        notes.append("To check a single file, drop --directory and pass its source-root-relative path with --source.")
    if not refs:
        notes.append("Name a path, make target, package script or environment variable, or pass --source PATH.")
    if len(refs) > _MAX_FILES:
        notes.append("Checked only the first eight files. Use --source to focus on one.")
    for ref in refs[:_MAX_FILES]:
        read = _read(store, root, ref)
        if not read.ok:
            if read.reason == "file not found":
                if source is None and ref in defaults:
                    continue
                notes.append("File not found under source_root. Give the defining file with --source.")
            else:
                notes.append(read.reason)
            continue
        if "\x00" in read.text:
            notes.append("Use a UTF-8 text source without binary data.")
            continue
        choices = ([("Supplied selector", selector)] if selector is not None else
                   _candidates(ref, read.text, claim, make, scripts, env))
        if when_unmatched is not None and source is not None and selector is None:
            choices = _with_fallback(choices, ref, when_unmatched)
        found = False
        for reason, choice in choices:
            found = True
            key = (ref, None if selector is not None else json.dumps(choice, sort_keys=True))
            if key in seen:
                continue
            if len(seen) == _MAX_CHOICES:
                notes.append("Checked only twelve selectors. Narrow the claim or pass --select.")
                break
            seen.add(key)
            problem = _problem(read.text, ref, choice)
            if problem:
                notes.append(problem)
            else:
                suggestions.append({"ref": ref, "select": choice, "reason": reason})
                if choice["kind"] == "lines":
                    notes.append("Line ranges can shift when text is inserted above them.")
        if not found:
            notes.append(_advice(ref))
    if not suggestions and not notes:
        notes.append("No environment template found. Use .env.example, .env.sample or .env.template.")
    return {"suggestions": suggestions, "notes": list(dict.fromkeys(notes))}


def _selector(raw):
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError
        return dict(pairs)

    try:
        obj = json.loads(raw, object_pairs_hook=unique)
        if isinstance(obj, dict):
            return obj
    except (ValueError, RecursionError):
        pass
    raise argparse.ArgumentTypeError("--select needs one JSON object with unique keys")


def _cmd(args):
    from .cli import _store

    if args.capture and args.directory is not None:
        raise ValueError("--directory is for suggestions only. Review a selector before capture.")
    if args.capture:
        from . import guided_capture
        return guided_capture.run(_store(args), args)
    result = suggest(_store(args), args.claim, args.source, args.select, directory=args.directory)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print("Source suggestions (nothing written)" if result["suggestions"] else "No usable selector found.")
        for n, choice in enumerate(result["suggestions"], 1):
            print("%d. %s" % (n, choice["reason"]))
            print("   " + shlex.join(["--source", choice["ref"], "--select", json.dumps(choice["select"])]))
        for note in result["notes"]:
            print("  " + note)
        if result["suggestions"]:
            print("Check the selected span yourself. To accept, include the chosen pair in tendmem capture.")
    return 0 if result["suggestions"] else 1


def add_parser(sub):
    parser = sub.add_parser("suggest", help="find or check local source selectors before capture")
    parser.add_argument("--claim", default="", help="a claim naming a file, make target, script or variable")
    parser.add_argument("--directory", metavar="DIR", help="look only in this project under source_root")
    parser.add_argument("--source", metavar="PATH", help="restrict to this file relative to source_root")
    parser.add_argument("--select", type=_selector, metavar="JSON", help="test one selector against --source")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="return suggestions and notes as JSON")
    mode.add_argument("--capture", action="store_true",
                      help="in a terminal, choose and preview one source, then type save to capture")
    parser.set_defaults(func=_cmd)
