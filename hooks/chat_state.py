#!/usr/bin/env python3
"""Hook: keeps one small state file per running Claude chat (for the chat overview).

Registered for SessionStart, UserPromptSubmit, PreToolUse, PermissionRequest,
PostToolUse, PostToolUseFailure, Stop, StopFailure and SessionEnd. Reads the event
from stdin, updates ~/.claude/software-factory/chats/<safe_id>.json and does nothing when
`chats.enabled` is false (see sf_config). Only the event, tool name, cwd, project
name, times, entry point, editor and the kind of an API error are stored, never
prompts, commands or messages. With `chats.questions` the last answer is read to
tell a question from a finished chat (see chat_closing); its text is never stored.
The hook never writes to stdout or stderr and always ends with exit 0;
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
QUESTION_AFTER = timedelta(days=7)  # open questions and failures, when they are repeated
NOTIFY_THROTTLE = timedelta(seconds=30)
LOG_LINES = 200
# File mtimes can lag the wall clock (coarse clocks); a false positive costs one rebuild.
REBUILD_MTIME_SLACK = 2.0
STATES = ("working", "permission", "question", "idle", "failed")
HANDLED = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest",
           "PostToolUse", "PostToolUseFailure", "Stop", "StopFailure", "SessionEnd")
TOOL_EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
# Finished background work and helper agents wake a chat with a prompt that nobody typed.
AUTO_PROMPTS = ("<task-notification>", "<agent-message", "Another Claude session sent a message")
# `error` of StopFailure -> cause shown to the user; anything else is OTHER_CAUSE.
CAUSES = {"authentication_failed": "Anmeldung", "oauth_org_not_allowed": "Anmeldung",
          "cloud_credential_error": "Anmeldung", "rate_limit": "Limit",
          "billing_error": "Abrechnung", "account_on_hold": "Abrechnung",
          "server_error": "Serverfehler"}
OTHER_CAUSE = "Fehler"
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
    cause: str | None = None             # kind of API error, only in state "failed"
    background_since: str | None = None  # answer finished, background work still runs
    asked_at: str | None = None          # question already notified since the last input
    failed_at: str | None = None         # failure already notified since the last input
    covered: str | None = None           # "question"/"failed" behind a helper agent's permission
    turn_since: str | None = None        # idle, but the user has a next step (DU BIST DRAN)

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @staticmethod
    def from_dict(d) -> "Record | None":
        if not isinstance(d, dict):
            return None
        try:
            required = ("session_id", "cwd", "project", "state", "since", "last_event", "editor")
            optional = ("tool", "open_tool", "open_since", "entry", "notified_at",
                        "cause", "background_since", "asked_at", "failed_at", "covered",
                        "turn_since")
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
                editor: str, questions: bool = False) -> tuple[Record | None, bool, bool]:
    """Returns (new record or None = delete, page needs rebuild, notification due).

    "Page needs rebuild" is true when something the page shows changes: the state, the
    open tool (the page carries data-open/data-last, which the still rule reads),
    background work or the cause of a failure.
    `questions` is the setting chats.questions; without it StopFailure is ignored.
    """
    name = event.get("hook_event_name")
    session, cwd = event.get("session_id"), event.get("cwd")
    if not isinstance(name, str) or name not in HANDLED or not isinstance(session, str) or not session \
            or not isinstance(cwd, str) or not cwd:
        return rec, False, False
    if name == "SessionEnd":
        return None, rec is not None, False

    from_agent = bool(event.get("agent_id"))
    if name == "StopFailure" and (not questions or from_agent):
        return rec, False, False

    tool_name = event.get("tool_name")
    tool_name = tool_name if isinstance(tool_name, str) and tool_name else None
    stamp = now.isoformat()

    if questions and rec is not None:
        compacted = name == "SessionStart" and event.get("source") == "compact"
        # A helper agent that goes on working does not answer an open question.
        agent_tool = from_agent and name in TOOL_EVENTS
        # Nor does a tool that ran beside the choice dialog and ends while it is open.
        beside = (name in ("PostToolUse", "PostToolUseFailure") and rec.state == "question"
                  and rec.tool == "AskUserQuestion" and event.get("tool_name") != rec.tool)
        if compacted or beside or (agent_tool and (rec.state in ("question", "failed")
                                                or (rec.state == "idle" and rec.turn_since))):
            return replace(rec, last_event=stamp), False, False
        if agent_tool and rec.state == "permission" and (rec.covered in ("question", "failed")
                                                         or rec.turn_since):
            return replace(rec, state=rec.covered or "idle", covered=None, since=stamp,
                           last_event=stamp), True, False

    if rec is None or name == "SessionStart":
        base = Record(session_id=session, cwd=cwd, project=_project(cwd), state="idle",
                      since=stamp, last_event=stamp, tool=None, open_tool=None,
                      open_since=None, entry=entry, editor=editor, notified_at=None)
    else:
        base = replace(rec, cwd=cwd, project=_project(cwd), last_event=stamp,
                       entry=entry if entry is not None else rec.entry, editor=editor)

    state, tool = base.state, base.tool
    open_tool, open_since, notified_at = base.open_tool, base.open_since, base.notified_at
    asked_at, failed_at = base.asked_at, base.failed_at
    background_since = base.background_since if from_agent else None
    turn_since = base.turn_since if from_agent else None
    cause = covered = None
    asks_user = tool_name == "AskUserQuestion"
    if not from_agent and name in ("PreToolUse", "Stop") and state == "question" \
            and tool == "AskUserQuestion":
        asked_at = None  # the dialog was declined (no PostToolUse): the user has reacted
    notify = asked = failed = False
    if name == "SessionStart":
        state, open_tool, open_since = "idle", None, None
    elif name == "UserPromptSubmit":
        state, open_tool, open_since = "working", None, None
        if not str(event.get("prompt") or "").lstrip().startswith(AUTO_PROMPTS):
            asked_at = failed_at = None
    elif name == "PreToolUse":
        tool = tool_name or tool
        if asks_user:
            state, open_tool, open_since, asked = "question", None, None, True
        else:
            state, open_tool, open_since = "working", tool_name, stamp
    elif name == "PermissionRequest" and questions and asks_user:
        # The choice dialog raises this event too: still one question, not a permission.
        state, tool, open_tool, open_since, asked = "question", tool_name, None, None, True
    elif name == "PermissionRequest":
        if questions and from_agent:
            covered = state if state in ("question", "failed") else base.covered
            cause = base.cause if covered else None
        state, tool = "permission", tool_name or tool
        last = _parse_time(notified_at) if notified_at else None
        if last is None or now - last >= NOTIFY_THROTTLE:
            notify, notified_at = True, stamp
    elif name in ("PostToolUse", "PostToolUseFailure"):
        state, open_tool, open_since = "working", None, None
        if asks_user:
            asked_at = None
    elif name == "Stop":
        state, open_tool, open_since = "idle", None, None
        if questions:
            from chat_closing import closing_state

            closing = closing_state(event.get("last_assistant_message"))
            if closing == "question":
                state, asked = "question", True
            elif closing == "turn":
                turn_since = stamp
            elif event.get("background_tasks"):
                state, background_since = "working", stamp
    elif name == "StopFailure":
        error = event.get("error")
        state, open_tool, open_since, failed = "failed", None, None, True
        cause = CAUSES.get(error, OTHER_CAUSE) if isinstance(error, str) else OTHER_CAUSE

    # Once per input of the user, and never for runs without a human (claude -p, SDK).
    if questions and not (base.entry or "").startswith("sdk-"):
        if asked and asked_at is None:
            notify, asked_at = True, stamp
        if failed and failed_at is None:
            notify, failed_at = True, stamp

    since = base.since if state == base.state and rec is not None else stamp
    new = replace(base, state=state, since=since, tool=tool, open_tool=open_tool,
                  open_since=open_since, notified_at=notified_at, cause=cause,
                  background_since=background_since, asked_at=asked_at, failed_at=failed_at,
                  covered=covered, turn_since=turn_since)
    return new, rec is None or _shown(new) != _shown(rec), notify


def _shown(rec: Record) -> tuple:
    return (rec.state, rec.open_tool, rec.cause, rec.background_since is not None,
            rec.turn_since is not None)


def notification_text(rec: Record) -> str:
    """Project and kind only, never content."""
    if rec.state == "question":
        return f"{rec.project}: Frage an dich"
    if rec.state == "failed":
        return f"{rec.project}: abgebrochen ({rec.cause or OTHER_CAUSE})"
    return f"{rec.project}: wartet auf Freigabe ({rec.tool or '?'})"


def chats_dir(home: Path) -> Path:
    return home / ".claude" / "software-factory" / "chats"


def safe_id(session_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", session_id)


def load_all(directory: Path, now: datetime, keep_questions: bool = False) -> list[Record]:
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
        waiting = rec.covered or rec.state  # a permission can cover an open question
        limit = (QUESTION_AFTER if keep_questions and waiting in ("question", "failed")
                 else ORPHAN_AFTER)
        if last is not None and now - last > limit:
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

    reminds = cfg.chats.questions and (cfg.alerts.mac_repeat or cfg.alerts.phone)
    extra = {"repeat": True} if reminds else {}
    # A concurrent chat may save a newer record while this page is being built; its own
    # rebuild can then be overwritten by this older page. One extra pass, never a loop.
    for _ in range(2):
        started = time.time() - REBUILD_MTIME_SLACK
        write_page(directory, load_all(directory, now, bool(reminds)), now, cfg.chats.silent_minutes,
                   cfg.chats.questions, **extra)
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
    """Shows a desktop notification: project and kind only."""
    from chat_notify import send

    platform = os.environ.get("SF_CHATS_PLATFORM") or sys.platform
    send(platform, "Claude-Chats", notification_text(rec))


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
        # "cwd" follows every cd of the chat; the project is the folder it was started in.
        project_dir = os.environ.get("CLAUDE_PROJECT_DIR")
        if project_dir and event.get("cwd"):
            event["cwd"] = project_dir
        entry = os.environ.get("CLAUDE_CODE_ENTRYPOINT") or None
        editor = detect_editor(os.environ, cfg.chats.editor)

        rec = _load_one(directory, session) if isinstance(session, str) and session else None
        new, changed, notify = apply_event(rec, event, now, entry, editor,
                                          cfg.chats.questions)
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
