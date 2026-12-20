"""The start file of a strand: is it there and does it name a model?

Rows `zug-...` are exempt: their file is filled from the train template after the approval.
"""
import re
from pathlib import Path

TRAIN_PREFIX = "zug-"
_MODEL = re.compile(r"^\*\*Model:\*\*[ \t]*(haiku|sonnet|opus)\b", re.MULTILINE)


def path(state_dir: Path, project: str, short: str) -> Path:
    return Path(state_dir) / "start" / project / f"{short.lower()}.md"  # strands are named in lower case


def problem(state_dir: Path, project: str, short: str) -> str:
    """"" when the strand can start from its file; else "missing" or "no model"."""
    if short.lower().startswith(TRAIN_PREFIX):
        return ""
    try:
        text = path(state_dir, project, short).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "missing"
    return "" if _MODEL.search(text) else "no model"
