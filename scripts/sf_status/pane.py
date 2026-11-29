"""Reading a tmux pane of a Claude Code strand (pure functions, no side effects)."""
import re

SEPARATOR = re.compile(r"^\s*\u2500{10,}.*$")  # the upper line may carry a name
PROMPT = "\u276f"
ESCAPE = re.compile(r"\x1b\[([0-9;:]*)([A-Za-z])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


def strip_dim(line: str, dim: bool) -> tuple[str, bool]:
    """Remove escape sequences and drop dimmed (SGR 2) or grey (SGR 90) text, as Claude Code shows its
    suggestion for the next input. Returns the text and the state at the end of the line."""
    parts, pos = [], 0
    for m in ESCAPE.finditer(line):
        if not dim:
            parts.append(line[pos:m.start()])
        pos = m.end()
        if m.group(2) != "m":
            continue
        values = re.split(r"[;:]", m.group(1))
        i = 0
        while i < len(values):
            v = values[i]
            if v in ("38", "48", "58"):  # extended colour: skip 5;n or 2;r;g;b
                i += 3 if i + 1 < len(values) and values[i + 1] == "5" else 5
                continue
            if v in ("", "0", "22", "39"):
                dim = False
            elif v in ("2", "90"):
                dim = True
            i += 1
    if not dim:
        parts.append(line[pos:])
    return "".join(parts), dim


def input_field(screen_with_escapes: str) -> str:
    """Text the user typed in the input field: the lines between the last two separator lines, without the
    leading prompt character. Fewer than two separators: empty. Dimmed text (a suggestion) is left out."""
    lines, dim = [], False
    for raw in screen_with_escapes.splitlines():
        text, dim = strip_dim(raw, dim)
        lines.append(text)
    marks = [i for i, ln in enumerate(lines) if SEPARATOR.match(ln)]
    if len(marks) < 2:
        return ""
    inner = [ln.strip() for ln in lines[marks[-2] + 1:marks[-1]]]
    if inner and inner[0].startswith(PROMPT):
        inner[0] = inner[0][1:].strip()
    return " ".join(" ".join(inner).split())


def idle(screen: str) -> bool:
    return "esc to interrupt" not in "\n".join(screen.splitlines()[-12:])
