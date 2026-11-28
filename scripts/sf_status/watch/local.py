"""Software-Factory-Watcher: local sources (running chats, due reminders, reminders agent).

Reads through the existing hook modules in `hooks/` (not modified). Every function
returns [] / False on any import or read error and never raises. Datetimes are
the ISO strings the hooks already store (chats) or `date.isoformat()` / "HH:MM"
(reminders).
"""
from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

# repo: <root>/hooks; packaged app: <resources>/core/hooks
HOOKS_DIR = Path(__file__).resolve().parents[3] / "hooks"


def _ensure_path() -> None:
    p = str(HOOKS_DIR)
    if p not in sys.path:
        sys.path.insert(0, p)


def chats(home: Path, now: datetime) -> list[dict]:
    try:
        _ensure_path()
        import chat_state

        records = chat_state.load_all(chat_state.chats_dir(home), now)
        return [{"session_id": r.session_id, "cwd": r.cwd, "project": r.project,
                 "state": r.state, "since": r.since, "last_event": r.last_event}
                for r in records]
    except Exception:
        return []


def due_reminders(home: Path, today: date) -> list[dict]:
    try:
        _ensure_path()
        import reminders
        import sf_config

        path = sf_config.load_config(home).reminders_file
        entries = reminders.parse(path.read_text(encoding="utf-8-sig"))
        hits = sorted((e for e in entries if e.day <= today), key=reminders.sort_key)
        return [{"day": e.day.isoformat(),
                 "time": e.time.strftime("%H:%M") if e.time else None,
                 "project": e.project, "text": e.text, "when": reminders.when(e)}
                for e in hits]
    except Exception:
        return []


def reminders_agent_installed(home: Path) -> bool:
    try:
        return (home / "Library" / "LaunchAgents" / "software-factory.reminders.plist").exists()
    except Exception:
        return False
