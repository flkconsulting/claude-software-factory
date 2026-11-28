#!/usr/bin/env python3
"""Hook: keeps one small state file per running Claude chat (for the chat overview).

Registered for SessionStart, UserPromptSubmit, PreToolUse, PermissionRequest,
PostToolUse, PostToolUseFailure, Stop and SessionEnd. Reads the event from stdin,
updates ~/.claude/software-factory/chats/<safe_id>.json and does nothing when
`chats.enabled` is false (see sf_config). Only the event, tool name, cwd, project
name, times, entry point and editor are stored, never prompts, commands or
messages. The hook never writes to stdout or stderr and always ends with exit 0;
failures go to chats/errors.log (event name, tool name, error class only).

`--html` builds and opens the overview page (also when disabled).

SF_CHATS_NOW (ISO time with zone) overrides the clock, SF_CHATS_NO_NOTIFY=1
suppresses notifications, SF_CHATS_NO_OPEN=1 the browser and SF_CHATS_PLATFORM
the platform; all are read only for tests.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Mapping

ORPHAN_AFTER = timedelta(hours=24)
NOTIFY_THROTTLE = timedelta(seconds=30)
LOG_LINES = 200
# File mtimes can lag the wall clock (coarse clocks); a false positive costs one rebuild.
REBUILD_MTIME_SLACK = 2.0
STATES = ("working", "permission", "question", "idle")
HANDLED = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest",
           "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd")
WINDOWS_PATH = re.compile(r"^[A-Za-z]:[\\/]")


@dataclass(frozen=True)
class Record:
    session_id: str
    cwd: str
    project: str
    state: str
    since: str
    last_event: str
    tool: str | None
    open_tool: str | None
    open_since: str | None
    entry: str | None
    editor: str
    notified_at: str | None

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @staticmethod
    def from_dict(d) -> "Record | None":
        if not isinstance(d, dict):
            return None
        try:
            required = ("session_id", "cwd", "project", "state", "since", "last_event", "editor")
            optional = ("tool", "open_tool", "open_since", "entry", "notified_at")
            if any(not isinstance(d.get(k), str) for k in required):
                return None
            if any(d.get(k) is not None and not isinstance(d.get(k), str) for k in optional):
                return None
            if d["state"] not in STATES:
                return None
            for k in ("since", "last_event"):
                if _parse_time(d[k]) is None:
                    return None
            return Record(**{k: d.get(k) for k in required + optional})
        except (TypeError, ValueError):
            return None


def _parse_time(text) -> datetime | None:
    try:
        t = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo is not None else None


def _project(cwd: str) -> str:
    path = PureWindowsPath(cwd) if WINDOWS_PATH.match(cwd) else PurePosixPath(cwd)
    return path.name or cwd


def detect_editor(env: Mapping[str, str], setting: str) -> str:
    if setting in ("cursor", "vscode"):
        return setting
    if env.get("CURSOR_WORKSPACE_LABEL") or env.get("CURSOR_SPAWNED_BY_EXTENSION_ID"):
        return "cursor"
    return "vscode"


def apply_event(rec: Record | None, event: dict, now: datetime, entry: str | None,
                editor: str) -> tuple[Record | None, bool, bool]:
    """Returns (new record or None = delete, page needs rebuild, notification due).

    "Page needs rebuild" is true when the state or the open tool changes (the page
    carries data-open/data-last, which the still rule reads).
    """
    name = event.get("hook_event_name")
    session, cwd = event.get("session_id"), event.get("cwd")
    if not isinstance(name, str) or name not in HANDLED or not isinstance(session, str) or not session \
            or not isinstance(cwd, str) or not cwd:
        return rec, False, False
    if name == "SessionEnd":
        return None, rec is not None, False

    tool_name = event.get("tool_name")
    tool_name = tool_name if isinstance(tool_name, str) and tool_name else None
    stamp = now.isoformat()

    if rec is None or name == "SessionStart":
        base = Record(session_id=session, cwd=cwd, project=_project(cwd), state="idle",
                      since=stamp, last_event=stamp, tool=None, open_tool=None,
                      open_since=None, entry=entry, editor=editor, notified_at=None)
        old_state, old_open = (rec.state, rec.open_tool) if rec else (None, None)
    else:
        base = replace(rec, cwd=cwd, project=_project(cwd), last_event=stamp,
                       entry=entry if entry is not None else rec.entry, editor=editor)
        old_state, old_open = rec.state, rec.open_tool

    state, tool = base.state, base.tool
    open_tool, open_since, notified_at = base.open_tool, base.open_since, base.notified_at
    notify = False
    if name == "SessionStart":
        state, open_tool, open_since = "idle", None, None
    elif name == "UserPromptSubmit":
        state, open_tool, open_since = "working", None, None
    elif name == "PreToolUse":
        tool = tool_name or tool
        if tool_name == "AskUserQuestion":
            state, open_tool, open_since = "question", None, None
        else:
            state, open_tool, open_since = "working", tool_name, stamp
    elif name == "PermissionRequest":
        state, tool = "permission", tool_name or tool
        last = _parse_time(notified_at) if notified_at else None
        if last is None or now - last >= NOTIFY_THROTTLE:
            notify, notified_at = True, stamp
    elif name in ("PostToolUse", "PostToolUseFailure"):
        state, open_tool, open_since = "working", None, None
    elif name == "Stop":
        state, open_tool, open_since = "idle", None, None

    since = base.since if state == base.state and rec is not None else stamp
    new = replace(base, state=state, since=since, tool=tool, open_tool=open_tool,
                  open_since=open_since, notified_at=notified_at)
    changed = new.state != old_state or new.open_tool != old_open
    return new, changed, notify


def chats_dir(home: Path) -> Path:
    return home / ".claude" / "software-factory" / "chats"


def safe_id(session_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", session_id)


def load_all(directory: Path, now: datetime) -> list[Record]:
    result: list[Record] = []
    try:
        files = sorted(directory.glob("*.json"))
    except OSError:
        return result
    for path in files:
        try:
            rec = Record.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        if rec is None:
            continue
        last = _parse_time(rec.last_event)
        if last is not None and now - last > ORPHAN_AFTER:
            try:
                path.unlink()
            except OSError:
                pass
            continue
        result.append(rec)
    return result


def save(directory: Path, rec: Record) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rec.to_dict(), f)
        os.replace(tmp, directory / f"{safe_id(rec.session_id)}.json")
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def remove(directory: Path, session_id: str) -> None:
    try:
        (directory / f"{safe_id(session_id)}.json").unlink()
    except FileNotFoundError:
        pass


def _load_one(directory: Path, session_id: str) -> Record | None:
    try:
        return Record.from_dict(json.loads(
            (directory / f"{safe_id(session_id)}.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def _log_error(directory: Path, event, tool, exc: BaseException) -> None:
    try:
        log = directory / "errors.log"
        line = f"{datetime.now(timezone.utc).isoformat()} {event} {tool} {type(exc).__name__}"
        try:
            lines = log.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        lines = (lines + [line])[-LOG_LINES:]
        directory.mkdir(parents=True, exist_ok=True)
        log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception:
        pass


def _rebuild_page(directory: Path, now: datetime, cfg) -> None:
    """Rewrites chats/index.html from the state files."""
    from chat_page import write_page

    # A concurrent chat may save a newer record while this page is being built; its own
    # rebuild can then be overwritten by this older page. One extra pass, never a loop.
    for _ in range(2):
        started = time.time() - REBUILD_MTIME_SLACK
        write_page(directory, load_all(directory, now), now, cfg.chats.silent_minutes)
        try:
            newer = any(p.stat().st_mtime >= started for p in directory.glob("*.json"))
        except OSError:
            newer = False
        if not newer:
            break


def _open_page(path: Path) -> None:
    """Opens the page in the default browser; failures are ignored (path is printed)."""
    if os.environ.get("SF_CHATS_NO_OPEN"):
        return
    platform = os.environ.get("SF_CHATS_PLATFORM") or sys.platform
    try:
        if platform == "darwin":
            subprocess.run(["open", str(path)], check=False, timeout=10)
        elif platform == "linux":
            subprocess.run(["xdg-open", str(path)], check=False, timeout=10,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
    except (OSError, AttributeError, subprocess.SubprocessError):
        pass


def _html() -> int:
    """User command: builds the overview page, opens it, prints its path."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from sf_config import load_config

        cfg = load_config()
        now = _now()
        directory = chats_dir(Path.home())
        _rebuild_page(directory, now, cfg)
    except Exception as exc:
        print(f"chat_state: cannot write the page: {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 1
    page = directory / "index.html"
    _open_page(page)
    print(page)
    return 0


def _send_notification(rec: Record) -> None:
    """Shows a desktop notification: project and tool name only."""
    from chat_notify import send

    platform = os.environ.get("SF_CHATS_PLATFORM") or sys.platform
    send(platform, "Claude-Chats",
         f"{rec.project}: wartet auf Freigabe ({rec.tool or '?'})")


def _now() -> datetime:
    forced = os.environ.get("SF_CHATS_NOW")
    if forced:
        parsed = _parse_time(forced)
        if parsed is not None:
            return parsed
    return datetime.now(timezone.utc).astimezone()


def main(argv: list[str]) -> int:
    if argv == ["--html"]:
        return _html()
    directory, event_name, tool = None, None, None
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from sf_config import load_config

        cfg = load_config()
        if not cfg.chats.enabled:
            return 0
        directory = chats_dir(Path.home())
        event = json.load(sys.stdin)
        if not isinstance(event, dict):
            return 0
        event_name, tool = event.get("hook_event_name"), event.get("tool_name")
        if not isinstance(event_name, str):
            event_name = None
        session = event.get("session_id")
        now = _now()
        entry = os.environ.get("CLAUDE_CODE_ENTRYPOINT") or None
        editor = detect_editor(os.environ, cfg.chats.editor)

        rec = _load_one(directory, session) if isinstance(session, str) and session else None
        new, changed, notify = apply_event(rec, event, now, entry, editor)
        if new is None:
            if event_name == "SessionEnd" and isinstance(session, str) and session:
                remove(directory, session)
        elif new is not rec:
            save(directory, new)
        if changed:
            _rebuild_page(directory, now, cfg)
        if notify and new is not None and cfg.chats.notify \
                and not os.environ.get("SF_CHATS_NO_NOTIFY"):
            _send_notification(new)
    except Exception as exc:
        if directory is not None:
            _log_error(directory, event_name, tool if isinstance(tool, str) else None, exc)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
