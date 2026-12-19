"""Append-only event log: one JSON line per event, one write per line.

Readers keep a byte offset per project in markers/<reader>.json.
"""
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

MAX_LINE = 4000  # bytes; one O_APPEND write per line puts every line at the end of the file, the limit keeps lines small
ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
COMMIT_RE = re.compile(r"^[0-9a-f]{7,40}$")
LOCAL_STATES = ("ok", "failed")
STATES = ("running", "waiting", "blocked", "done")
LEVELS = ("approval", "decision", "info", "warning")

SOURCES = ("cli", "watcher", "page")
APPROVAL_SOURCES = (*SOURCES, "chat")  # chat: a Claude session records the human's own words
IMAGE_NAME_RE = re.compile(r"^(0[1-9]|1[0-2])\.png$")
SHORT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")  # wave-plan short as used in keys and argv; never starts with "-"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PRIORITIES = ("high", "normal", "low")
REVIEW_STATUSES = ("accepted", "remarks")
DECISIONS = ("approved", "rejected")
FOLLOW_UP_ON = ("done", "blocked")
FOLLOW_UP_WHO = ("supervisor", "human")
NUDGE_CASES = ("hung", "undelivered")
LINK_MAX = 500
CAPTION_MAX = 120
TOMORROW_LINES = 6
TOMORROW_LINE_MAX = 200

# kind -> (required fields, optional fields); time/project/strand/kind are common
SCHEMA: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "report": (("state", "text"), ("progress", "branch", "waiting_for", "source")),
    "start": (("topic", "text"), ("wave", "order", "model")),
    "question": (("id", "question", "background", "recommendation"), ()),
    "answer": (("question_id", "text"), ("source",)),
    "task": (("id", "title", "why"), ("priority", "link", "link_text")),
    "task_done": (("id",), ("source",)),
    "notice": (("level", "title", "text"), ()),
    "dismiss": (("notice_time", "notice_title"), ("by", "source")),
    "stall": (("session", "minutes"), ()),
    "local_request": (("id", "step", "branch", "commit"), ("note",)),
    "local_result": (("request_id", "state", "text"), ()),
    "delivered": (("seq",), ()),
    "project_added": ((), ()),
    "project_removed": ((), ()),
    "review_request": (("round", "title", "images"), ()),
    "review": (("round", "status"), ("source", "remarks")),
    "approval_request": (("short", "text"), ()),
    "approval": (("short", "decision"), ("source", "text", "by")),
    "ignored": (("target", "reason"), ("source",)),
    "follow_up": (("id", "on", "step", "who"), ()),
    "follow_up_due": (("follow_up_id",), ()),
    "nudge": (("case", "text"), ("delivered",)),
    "undelivered": (("seq",), ()),
    "note": (("text",), ("to", "id", "source")),
    "reply": (("note_id", "text"), ()),
    "quota": (("text",), ()),
    "tomorrow": (("lines",), ()),
}
COMMON_FIELDS = ("kind", "strand", "time", "project", "host", "picked_at")  # host, picked_at: optional on every kind
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
ID_FIELDS = ("id", "question_id", "request_id", "follow_up_id", "note_id")


def valid_id(value) -> bool:
    return isinstance(value, str) and bool(ID_RE.fullmatch(value))


def events_file(state_dir: Path, project: str) -> Path:
    if not valid_id(project):
        raise ValueError(f"invalid project id: {project!r}")
    return Path(state_dir) / "events" / f"{project}.jsonl"


def _validate(project: str, event: dict) -> None:
    kind = event.get("kind")
    if kind not in SCHEMA:
        raise ValueError(f"unknown event kind: {kind!r}")
    if not valid_id(project):
        raise ValueError(f"invalid project id: {project!r}")
    if not valid_id(event.get("strand")):
        raise ValueError(f"invalid strand id: {event.get('strand')!r}")
    required, optional = SCHEMA[kind]
    for name in required:
        if name not in event:
            raise ValueError(f"event kind {kind!r} needs field {name!r}")
    extra = set(event) - set(required) - set(optional) - set(COMMON_FIELDS)
    if extra:
        raise ValueError(f"unexpected fields for {kind!r}: {', '.join(sorted(extra))}")
    if "host" in event and not valid_id(event["host"]):
        raise ValueError(f"invalid host: {event['host']!r}")
    if "picked_at" in event and not (isinstance(event["picked_at"], str) and TIME_RE.fullmatch(event["picked_at"])):
        raise ValueError(f"invalid picked_at: {event['picked_at']!r}")
    for name in ID_FIELDS:
        if name in event and not valid_id(event[name]):
            raise ValueError(f"invalid id in field {name!r}: {event[name]!r}")
    if kind == "task_done" and not valid_id(event["id"]):
        raise ValueError("invalid task id")
    if kind == "report" and event["state"] not in STATES:
        raise ValueError(f"invalid state: {event['state']!r}")
    if kind == "notice" and event["level"] not in LEVELS:
        raise ValueError(f"invalid level: {event['level']!r}")
    if kind == "dismiss":
        for name in ("notice_time", "notice_title"):
            if not (isinstance(event[name], str) and event[name]):
                raise ValueError(f"{name} must be a non-empty string")
        if "by" in event and not (isinstance(event["by"], str) and event["by"]):
            raise ValueError("by must be a non-empty string")
    if kind == "local_request":
        if not valid_id(event["step"]):
            raise ValueError(f"invalid step: {event['step']!r}")
        if not (isinstance(event["branch"], str) and BRANCH_RE.fullmatch(event["branch"])):
            raise ValueError(f"invalid branch: {event['branch']!r}")
        if not (isinstance(event["commit"], str) and COMMIT_RE.fullmatch(event["commit"])):
            raise ValueError(f"invalid commit: {event['commit']!r}")
    if kind == "local_result" and event["state"] not in LOCAL_STATES:
        raise ValueError(f"invalid local state: {event['state']!r}")
    _validate_new_kinds(kind, event)
    progress = event.get("progress")
    if progress is not None and (
        not isinstance(progress, int) or isinstance(progress, bool) or not 0 <= progress <= 100
    ):
        raise ValueError("progress must be an integer from 0 to 100")


def _text(event: dict, name: str) -> None:
    value = event[name]
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty string")


def _round(event: dict) -> None:
    value = event["round"]
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError("round must be an integer from 1")


def _short(event: dict) -> None:
    if not (isinstance(event["short"], str) and SHORT_RE.fullmatch(event["short"])):
        raise ValueError(f"invalid short: {event['short']!r}")


def _validate_images(images) -> None:
    if not isinstance(images, list) or not 1 <= len(images) <= 12:
        raise ValueError("images must be a list of 1 to 12 entries")
    for image in images:
        if not isinstance(image, dict) or set(image) != {"name", "caption", "sha256"}:
            raise ValueError("each image needs exactly name, caption and sha256")
        if not (isinstance(image["name"], str) and IMAGE_NAME_RE.fullmatch(image["name"])):
            raise ValueError(f"invalid image name: {image['name']!r}")
        if not (isinstance(image["caption"], str) and len(image["caption"]) <= CAPTION_MAX):
            raise ValueError(f"image caption must be a string of at most {CAPTION_MAX} characters")
        if not (isinstance(image["sha256"], str) and SHA256_RE.fullmatch(image["sha256"])):
            raise ValueError("image sha256 must be 64 lowercase hex digits")


def _validate_link(link) -> None:
    if not (isinstance(link, str) and link.startswith("https://") and len(link) <= LINK_MAX
            and not any(c.isspace() for c in link)):
        raise ValueError(f"link must start with https://, have no whitespace and be at most {LINK_MAX} characters")


def _validate_new_kinds(kind: str, event: dict) -> None:
    if "source" in event and kind != "report" and event["source"] not in (
            APPROVAL_SOURCES if kind in ("approval", "ignored") else SOURCES):
        raise ValueError(f"invalid source: {event['source']!r}")
    if kind == "start":
        order = event.get("order")
        if "order" in event and not (isinstance(order, int) and not isinstance(order, bool) and order >= 1):
            raise ValueError("order must be an integer from 1")
        if "model" in event:
            _text(event, "model")
    elif kind == "task":
        if "priority" in event and event["priority"] not in PRIORITIES:
            raise ValueError(f"invalid priority: {event['priority']!r}")
        if "link" in event:
            _validate_link(event["link"])
        if "link_text" in event:
            _text(event, "link_text")
    elif kind == "review_request":
        _round(event)
        _text(event, "title")
        _validate_images(event["images"])
    elif kind == "review":
        _round(event)
        if event["status"] not in REVIEW_STATUSES:
            raise ValueError(f"invalid review status: {event['status']!r}")
        if "remarks" in event and not isinstance(event["remarks"], bool):
            raise ValueError("remarks must be true or false")
    elif kind == "approval_request":
        _short(event)
        _text(event, "text")
    elif kind == "approval":
        _short(event)
        if event["decision"] not in DECISIONS:
            raise ValueError(f"invalid decision: {event['decision']!r}")
        for name in ("text", "by"):
            if name in event and not isinstance(event[name], str):
                raise ValueError(f"{name} must be a string")
    elif kind == "ignored":
        _text(event, "target")
        _text(event, "reason")
    elif kind == "follow_up":
        if event["on"] not in FOLLOW_UP_ON:
            raise ValueError(f"invalid follow-up trigger: {event['on']!r}")
        step = event["step"]
        if not (isinstance(step, str) and step.strip() and len(step) <= 200
                and not any(c in step for c in "\r\n\x00") and step.isprintable()):
            raise ValueError("step must be a single line of text, at most 200 characters")
        if event["who"] not in FOLLOW_UP_WHO:
            raise ValueError(f"invalid follow-up target: {event['who']!r}")
    elif kind == "nudge":
        if event["case"] not in NUDGE_CASES:
            raise ValueError(f"invalid nudge case: {event['case']!r}")
        _text(event, "text")
        if "delivered" in event and not isinstance(event["delivered"], bool):
            raise ValueError("delivered must be true or false")
    elif kind == "undelivered":
        seq = event["seq"]
        if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
            raise ValueError("seq must be an integer from 1")
    elif kind == "note":
        _text(event, "text")
        if "to" in event and event["to"] != "supervisor":
            raise ValueError(f"invalid note target: {event['to']!r}")
    elif kind == "reply":
        _text(event, "text")
    elif kind == "quota":
        if not isinstance(event["text"], str):
            raise ValueError("text must be a string (empty clears)")
    elif kind == "tomorrow":
        lines = event["lines"]
        if not isinstance(lines, list) or len(lines) > TOMORROW_LINES or not all(
                isinstance(x, str) and len(x) <= TOMORROW_LINE_MAX for x in lines):
            raise ValueError(f"lines must be a list of at most {TOMORROW_LINES} strings of at most "
                             f"{TOMORROW_LINE_MAX} characters")


def append(state_dir: Path, project: str, event: dict, now: datetime | None = None) -> dict:
    """Validate and append one event; returns the stored event (with time and project)."""
    _validate(project, event)
    now = now or datetime.now(timezone.utc)
    stored = {**event, "time": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "project": project}
    _write_line(state_dir, project, stored)
    return stored


def _write_line(state_dir: Path, project: str, stored: dict) -> None:
    raw = (json.dumps(stored, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    if len(raw) > MAX_LINE:
        raise ValueError(f"event too long ({len(raw)} bytes, at most {MAX_LINE}); shorten the text")
    target = events_file(state_dir, project)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        if os.write(fd, raw) != len(raw):
            raise OSError("event written only partially")
    finally:
        os.close(fd)


def append_picked(state_dir: Path, project: str, event: dict, host: str, now: datetime) -> dict:
    """Append an event picked up from another server: its `time` stays, `host` and `picked_at` are added and
    `project` is the local project name (the other server may call it differently).
    Raises ValueError if the event is invalid or the line exceeds MAX_LINE after adding host and picked_at
    (callers skip the event and log it)."""
    if not (isinstance(event.get("time"), str) and TIME_RE.fullmatch(event["time"])):
        raise ValueError(f"invalid time: {event.get('time')!r}")
    stored = {**event, "project": project, "host": host,
              "picked_at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    _validate(project, stored)
    _write_line(state_dir, project, stored)
    return stored


def event_hash(event: dict) -> str:
    """12 hex digits identifying an event independent of where it is stored (ignores host and picked_at)."""
    plain = {k: v for k, v in event.items() if k not in ("host", "picked_at")}
    return hashlib.sha1(json.dumps(plain, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]


def read(state_dir: Path, project: str, offset: int = 0) -> tuple[list[dict], int]:
    """Complete lines from a byte offset; returns (events, new offset)."""
    target = events_file(state_dir, project)
    try:
        with open(target, "rb") as f:
            f.seek(offset)
            data = f.read()
    except FileNotFoundError:
        return [], offset
    end = data.rfind(b"\n")
    if end < 0:
        return [], offset
    out = []
    for line in data[: end + 1].splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue  # skip a corrupt line, never crash
        if isinstance(item, dict):
            out.append(item)
    return out, offset + end + 1


def _marker_path(state_dir: Path, reader: str) -> Path:
    if not valid_id(reader):
        raise ValueError(f"invalid reader name: {reader!r}")
    return Path(state_dir) / "markers" / f"{reader}.json"


def load_marker(state_dir: Path, reader: str) -> dict[str, int]:
    try:
        data = json.loads(_marker_path(state_dir, reader).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, int) and not isinstance(v, bool) and v >= 0}


def save_marker(state_dir: Path, reader: str, offsets: dict[str, int]) -> None:
    target = _marker_path(state_dir, reader)
    save_json(target, offsets)


def load_json(path: Path) -> dict:
    """A JSON object from `path`; {} if missing, unreadable or not an object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_json(path: Path, data: dict) -> None:
    """Atomic write (temp file, then replace); creates the folder."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def open_questions(events: list[dict]) -> dict[str, dict]:
    """Questions without an answer, by question id."""
    asked: dict[str, dict] = {}
    for e in events:
        if e.get("kind") == "question" and isinstance(e.get("id"), str):
            asked[e["id"]] = e
        elif e.get("kind") == "answer":
            qid = e.get("question_id")
            if isinstance(qid, str):
                asked.pop(qid, None)
    return asked


def open_local(events: list[dict]) -> dict[str, dict]:
    """Local step requests without a result, by request id, in file order."""
    pending: dict[str, dict] = {}
    for e in events:
        if e.get("kind") == "local_request" and isinstance(e.get("id"), str):
            pending[e["id"]] = e
        elif e.get("kind") == "local_result":
            rid = e.get("request_id")
            if isinstance(rid, str):
                pending.pop(rid, None)
    return pending


def next_local_id(events: list[dict], strand: str) -> str:
    """Next request id for a strand: <strand>-l<n>, n = 1 + its earlier local requests."""
    n = sum(1 for e in events if e.get("kind") == "local_request" and e.get("strand") == strand)
    return f"{strand}-l{n + 1}"
