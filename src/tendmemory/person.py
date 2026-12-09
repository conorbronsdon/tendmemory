"""Who is a person (DESIGN invariant 10, decision 42).

A change that lowers protection is confirmed only with all three of:
the --confirm-as-person flag, an interactive terminal on stdin and stdout,
and a typed confirmation phrase.

This is a tripwire, not authentication. SECURITY.md says the tool is not a
sandbox: a process with the user's terminal or file access can satisfy it or
edit the store by hand. What it stops is an agent confirming its own request
through an ordinary non-interactive tool call.
"""
from __future__ import annotations

import sys


class PersonRequired(PermissionError):
    pass


def is_interactive() -> bool:
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def ask(prompt: str) -> str:
    return input(prompt)


def show(text: str) -> None:
    print(text)


def require_person(confirm_as_person: bool, phrase: str, what: str, detail: str | None = None,
                   consequence: str = "lowers protection") -> None:
    """detail, when given, is shown to the person before the prompt. Both are
    escaped (tendmemory.textsafe), so text from a bundle or a record cannot
    drive the terminal; detail keeps its line breaks, the prompt has none.
    consequence names what the act does, in the prompt ("X <consequence>.
    Type P to confirm")."""
    from .textsafe import line, visible

    if not confirm_as_person:
        raise PersonRequired("%s needs a person: pass --confirm-as-person in an interactive terminal" % what)
    if not is_interactive():
        raise PersonRequired("%s needs a person at an interactive terminal" % what)
    if detail:
        show(visible(detail))
    typed = ask(line("%s %s. Type %s to confirm: " % (what, consequence, phrase)))
    if typed.strip() != phrase:
        raise PersonRequired("confirmation text did not match; nothing changed")
