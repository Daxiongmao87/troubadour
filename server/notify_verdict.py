"""The notify verdict: how a background turn says whether to tell a person.

A scheduled task, a project report or any other engine-started turn runs
while nobody is watching, and its agent is the one that just did the work and
knows what matters. It used to have no way to say "tell them" or "nothing to
report" -- a blank reply was an *error*, and every automatic card used a flag
fixed in code. Instead of a second model call to ask the same agent again, the
turn ends with one structured line, the way a project worker ends with
``[project: done]``:

    [notify: none]    nothing the user needs to see
    [notify: feed]    worth a Feed card (the proactive dial decides)
    [notify: urgent]  they need to see it now (survives "only important")

The text before the line is what they read. The line itself is removed from
what is shown.
"""
from __future__ import annotations

import re

#: Appended to the prompt of every engine-started turn.
NOTE = ("\n\n(Background turn: the user is not watching. End your reply with "
        "exactly one line: [notify: none] if there is nothing they need to "
        "see, [notify: feed] if it deserves a Feed card, or [notify: urgent] "
        "if they need to see it now. Everything before that line is what "
        "they will read.)")

#: The verdict at the end of a line: on a line of its own (what the prompt
#: asks for) or after the last sentence (what models often do).
_LINE = re.compile(r"(?im)[ \t]*\[notify:[ \t]*(none|feed|urgent)[ \t]*\][ \t]*$")


def parse(text: str) -> tuple[str | None, str]:
    """The last verdict in ``text`` (or None) and the text without it."""
    matches = list(_LINE.finditer(text or ""))
    if not matches:
        return None, (text or "").strip()
    verdict = matches[-1].group(1).lower()
    return verdict, _LINE.sub("", text).strip()
