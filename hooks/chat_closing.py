"""Does the last answer of a chat wait for the user? Pure text rules, nothing is stored.

An answer may end with a closing line: `WARTET AUF DICH` (waits for you),
`DU BIST DRAN` (your next step in work you are doing right now, no question) or
`NICHTS OFFEN` (nothing to do). Without one the end of the text decides.
"""
from __future__ import annotations

import re

MARKER = re.compile(r"^[\s>*_#-]*(WARTET AUF DICH|DU BIST DRAN|NICHTS OFFEN)\b")
STATE = {"WARTET AUF DICH": "question", "DU BIST DRAN": "turn", "NICHTS OFFEN": "done"}
URL = re.compile(r"https?://\S+")
QUESTION_MARK = re.compile(r"\?(?=[\s\"')*_\]]|$)")
PARAGRAPHS = 3
ASKS = ("soll ich", "sag mir", "sag bescheid", "gib mir bescheid", "bitte best\u00e4tig", "bitte entscheid",
        "deine freigabe", "warte auf dich", "warte auf deine", "let me know", "should i", "do you want",
        "would you like", "please confirm", "waiting for you")


def _without_code(text: str) -> list[str]:
    """Lines outside ``` blocks; an unclosed block runs to the end."""
    lines, in_code = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
        elif not in_code:
            lines.append(line)
    return lines


def closing_state(text: object) -> str:
    """"question", "turn" or "done"; never raises. No text counts as a question."""
    if not isinstance(text, str) or not text.strip():
        return "question"
    lines = _without_code(text)
    for line in reversed(lines):
        match = MARKER.match(line)
        if match:
            return STATE[match.group(1)]
    paragraphs = [p for p in re.split(r"\n\s*\n", "\n".join(lines)) if p.strip()]
    end = URL.sub("", "\n\n".join(paragraphs[-PARAGRAPHS:]))
    asks = QUESTION_MARK.search(end) or any(a in end.lower() for a in ASKS)
    return "question" if asks else "done"
