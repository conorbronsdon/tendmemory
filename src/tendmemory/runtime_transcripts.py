"""Runtime session transcripts, turned into the kernel's turns.

Restatement taint (restatement.py; docs/MODULES.md section 4) reads a list
of flat turns: `role`, `channel`, `ref`, `text`, and `external`. The
adapters hand over the runtime's own transcript file; this module converts
it. Only tool output matters to the kernel: it keeps what the session read
from outside and drops the rest, and it never reads a user turn as the
principal's words.

Which tool output is external is decided here, per runtime:

- Tools that read or edit the working tree by name (Read, Grep, Glob, Edit,
  Write; Codex's apply_patch) are local.
- Shell output is external, every command. A transcript does not say what
  a command read, and a fetch can hide behind any command (curl, a script,
  an HTTP client in a one-liner), so no list of fetch commands is safe. The
  cost: a capture that repeats 40 or more characters of the session's own
  command output, or quotes it, is stamped `untrusted`. Capture about the
  agent's own work in its own words is unaffected.
- Every other tool (web, MCP, subagents, one this version does not know)
  is external. External can only lower a class, so this fails closed.
- Content a shell command staged in a file and a later Read returned
  arrives as local. That residual is the same as a full paraphrase: it
  escapes as an `agent_report`.
- Codex's built-in web search (`web_search_call`) records the query but no
  result text, so what it read cannot be checked for restatement. It still
  counts as an external read for `capture --hot`.

A supplied transcript must parse: a line that is not a JSON object, a
recognized entry whose fields have the wrong types, or a file with no usable
turn refuses the capture with a fixed message, so a corrupt file never
switches the check off quietly. Entry types this version does not know
(a runtime adds them over time) are skipped.
"""
from __future__ import annotations

import json

FORMATS = ("kernel", "claude-code", "codex")

CLAUDE_CODE_LOCAL = {
    "Read": "local_file", "Grep": "local_file", "Glob": "local_file", "LS": "local_file",
    "Edit": "edit", "MultiEdit": "edit", "Write": "edit", "NotebookEdit": "edit", "NotebookRead": "local_file",
}
CODEX_LOCAL = {"apply_patch": "edit", "update_plan": "edit"}
# Shell tools: kept as channel "shell" for the record, and always external.
SHELL = frozenset({"Bash", "PowerShell", "BashOutput", "exec", "shell", "local_shell", "exec_command",
                   "write_stdin", "wait"})
_REF_KEYS = ("url", "file_path", "path", "notebook_path", "command", "cmd", "pattern", "query")
MALFORMED = "the transcript has a malformed entry; nothing was captured"
EMPTY = "the transcript has no usable turn; nothing was captured"


class TranscriptFormatError(ValueError):
    pass


def _objects(text: str):
    # Not splitlines(): JSON allows U+0085, U+2028 and U+2029 raw in a string.
    for line in text.split("\n"):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            raise TranscriptFormatError(MALFORMED) from None
        if not isinstance(item, dict):
            raise TranscriptFormatError(MALFORMED)
        yield item


def _str(value, optional=True) -> str:
    if value is None and optional:
        return ""
    if not isinstance(value, str):
        raise TranscriptFormatError(MALFORMED)
    return value


def _text_of(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                if "text" in part:
                    parts.append(_str(part["text"]))
                # Other parts (images) carry no text to match.
            else:
                raise TranscriptFormatError(MALFORMED)
        return "\n".join(parts)
    raise TranscriptFormatError(MALFORMED)


def _ref(arguments) -> str:
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return arguments[:500]
    if isinstance(arguments, dict):
        for key in _REF_KEYS:
            value = arguments.get(key)
            if isinstance(value, str):
                return value[:500]
            if isinstance(value, list) and all(isinstance(v, str) for v in value):
                return " ".join(value)[:500]
    return ""


def _tool_turn(name, ref, text, local) -> dict:
    if name in SHELL:
        return {"role": "tool", "channel": "shell", "ref": ref, "text": text, "external": True}
    channel = local.get(name) if isinstance(name, str) else None
    turn = {"role": "tool", "channel": channel or (name if isinstance(name, str) else "unknown"),
            "ref": ref, "text": text}
    if channel is None:
        turn["external"] = True
    return turn


def from_claude_code(text: str) -> list:
    """Claude Code's session JSONL: tool_use blocks in assistant messages,
    tool_result blocks in user messages, joined by id."""
    calls, turns = {}, []
    for entry in _objects(text):
        message = entry.get("message")
        if message is None:
            continue
        if not isinstance(message, dict):
            raise TranscriptFormatError(MALFORMED)
        role, content = message.get("role"), message.get("content")
        if isinstance(content, str):
            if role in ("user", "assistant"):
                turns.append({"role": role, "text": content})
            continue
        if content is None:
            continue
        if not isinstance(content, list):
            raise TranscriptFormatError(MALFORMED)
        for block in content:
            if not isinstance(block, dict):
                raise TranscriptFormatError(MALFORMED)
            kind = block.get("type")
            if kind == "tool_use":
                calls[_str(block.get("id"), optional=False)] = (_str(block.get("name")), _ref(block.get("input")))
            elif kind == "tool_result":
                name, ref = calls.get(_str(block.get("tool_use_id"), optional=False), (None, ""))
                turns.append(_tool_turn(name, ref, _text_of(block.get("content")), CLAUDE_CODE_LOCAL))
            elif kind == "text" and role in ("user", "assistant"):
                turns.append({"role": role, "text": _str(block.get("text"))})
    return turns


def from_codex(text: str) -> list:
    """Codex's rollout JSONL: response_item payloads, with function and
    custom tool calls joined to their outputs by call_id."""
    calls, turns = {}, []
    for entry in _objects(text):
        if entry.get("type") != "response_item":
            continue
        payload = entry.get("payload")
        if not isinstance(payload, dict):
            raise TranscriptFormatError(MALFORMED)
        kind = payload.get("type")
        if kind in ("function_call", "custom_tool_call", "local_shell_call"):
            name = payload.get("name") or ("local_shell" if kind == "local_shell_call" else None)
            args = payload.get("arguments", payload.get("input", payload.get("action")))
            calls[_str(payload.get("call_id"), optional=False)] = (_str(name), _ref(args))
        elif kind in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
            name, ref = calls.get(_str(payload.get("call_id"), optional=False), (None, ""))
            output = payload.get("output")
            if isinstance(output, dict):
                output = output.get("content", output.get("output"))
            turns.append(_tool_turn(name, ref, _text_of(output), CODEX_LOCAL))
        elif kind == "web_search_call":
            # The query only: Codex records no result text (see above).
            action = payload.get("action", {})
            if not isinstance(action, dict):
                raise TranscriptFormatError(MALFORMED)
            turns.append({"role": "tool", "channel": "web_search", "ref": _ref(action), "text": "",
                          "external": True})
        elif kind == "message" and payload.get("role") in ("user", "assistant"):
            turns.append({"role": payload["role"], "text": _text_of(payload.get("content"))})
    return turns


def convert(text: str, fmt: str) -> list:
    from .restatement import parse_jsonl

    try:
        turns = _convert(text, fmt, parse_jsonl)
    except RecursionError:  # JSON nested too deep to parse
        raise TranscriptFormatError(MALFORMED) from None
    return turns


def _convert(text: str, fmt: str, parse_jsonl) -> list:
    if fmt == "kernel":
        turns = parse_jsonl(text)
        for turn in turns:
            fields = [turn.get(k) for k in ("role", "channel", "ref", "text") if k in turn]
            if not fields or not all(isinstance(v, str) for v in fields) or (
                    "external" in turn and not isinstance(turn["external"], bool)):
                raise TranscriptFormatError(MALFORMED)
    elif fmt == "claude-code":
        turns = from_claude_code(text)
    elif fmt == "codex":
        turns = from_codex(text)
    else:
        raise TranscriptFormatError("unknown transcript format; one of %s" % ", ".join(FORMATS))
    if not turns:
        raise TranscriptFormatError(EMPTY)
    return turns


def codex_home() -> str:
    import os

    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


def find_codex_transcript(thread):
    """The rollout file Codex wrote for `thread` (the runtime's
    CODEX_THREAD_ID), or None. The file name ends with the thread id and its
    session_meta names the same id; nothing else is matched."""
    import glob
    import os

    from .session import valid_session_id

    if not valid_session_id(thread):
        return None
    pattern = os.path.join(codex_home(), "sessions", "*", "*", "*", "rollout-*-%s.jsonl" % thread)
    for path in sorted(glob.glob(pattern)):
        try:
            with open(path, encoding="utf-8") as fh:
                first = json.loads(fh.readline() or "null")
        except RecursionError:  # a header nested too deep to parse
            raise TranscriptFormatError(MALFORMED) from None
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        payload = first.get("payload") if isinstance(first, dict) and first.get("type") == "session_meta" else None
        if isinstance(payload, dict) and payload.get("id") == thread:
            return path
    return None
