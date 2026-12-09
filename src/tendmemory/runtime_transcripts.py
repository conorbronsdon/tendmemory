"""Runtime session transcripts, turned into the kernel's turns.

Restatement taint (restatement.py; docs/MODULES.md section 4) reads a list
of flat turns: `role`, `channel`, `ref`, `text`, and `external`. The
adapters hand over the runtime's own transcript file; this module converts
it. Only tool output matters to the kernel: it keeps what the session read
from outside and drops the rest, and it never reads a user turn as the
principal's words.

Which tool output is local is decided here, per runtime. A tool that reads
or edits the working tree, or runs a shell command, is local; every other
tool, an MCP tool, a subagent or one this version does not know, is
external. External can only lower a class, so an unknown tool fails closed.
Shell output counts as local even when the command fetched a page: the
transcript does not say what a command read, and treating every command as
external would taint every capture about the agent's own test runs. That
residual is the same as a full paraphrase: it escapes as an `agent_report`.

Lines that are not JSON objects, and entries this module does not
recognize, are skipped: a runtime adds entry types over time, and a skipped
entry can only leave a restatement unmatched, never raise a class.
"""
from __future__ import annotations

import json

FORMATS = ("kernel", "claude-code", "codex")

CLAUDE_CODE_LOCAL = {
    "Read": "local_file", "Grep": "local_file", "Glob": "local_file", "LS": "local_file",
    "Edit": "edit", "MultiEdit": "edit", "Write": "edit", "NotebookEdit": "edit", "NotebookRead": "local_file",
    "Bash": "shell", "PowerShell": "shell", "BashOutput": "shell",
}
CODEX_LOCAL = {
    "exec": "shell", "shell": "shell", "local_shell": "shell", "exec_command": "shell",
    "write_stdin": "shell", "apply_patch": "edit", "wait": "shell", "update_plan": "edit",
}
_REF_KEYS = ("url", "file_path", "path", "notebook_path", "command", "pattern", "query")


class TranscriptFormatError(ValueError):
    pass


def _objects(text: str):
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            yield item


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(parts)
    return ""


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
    return ""


def _tool_turn(name, ref, text, local) -> dict:
    channel = local.get(name)
    turn = {"role": "tool", "channel": channel or (name or "unknown"), "ref": ref, "text": text}
    if channel is None:
        turn["external"] = True
    return turn


def from_claude_code(text: str) -> list:
    """Claude Code's session JSONL: tool_use blocks in assistant messages,
    tool_result blocks in user messages, joined by id."""
    calls, turns = {}, []
    for entry in _objects(text):
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        role, content = message.get("role"), message.get("content")
        if isinstance(content, str):
            if role in ("user", "assistant"):
                turns.append({"role": role, "text": content})
            continue
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "tool_use" and isinstance(block.get("id"), str):
                calls[block["id"]] = (block.get("name"), _ref(block.get("input")))
            elif kind == "tool_result":
                name, ref = calls.get(block.get("tool_use_id"), (None, ""))
                turns.append(_tool_turn(name, ref, _text_of(block.get("content")), CLAUDE_CODE_LOCAL))
            elif kind == "text" and role in ("user", "assistant") and isinstance(block.get("text"), str):
                turns.append({"role": role, "text": block["text"]})
    return turns


def from_codex(text: str) -> list:
    """Codex's rollout JSONL: response_item payloads, with function and
    custom tool calls joined to their outputs by call_id."""
    calls, turns = {}, []
    for entry in _objects(text):
        payload = entry.get("payload") if entry.get("type") == "response_item" else None
        if not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        if kind in ("function_call", "custom_tool_call", "local_shell_call"):
            name = payload.get("name") or ("local_shell" if kind == "local_shell_call" else None)
            args = payload.get("arguments", payload.get("input", payload.get("action")))
            if isinstance(payload.get("call_id"), str):
                calls[payload["call_id"]] = (name, _ref(args))
        elif kind in ("function_call_output", "custom_tool_call_output", "local_shell_call_output"):
            name, ref = calls.get(payload.get("call_id"), (None, ""))
            output = payload.get("output")
            if isinstance(output, dict):
                output = output.get("content", output.get("output"))
            turns.append(_tool_turn(name, ref, _text_of(output), CODEX_LOCAL))
        elif kind == "web_search_call":
            action = payload.get("action") if isinstance(payload.get("action"), dict) else {}
            turns.append({"role": "tool", "channel": "web_search", "ref": _ref(action),
                          "text": _text_of(payload.get("output") or ""), "external": True})
        elif kind == "message" and payload.get("role") in ("user", "assistant"):
            turns.append({"role": payload["role"], "text": _text_of(payload.get("content"))})
    return turns


def convert(text: str, fmt: str) -> list:
    from .restatement import parse_jsonl

    if fmt == "kernel":
        return parse_jsonl(text)
    if fmt == "claude-code":
        return from_claude_code(text)
    if fmt == "codex":
        return from_codex(text)
    raise TranscriptFormatError("unknown transcript format %r; one of %s" % (fmt, ", ".join(FORMATS)))


def codex_home() -> str:
    import os

    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


def find_codex_transcript(cwd, newest: int = 200):
    """The newest Codex rollout file whose session started in `cwd`, or None.
    Only the first line of each file (its session_meta) is read, and only
    the `newest` most recent files are looked at."""
    import glob
    import os

    want = os.path.normcase(os.path.realpath(str(cwd)))
    pattern = os.path.join(codex_home(), "sessions", "*", "*", "*", "rollout-*.jsonl")
    try:
        files = sorted(glob.glob(pattern), key=os.path.getmtime, reverse=True)[:newest]
    except OSError:
        return None
    for path in files:
        try:
            with open(path, encoding="utf-8") as fh:
                first = json.loads(fh.readline() or "null")
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        payload = first.get("payload") if isinstance(first, dict) and first.get("type") == "session_meta" else None
        where = payload.get("cwd") if isinstance(payload, dict) else None
        if isinstance(where, str) and os.path.normcase(os.path.realpath(where)) == want:
            return path
    return None
