#!/usr/bin/env python3
"""UserPromptSubmit hook: warns when the session's context load gets large.

Load = input + cache-read + cache-creation tokens of the last transcript line
that carries usage data. Each threshold is reported once per session; when the
load falls below it again (e.g. after /compact) it is reported anew. In block
mode the first prompt after threshold 2 is held back once; threshold 1 is
always a notice only. While helper agents run, threshold 1 stays silent until
they are done, and threshold 2 is a notice that names them: their results
belong in the handover. A hook never ends with a traceback: any failure is
silent, exit 0.
"""
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

TAIL_BYTES = 3_000_000
USAGE_KEYS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")

HANDOVER = (
    "Write a handover (current state, open points, where the next session "
    "starts), then suggest starting a new session. Suggest /compact (with a "
    "note on what to keep) only when you are in the middle of one task that "
    "cannot be cut cleanly, e.g. a running debugging session: it shrinks the "
    "history far less than a new session does."
)

# A session that broke off leaves helpers without an end in the transcript.
SILENT_SECONDS = 30 * 60
TASK_ID = re.compile(r"<task-id>([^<]+)</task-id>")
MARKS = ("isAsync", "resumedAgentId", "task_id", "<task-notification>")


def _texts(value) -> list:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [b["text"] for b in value if isinstance(b, dict) and isinstance(b.get("text"), str)]
    return []


def _notification(entry: dict) -> list:
    """Texts through which Claude Code itself reports an end; quotes elsewhere do not count."""
    kind = entry.get("type")
    if kind == "queue-operation":
        return _texts(entry.get("content"))
    if kind == "attachment":
        attachment = entry.get("attachment")
        if isinstance(attachment, dict) and attachment.get("type") == "queued_command":
            return _texts(attachment.get("prompt"))
    if kind == "user":
        origin, message = entry.get("origin"), entry.get("message")
        if isinstance(origin, dict) and origin.get("kind") == "task-notification" and isinstance(message, dict):
            return _texts(message.get("content"))
    return []


def _ended(texts: list) -> list:
    return [i for t in texts if t.lstrip().startswith("<task-notification>") for i in TASK_ID.findall(t)]


def _seconds(stamp) -> float:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return 0.0


def running_helpers(path: str, prompt=None, now=None) -> list:
    """Descriptions of the background helper agents that have not ended yet."""
    names, live = {}, {}
    with open(path, encoding="utf-8", errors="ignore") as f:
        for line in f:
            if not any(mark in line for mark in MARKS):
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            result = entry.get("toolUseResult")
            if isinstance(result, dict):
                agent = result.get("agentId") if result.get("isAsync") is True else result.get("resumedAgentId")
                if isinstance(agent, str):
                    if isinstance(result.get("description"), str):
                        names[agent] = result["description"]
                    live[agent] = _seconds(entry.get("timestamp"))
                elif isinstance(result.get("task_id"), str):
                    live.pop(result["task_id"], None)
            for agent in _ended(_notification(entry)):
                live.pop(agent, None)
    for agent in _ended(_texts(prompt)):
        live.pop(agent, None)

    now = time.time() if now is None else now
    logs = Path(path).with_suffix("") / "subagents"
    running = []
    for agent, seen in live.items():
        try:
            seen = max(seen, (logs / f"agent-{agent}.jsonl").stat().st_mtime)
        except (OSError, ValueError):
            pass
        if now - seen < SILENT_SECONDS:
            running.append(names.get(agent, agent))
    return running


def waiting_text(helpers: list) -> str:
    one = len(helpers) == 1
    return (
        f"{len(helpers)} helper agent{'' if one else 's'} still running: {'; '.join(helpers)}. "
        "Write no handover and give no start sentence for a new session yet; "
        "tell the user in one line that the switch comes once the helper "
        "agents are done, and start no new ones. When all have finished and "
        f"their results are checked in: {HANDOVER}"
    )


def last_load(path: str) -> int:
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - TAIL_BYTES))
        lines = f.read().decode("utf-8", errors="ignore").splitlines()
    for line in reversed(lines):
        if '"usage"' not in line:
            continue
        try:
            usage = (json.loads(line).get("message") or {}).get("usage") or {}
        except Exception:
            continue
        if isinstance(usage, dict) and usage:
            return sum(
                v for v in (usage.get(k) for k in USAGE_KEYS)
                if type(v) is int and v > 0
            )
    return 0


def main() -> int:
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from sf_config import load_config

        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            return 0
        path = data.get("transcript_path")
        if not isinstance(path, str) or not path or not os.path.isfile(path):
            return 0
        cfg = load_config()
        load = last_load(path)
        stage = 2 if load >= cfg.thresholds[1] else 1 if load >= cfg.thresholds[0] else 0

        session = data.get("session_id")
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", session) if isinstance(session, str) and session else "unknown"
        marker = cfg.state_dir / f"context-load-{safe_id}.txt"
        try:
            reported = int(marker.read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            reported = 0
        if stage < reported:
            # The load fell (e.g. after /compact, same session id): re-arm
            # the thresholds above the current stage.
            try:
                if stage == 0:
                    marker.unlink()
                else:
                    marker.write_text(str(stage), encoding="utf-8")
            except OSError:
                pass
            return 0
        if stage == reported:
            return 0

        helpers = running_helpers(path, data.get("prompt"))
        if helpers and stage == 1:
            # Not marked as reported: the notice comes with the first prompt
            # after the last helper has ended.
            return 0

        try:
            cfg.state_dir.mkdir(parents=True, exist_ok=True)
            marker.write_text(str(stage), encoding="utf-8")
            written = True
        except OSError:
            written = False

        if stage == 2 and cfg.mode == "block" and written and not helpers:
            print(json.dumps({
                "decision": "block",
                "reason": (
                    f"Context load is about {load} tokens (threshold 2): every "
                    f"step re-reads that history. {HANDOVER} Send your prompt "
                    "again to continue in this session anyway."
                ),
            }))
            return 0
        text = (
            f"Context load: every step of this session now re-reads about "
            f"{load} tokens of history (threshold {stage}). "
            f"{waiting_text(helpers) if helpers else HANDOVER}"
        )
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": text}}))
        return 0
    except Exception:
        return 0


if __name__ == "__main__":
    sys.exit(main())
