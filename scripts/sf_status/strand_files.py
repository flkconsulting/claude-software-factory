"""One small JSON file per strand, shared by hooks, status line and collector.

Standard library only; imports nothing from sf_status (the hook loads this file
directly). Stores no content: only tool name, short target, times and counts.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

LANE_BLOCK_S = 180
LANE_BLOCKS = 20
RECENT_MAX = 5
HELPER_STALE_S = 1800
LOCK_WAIT_S = 1.0
TARGET_MAX = 60

TEST_RE = re.compile(
    r"\b(pytest|vitest|jest|npm (run )?test|pnpm test|yarn test|dotnet test|go test|cargo test|heavy-run\.sh)\b"
)
FILE_TOOLS = {"Edit": "e", "Write": "e", "MultiEdit": "e", "NotebookEdit": "e", "Read": "r"}
READ_TOOLS = {"Grep", "Glob", "WebFetch", "WebSearch"}
RANK = {"t": 4, "e": 3, "r": 2, "w": 1}


def files_dir(state_dir: Path, project: str) -> Path:
    return Path(state_dir) / "strands" / _safe(project)


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(name)) or "_"


def _short(value) -> str:
    return PurePosixPath(value).name[:TARGET_MAX] if isinstance(value, str) else ""


def classify(tool_name: str, tool_input: dict) -> tuple[str, str, str]:
    """Return (tool, target, lane_kind); never the command or any content."""
    tool = tool_name if isinstance(tool_name, str) else ""
    inp = tool_input if isinstance(tool_input, dict) else {}
    if tool == "Bash":
        cmd = inp.get("command")
        if isinstance(cmd, str) and TEST_RE.search(cmd):
            return tool, "Tests", "t"
        return tool, "", "e"
    if tool in FILE_TOOLS:
        return tool, _short(inp.get("file_path") or inp.get("notebook_path")), FILE_TOOLS[tool]
    if tool in READ_TOOLS:
        return tool, "", "r"
    if tool in ("Agent", "Task"):
        sub = inp.get("subagent_type")
        return tool, sub[:TARGET_MAX] if isinstance(sub, str) else "", "e"
    return tool[:TARGET_MAX], "", "e"


def block_start(now: datetime) -> str:
    start = int(now.timestamp()) // LANE_BLOCK_S * LANE_BLOCK_S
    return datetime.fromtimestamp(start, tz=timezone.utc).isoformat()


def _parse(value) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _new_record(now: datetime) -> dict:
    iso = now.isoformat()
    return {
        "v": 1, "state": "idle", "since": iso, "last": iso,
        "activity": None, "recent": [], "lane": {}, "helpers": {},
        "failure": None, "notified": {}, "gate": None, "session": None,
    }


def _set_state(rec: dict, state: str, iso: str) -> None:
    if rec.get("state") != state:
        rec["state"] = state
        rec["since"] = iso


def _lane_mark(rec: dict, kind: str, now: datetime) -> None:
    lane = rec.setdefault("lane", {})
    key = block_start(now)
    if RANK.get(kind, 0) > RANK.get(lane.get(key), 0):
        lane[key] = kind
    for old in sorted(lane)[:-LANE_BLOCKS]:
        del lane[old]


def apply(record: dict | None, payload: dict, now: datetime) -> dict:
    """Pure: return the new record after one hook event."""
    rec = json.loads(json.dumps(record)) if isinstance(record, dict) else _new_record(now)
    base = _new_record(now)
    for k, v in base.items():
        rec.setdefault(k, v)
    iso = now.isoformat()
    rec["last"] = iso
    sid = payload.get("session_id")
    session = rec.get("session")
    if isinstance(sid, str) and sid and (not isinstance(session, dict) or session.get("id") != sid):
        # a new session (relaunch, resume) of this strand: its start time bounds the reports the done gate looks at
        rec["session"] = {"id": sid[:TARGET_MAX], "start": iso}
        rec["gate"] = None
    event = payload.get("hook_event_name")
    agent_id = payload.get("agent_id")
    helpers = rec["helpers"]
    for hid in [h for h, v in helpers.items()
                if (t := _parse(v.get("last"))) is None or (now - t).total_seconds() > HELPER_STALE_S]:
        del helpers[hid]

    if event == "SubagentStart" and isinstance(agent_id, str):
        atype = payload.get("agent_type")
        helpers[agent_id] = {"type": atype[:TARGET_MAX] if isinstance(atype, str) else "",
                             "since": iso, "tools": 0, "last": iso}
    elif event == "SubagentStop" and isinstance(agent_id, str):
        helpers.pop(agent_id, None)
    elif event in ("PreToolUse", "PostToolUse") and isinstance(agent_id, str):
        h = helpers.get(agent_id)
        if h is not None:
            h["last"] = iso
            if event == "PreToolUse":
                h["tools"] += 1
    elif event == "PreToolUse":
        tool, target, kind = classify(payload.get("tool_name"), payload.get("tool_input"))
        act = {"tool": tool, "target": target, "time": iso}
        rec["activity"] = act
        rec["recent"] = ([dict(act)] + rec["recent"])[:RECENT_MAX]
        _lane_mark(rec, kind, now)
        rec["failure"] = None
        _set_state(rec, "working", iso)
    elif event == "PostToolUse":
        rec["failure"] = None
        _set_state(rec, "working", iso)
    elif event == "Notification":
        if payload.get("notification_type") == "permission_prompt":
            _lane_mark(rec, "w", now)
            _set_state(rec, "permission", iso)
    # Stop and StopFailure end the main agent's turn, not its helpers: a background helper keeps running and
    # leaves by SubagentStop or after HELPER_STALE_S without a tool call
    elif event == "Stop":
        _set_state(rec, "idle", iso)
    elif event == "StopFailure":
        err = payload.get("error")
        rec["failure"] = {"error": err[:TARGET_MAX] if isinstance(err, str) else "unknown", "time": iso}
        _set_state(rec, "failed", iso)
    return rec


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _atomic_write(path: Path, data: dict) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def update(state_dir: Path, project: str, strand: str, payload: dict, now: datetime) -> dict | None:
    import fcntl  # only the hook writes; readers (collector, cli) must import without it
    d = files_dir(state_dir, project)
    d.mkdir(parents=True, exist_ok=True)
    name = _safe(strand)
    with open(d / f"{name}.lock", "a") as lock:
        deadline = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    return None
                time.sleep(0.01)
        try:
            old = _read_json(d / f"{name}.json")
            rec = apply(old if isinstance(old, dict) else None, payload, now)
            _atomic_write(d / f"{name}.json", rec)
            return rec
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def modify(state_dir: Path, project: str, strand: str, change) -> bool:
    """Runs change(record) on the stored strand record under the lock and writes it back; False if not written."""
    import fcntl
    d = files_dir(state_dir, project)
    name = _safe(strand)
    with open(d / f"{name}.lock", "a") as lock:
        deadline = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.01)
        try:
            rec = _read_json(d / f"{name}.json")
            if not isinstance(rec, dict):
                return False
            change(rec)
            _atomic_write(d / f"{name}.json", rec)
            return True
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def mark_notified(state_dir: Path, project: str, strand: str, error: str, now: datetime) -> bool:
    """Sets notified[error] = now in the strand record under the same lock; False if not written."""
    def change(rec: dict) -> None:
        notified = rec.get("notified")
        if not isinstance(notified, dict):
            notified = rec["notified"] = {}
        notified[error] = now.isoformat()
    return modify(state_dir, project, strand, change)


def set_gate(state_dir: Path, project: str, strand: str, **fields) -> bool:
    """Merges fields into the record's gate dict (report_time, noticed) under the lock."""
    def change(rec: dict) -> None:
        gate = rec.get("gate")
        if not isinstance(gate, dict):
            gate = rec["gate"] = {}
        gate.update(fields)
    return modify(state_dir, project, strand, change)


def write_status(state_dir: Path, project: str, strand: str, status: dict, now: datetime) -> None:
    d = files_dir(state_dir, project)
    d.mkdir(parents=True, exist_ok=True)
    _atomic_write(d / f"{_safe(strand)}.status.json", status)


def load(state_dir: Path) -> dict[tuple[str, str], dict]:
    out: dict[tuple[str, str], dict] = {}
    root = Path(state_dir) / "strands"
    try:
        projects = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return out
    for pdir in projects:
        for f in sorted(pdir.glob("*.json")):
            if f.name.endswith(".status.json"):
                strand, is_status = f.name[: -len(".status.json")], True
            else:
                strand, is_status = f.name[: -len(".json")], False
            data = _read_json(f)
            if not isinstance(data, dict):
                continue
            rec = out.setdefault((pdir.name, strand), {})
            if is_status:
                rec["status"] = data
            else:
                status = rec.get("status")
                rec.update(data)
                if status is not None:
                    rec["status"] = status
    return out


def prune(state_dir: Path, live: set[tuple[str, str]], now: datetime, keep_s: int = 86400) -> None:
    root = Path(state_dir) / "strands"
    cutoff = now.timestamp() - keep_s
    try:
        projects = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return
    for pdir in projects:
        for f in pdir.iterdir():
            if f.name.startswith("."):
                continue
            strand = re.sub(r"(\.status)?\.(json|lock)$", "", f.name)
            if (pdir.name, strand) in live:
                continue
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass
