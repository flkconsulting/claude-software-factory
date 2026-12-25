"""The only place that starts `claude`: argv, instruction texts, data block, marker stripping."""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

ARTIFACT = "mcp__claude-artifacts__"
PROMPTS = Path(__file__).resolve().parent / "prompts"

ALLOWED = {
    "write": ("db_list", "db_get", "db_write", "upload_asset"),
    "write_files": ("db_list", "db_write_files"),
    "upload": ("upload_asset",),
    "read": ("db_list", "db_get"),
    "init": ("publish_files", "declare_capabilities", "read_declaration", "db_list"),
    "verify": ("db_list", "db_get", "read_declaration"),
    "info": ("get_artifact",),
    "update": ("list_files", "publish_files"),
}
# Writing modes run under "auto": db_write, upload_asset and declare_capabilities are refused under dontAsk
# and default without a human (2.1.318); the earlier page has written under auto for weeks. Reading stays
# dontAsk: only the --allowedTools entries run, every other call is a permission denial.
PERMISSION_MODE = {"write": "auto", "write_files": "auto", "upload": "auto", "init": "auto", "update": "auto", "read": "dontAsk",
                   "verify": "dontAsk", "info": "dontAsk"}
# A file named in a Read rule: absolute, no rule syntax (comma, brackets, wildcards), no "..".
_READ_PATH = re.compile(r"^/[A-Za-z0-9._/@+-]+$")
MAX_TURNS = {"write": 6, "write_files": 6, "upload": 6, "read": 10, "init": 6, "verify": 4, "update": 6, "info": 3}
TIMEOUT = {"write": 120, "write_files": 120, "upload": 120, "read": 240, "init": 240, "verify": 120, "update": 240, "info": 120}

ALL_ARTIFACT_TOOLS = (
    "copy_asset", "copy_file", "create_from_type", "db_get", "db_list", "db_profiles", "db_query",
    "db_rules_get", "db_str_replace", "db_usage", "db_whoami", "db_write", "db_write_files", "declare_capabilities",
    "delete_artifact", "delete_asset", "describe_capabilities", "describe_type", "edit_version",
    "get_artifact", "guide", "list_artifacts", "list_assets", "list_files", "list_types", "pin_artifact",
    "publish_files", "publish_version", "read_artifact", "read_asset", "read_comments", "read_declaration",
    "read_file", "read_shared_artifact", "reply_comment", "reply_shared_comment", "resolve_comment", "unpin_artifact", "unwatch",
    "upload_asset", "watch")
# Every built-in tool the CLI has offered (2.1.318, some only once others are denied). dontAsk refuses
# any tool missing here too; the list removes them from the session as well.
OTHER_DENIED = ("Agent", "Bash", "CronCreate", "CronDelete", "CronList", "DesignSync", "Edit",
                "EnterWorktree", "ExitWorktree", "Glob", "Grep", "LS", "ListAgents", "Monitor",
                "NotebookEdit", "PushNotification", "Read", "RemoteTrigger", "ReportFindings",
                "ScheduleWakeup", "SendMessage", "Skill", "Task", "TaskStop", "TodoWrite", "ToolSearch",
                "WebFetch", "WebSearch", "Workflow", "Write")

_RESULT = {"enum": ["ok", "error"]}
_STR = {"type": "string"}
SCHEMA_WRITE = {"type": "object", "required": ["result", "written"],
                "properties": {"result": _RESULT, "written": {"type": "integer"}, "reason": _STR}}
SCHEMA_UPLOAD = {"type": "object", "required": ["result", "uploaded"],
                 "properties": {"result": _RESULT, "reason": _STR,
                                "uploaded": {"type": "array", "items": {
                                    "type": "object", "required": ["sha256", "opaque_id"],
                                    "properties": {"sha256": _STR, "opaque_id": _STR}}}}}
SCHEMA_READ = {"type": "object", "required": ["result", "entries"],
               "properties": {"result": _RESULT, "reason": _STR, "entries": {"type": "array", "items": {
                   "type": "object", "required": ["path", "updated_at", "fields"],
                   "properties": {"path": _STR, "updated_at": _STR, "fields": {"type": "object"}}}}}}
SCHEMA_INIT = {"type": "object", "required": ["result", "slug"],
               "properties": {"result": _RESULT, "slug": _STR, "reason": _STR}}
SCHEMA_UPDATE = {"type": "object", "required": ["result", "version"],
                 "properties": {"result": _RESULT, "version": _STR, "reason": _STR}}
SCHEMA_INFO = {"type": "object", "required": ["result", "title", "version", "read"],
               "properties": {"result": _RESULT, "title": _STR, "version": _STR, "read": _STR, "reason": _STR}}
SCHEMA_VERIFY = {"type": "object", "required": ["result", "has_db", "has_assets"],
                 "properties": {"result": _RESULT, "has_db": {"type": "boolean"},
                                "has_assets": {"type": "boolean"}, "reason": _STR}}


@dataclass
class Result:
    structured: dict | None
    denied: int
    limits: dict | None = None  # plan usage reported by the run (see parse_stream)
    writes: list | None = None  # entries of the write calls (see parse_writes); None: unknown
    listed: dict | None = None  # documents the run saw before it wrote


def read_rules(read_files) -> list[str]:
    """One Read rule per file (absolute path written as //path); anything else is refused."""
    rules = []
    for path in read_files:
        if not isinstance(path, str) or not _READ_PATH.fullmatch(path) or "/../" in path + "/":
            raise ValueError(f"unsafe file for a Read rule: {path!r}")
        rules.append(f"Read(/{path})")
    return rules


@contextlib.contextmanager
def staged(paths):
    """Copy files into a fresh private temp folder (0700) and yield (folder, copies); the folder is removed
    afterwards. The artifact tools attach no file under ~/.claude, whatever the Read rule (2.1.318), and
    the state dir lives there by default. Copies are numbered, so equal names of two rounds never clash."""
    folder = Path(tempfile.mkdtemp(prefix="sf-page-"))
    try:
        copies = []
        for i, src in enumerate(paths):
            dst = folder / f"{i}-{Path(src).name}"
            shutil.copyfile(src, dst)
            copies.append(str(dst))
        yield folder, copies
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def build_argv(mode: str, model: str, schema: dict, read_files=()) -> list[str]:
    """--allowedTools names the artifact tools of the mode plus one Read rule per file in read_files
    (upload_asset and publish_files attach only files the session may read). --disallowedTools removes
    every other tool (built-in and artifact); Read leaves it when files are named, since a deny rule
    beats every allow rule. No --tools: with any value the CLI does not start the artifact server (2.1.318)."""
    allowed = ALLOWED[mode]
    rules = read_rules(read_files)
    names = ",".join([ARTIFACT + n for n in allowed] + rules)
    other = tuple(n for n in OTHER_DENIED if not (rules and n == "Read"))
    denied = other + tuple(ARTIFACT + n for n in ALL_ARTIFACT_TOOLS if n not in allowed)
    return ["claude", "-p", "--model", model, "--output-format", "stream-json", "--verbose",
            "--permission-mode", PERMISSION_MODE[mode],
            "--json-schema", json.dumps(schema, sort_keys=True),
            "--max-turns", str(MAX_TURNS[mode]),
            "--allowedTools", names,
            "--disallowedTools", ",".join(denied)]


def strip_markers(x):
    if isinstance(x, str):
        while "<<<" in x or ">>>" in x:
            x = x.replace("<<<", "").replace(">>>", "")
        return x
    if isinstance(x, list):
        return [strip_markers(i) for i in x]
    if isinstance(x, dict):
        return {strip_markers(k): strip_markers(v) for k, v in x.items()}
    return x


def build_prompt(mode: str, slug: str, data: dict) -> str:
    text = (PROMPTS / f"{mode}.txt").read_text(encoding="utf-8").replace("__SLUG__", slug).rstrip()
    body = json.dumps(strip_markers(data), sort_keys=True, ensure_ascii=False)
    return f"{text}\n<<<DATEN\n{body}\nDATEN>>>\n"


def invoke(prompt: str, *, mode: str, model: str, schema: dict, cwd: Path, read_files=()) -> Result:
    """Start `claude -p` with the prompt on stdin. Any failure yields Result(None, denied)."""
    try:
        Path(cwd).mkdir(parents=True, exist_ok=True)
        r = subprocess.run(build_argv(mode, model, schema, read_files), input=prompt, capture_output=True, text=True,
                           timeout=TIMEOUT[mode], cwd=str(cwd),
                           env={**os.environ, "CLAUDE_CODE_ARTIFACT": "1"})
        d, limits = parse_stream(r.stdout)
        seen = parse_writes(r.stdout)
    except subprocess.TimeoutExpired as e:  # it may have written before it was cut off
        out = e.stdout.decode("utf-8", errors="replace") if isinstance(e.stdout, bytes) else e.stdout
        return Result(None, 0, None, *parse_writes(out))
    except (OSError, subprocess.SubprocessError, ValueError):
        return Result(None, 0)
    if not isinstance(d, dict):
        return Result(None, 0, limits, *seen)
    pd = d.get("permission_denials")
    denied = len(pd) if isinstance(pd, list) else 0
    so = d.get("structured_output")
    if r.returncode != 0 or d.get("is_error") or not isinstance(so, dict):
        return Result(None, denied, limits, *seen)
    return Result(so, denied, limits, *seen)


def _pct(window) -> float | None:
    u = window.get("utilization") if isinstance(window, dict) else None
    return round(u * 100, 1) if isinstance(u, (int, float)) and not isinstance(u, bool) else None


def parse_stream(stdout) -> tuple[dict | None, dict | None]:
    """(result line, plan usage) from stream-json output. Plan usage comes from `rate_limit_event` lines
    (rate_limit_info.unifiedWindows, utilization 0..1, resetsAt in epoch seconds), merged across lines; None when
    no window is given."""
    result, limits = None, {}
    for line in (stdout or "").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if d.get("type") == "result":
            result = d
        elif d.get("type") == "rate_limit_event":
            info = d.get("rate_limit_info")
            windows = info.get("unifiedWindows") if isinstance(info, dict) else None
            for key in ("five_hour", "seven_day"):
                pct = _pct(windows.get(key)) if isinstance(windows, dict) else None
                if pct is not None:
                    limits[f"{key}_pct"] = pct
                    end = windows[key].get("resetsAt")
                    if isinstance(end, (int, float)) and not isinstance(end, bool):
                        limits[f"{key}_resets_at"] = end
    return result, limits or None


def _blocks(stdout):
    for line in (stdout or "").splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        message = d.get("message") if isinstance(d, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        yield from (x for x in (content if isinstance(content, list) else []) if isinstance(x, dict))


def parse_writes(stdout) -> tuple[list[dict], dict[str, dict]]:
    """(entries sent by db_write / db_write_files, documents seen by db_list as {path: data}) from stream-json output.

    The model copies the data into the call by hand and reports "ok" even when it copied wrongly, so the call
    itself is the only evidence of what was written. Calls answered with an error are left out; a call without an
    answer (the run was cut off) stays in, it may have written."""
    calls: dict[str, list] = {}
    lists: dict[str, str] = {}
    listed: dict[str, dict] = {}
    for part in _blocks(stdout):
        kind, args = part.get("type"), part.get("input")
        if kind == "tool_use" and isinstance(args, dict):
            uid = str(part.get("id"))
            if part.get("name") == ARTIFACT + "db_list":
                lists[uid] = str(args.get("collection"))
            elif part.get("name") in (ARTIFACT + "db_write", ARTIFACT + "db_write_files"):
                entries = args.get("ops") or args.get("files")
                if isinstance(entries, str):
                    try:
                        entries = json.loads(entries)
                    except ValueError:
                        entries = None
                calls[uid] = [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []
        elif kind == "tool_result":
            uid = str(part.get("tool_use_id"))
            if part.get("is_error"):
                calls.pop(uid, None)
            elif uid in lists:
                content = part.get("content")
                texts = [content] if isinstance(content, str) else [
                    c.get("text") for c in content or [] if isinstance(c, dict)]
                for line in "\n".join(x for x in texts if isinstance(x, str)).splitlines():
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(d, dict) and isinstance(d.get("id"), str) and isinstance(d.get("data"), dict):
                        listed[f"{lists[uid]}/{d['id']}"] = d["data"]
    return [e for entries in calls.values() for e in entries], listed


def save_limits(state_dir: Path, limits: dict | None) -> None:
    """Plan usage of the last page run to <state-dir>/page/subscription.json, read by `machines`; never raises."""
    if not limits:
        return
    try:
        path = Path(state_dir) / "page" / "subscription.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **limits}
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001 - plan usage must never break a page run
        pass


def log_call(state_dir: Path, mode: str, ok: bool, reason: str, denied: int, ops: dict | None = None) -> None:
    """One JSON line per call to <state-dir>/page/calls.jsonl; never raises."""
    try:
        path = Path(state_dir) / "page" / "calls.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        line = {"time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": mode,
                "ok": bool(ok), "reason": str(reason)[:200], "denied": denied}
        if ops:
            line["ops"] = ops
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 - logging must never break a run
        pass
