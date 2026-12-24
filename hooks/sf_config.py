"""Shared per-user settings loader for the software-factory hooks.

Reads ~/.claude/software-factory.json. Standard library only. Never raises:
any problem falls back to defaults, validated per field.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MODE = "block"
VALID_MODES = ("block", "warn")
DEFAULT_THRESHOLDS = (150000, 300000)


VALID_EDITORS = ("auto", "cursor", "vscode")
MINUTES_MAX = 1440
CLOCK = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")


@dataclass(frozen=True)
class ChatsConfig:
    enabled: bool = False
    notify: bool = True
    silent_minutes: int = 10
    editor: str = "auto"
    questions: bool = False


@dataclass(frozen=True)
class StrandViewConfig:
    enabled: bool = False


@dataclass(frozen=True)
class AlertsConfig:
    """Reminders of open questions; the limits of the phone fields are those of Pushover."""
    mac_repeat: bool = False
    phone: bool = False
    repeat_minutes: tuple[int, ...] = (5, 15, 30, 60)
    phone_after_minutes: int = 5
    phone_idle_minutes: int = 2
    phone_retry_minutes: int = 15
    phone_hours: int = 3
    quiet_from: str = "21:00"
    quiet_to: str = "07:00"


@dataclass(frozen=True)
class Config:
    mode: str
    thresholds: tuple[int, int]
    state_dir: Path
    reminders_file: Path
    chats: ChatsConfig = ChatsConfig()
    strand_view: StrandViewConfig = StrandViewConfig()
    alerts: AlertsConfig = AlertsConfig()


def _valid_thresholds(value) -> bool:
    if not isinstance(value, list) or len(value) != 2:
        return False
    if any(type(v) is not int or v <= 0 for v in value):
        return False
    return value[0] < value[1]


def _load_chats(raw) -> ChatsConfig:
    d = ChatsConfig()
    if not isinstance(raw, dict):
        return d
    enabled, notify = raw.get("enabled"), raw.get("notify")
    minutes, editor = raw.get("silent_minutes"), raw.get("editor")
    questions = raw.get("questions")
    return ChatsConfig(
        enabled=enabled if type(enabled) is bool else d.enabled,
        notify=notify if type(notify) is bool else d.notify,
        silent_minutes=minutes if type(minutes) is int and minutes > 0 else d.silent_minutes,
        editor=editor if isinstance(editor, str) and editor in VALID_EDITORS else d.editor,
        questions=questions if type(questions) is bool else d.questions,
    )


def _load_strand_view(raw) -> StrandViewConfig:
    d = StrandViewConfig()
    if not isinstance(raw, dict):
        return d
    enabled = raw.get("enabled")
    return StrandViewConfig(enabled=enabled if type(enabled) is bool else d.enabled)


def _load_alerts(raw) -> AlertsConfig:
    d = AlertsConfig()
    if not isinstance(raw, dict):
        return d

    def pick(name: str, valid):
        value = raw.get(name)
        return value if valid(value) else getattr(d, name)

    def flag(value) -> bool:
        return type(value) is bool

    def number(top: int):
        return lambda value: type(value) is int and 1 <= value <= top

    def clock(value) -> bool:
        return isinstance(value, str) and CLOCK.fullmatch(value) is not None

    def stages(value) -> bool:
        return (isinstance(value, list) and bool(value) and all(map(number(MINUTES_MAX), value))
                and all(a < b for a, b in zip(value, value[1:])))

    return AlertsConfig(
        mac_repeat=pick("mac_repeat", flag),
        phone=pick("phone", flag),
        repeat_minutes=tuple(pick("repeat_minutes", stages)),
        phone_after_minutes=pick("phone_after_minutes", number(MINUTES_MAX)),
        phone_idle_minutes=pick("phone_idle_minutes", number(MINUTES_MAX)),
        phone_retry_minutes=pick("phone_retry_minutes", number(180)),
        phone_hours=pick("phone_hours", number(3)),
        quiet_from=pick("quiet_from", clock),
        quiet_to=pick("quiet_to", clock),
    )


def load_config(home: Path | None = None) -> Config:
    home_dir = home if home is not None else Path.home()
    base = home_dir / ".claude"
    state_dir = base / "software-factory" / "state"
    data: dict = {}
    try:
        loaded = json.loads((base / "software-factory.json").read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, ValueError):
        pass

    mode = data.get("mode")
    if not (isinstance(mode, str) and mode in VALID_MODES):
        mode = DEFAULT_MODE
    raw = data.get("context_thresholds")
    thresholds = (raw[0], raw[1]) if _valid_thresholds(raw) else DEFAULT_THRESHOLDS

    reminders_file = base / "reminders.md"
    raw_path = data.get("reminders_file")
    if isinstance(raw_path, str) and raw_path:
        # Expanded by hand against home, not expanduser, so tests stay isolated.
        if raw_path == "~" or raw_path.startswith("~/"):
            reminders_file = home_dir / raw_path[1:].lstrip("/")
        else:
            reminders_file = Path(raw_path)
    return Config(
        mode=mode,
        thresholds=thresholds,
        state_dir=state_dir,
        reminders_file=reminders_file,
        chats=_load_chats(data.get("chats")),
        strand_view=_load_strand_view(data.get("strand_view")),
        alerts=_load_alerts(data.get("alerts")),
    )
