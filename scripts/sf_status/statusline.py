"""Status line of a launched strand: writes its numbers to the strand's status file.

Started as `sf-status statusline` by Claude Code (stdin: the status JSON). It acts only inside launched
strands, with the same rules as hooks/strand_watch.py: SF_PROJECT and SF_STRAND valid ids, SF_STATE_DIR an
absolute existing directory, `strand_view.enabled` true; otherwise it prints an empty line and writes nothing.
Stores numbers only (context %, cost, rate limits), no content. Never raises.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

HOOKS = Path(__file__).resolve().parent.parent.parent / "hooks"


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _sub(data, *keys):
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def _line(status: dict) -> str:
    parts = []
    if status["context_pct"] is not None:
        parts.append(f"ctx {status['context_pct']:.0f}%")
    if status["cost_usd"] is not None:
        parts.append(f"~{status['cost_usd']:.2f} USD")
    return " · ".join(parts)


def run(stdin_text: str, env: Mapping[str, str], home: Path, now: datetime) -> str:
    try:
        from .events import valid_id

        project, strand, raw_dir = env.get("SF_PROJECT"), env.get("SF_STRAND"), env.get("SF_STATE_DIR")
        if not (valid_id(project) and valid_id(strand) and isinstance(raw_dir, str) and raw_dir):
            return ""
        state_dir = Path(raw_dir)
        if not (state_dir.is_absolute() and state_dir.is_dir()):
            return ""
        sys.path.insert(0, str(HOOKS))
        from sf_config import load_config

        from . import strand_files

        if not load_config(home).strand_view.enabled:
            return ""
        try:
            data = json.loads(stdin_text)
        except ValueError:
            data = None
        status = {
            "v": 1, "time": now.isoformat(),
            "context_pct": _num(_sub(data, "context_window", "used_percentage")),
            "cost_usd": _num(_sub(data, "cost", "total_cost_usd")),
            "five_hour_pct": _num(_sub(data, "rate_limits", "five_hour", "used_percentage")),
            "seven_day_pct": _num(_sub(data, "rate_limits", "seven_day", "used_percentage")),
            "five_hour_resets_at": _num(_sub(data, "rate_limits", "five_hour", "resets_at")),
            "seven_day_resets_at": _num(_sub(data, "rate_limits", "seven_day", "resets_at")),
        }
        strand_files.write_status(state_dir, project, strand, status, now)
        return _line(status)
    except Exception:
        return ""


def main() -> int:
    try:
        out = run(sys.stdin.read(), __import__("os").environ, Path.home(), datetime.now(timezone.utc))
        sys.stdout.write(out + "\n")
    except BaseException:
        pass
    return 0
