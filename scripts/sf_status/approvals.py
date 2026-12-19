"""Approvals of wave-plan rows: the supervisor asks, the human grants or rejects.

A grant writes `yes (<by>, <UTC date>, <source>)`, from a chat followed by the human's words, into the
approval cell of the row and commits that file locally (see plan_edit). A rejection changes nothing in the plan; it is an event that wakes the supervisor.
"""
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import events, plan_edit, plan_push, start_files
from .projects import SYSTEM_STRAND, Project
from .wave_plan import WaveRow, parse_wave_plan, set_cell

QUOTE_MAX = 200  # characters of a chat quote in the plan; the event keeps the whole text
WOKEN_MINUTES = 10  # until then a grant may still wait for the next run to wake the supervisor


def _rows(project: Project) -> tuple[bytes, list[WaveRow]]:
    """(plan bytes, rows); OSError if the plan cannot be read."""
    original = (Path(project.folder) / project.wave_plan).read_bytes()
    return original, parse_wave_plan(original.decode("utf-8", errors="replace"))


def _about(evs: list[dict], short: str, kind: str) -> list[tuple[int, dict]]:
    return [(i, e) for i, e in enumerate(evs) if e.get("kind") == kind and e.get("short") == short]


def open_approvals(project: Project, evs: list[dict], state_dir: Path) -> list[dict]:
    """Rows asked for (cell `requested` or an approval_request event), not approved, not rejected since.

    `start_file`: "" when the strand could start, else why not (see start_files.problem); such a row is shown
    but not offered for approval."""
    try:
        rows = _rows(project)[1]
    except OSError:
        return []
    out = []
    for row in rows:
        if row.approved:
            continue
        requests = _about(evs, row.short, "approval_request")
        if not (row.requested or requests):
            continue
        at, latest = requests[-1] if requests else (-1, {})
        if any(i > at and e.get("decision") == "rejected" for i, e in _about(evs, row.short, "approval")):
            continue
        out.append({"project": project.name, "short": row.short, "strand": latest.get("strand", ""),
                    "why": latest.get("text", ""), "since": latest.get("time", ""),
                    "start_file": start_files.problem(state_dir, project.name, row.short)})
    return out


def _row(project: Project, short: str) -> tuple[bytes, WaveRow]:
    if not events.SHORT_RE.fullmatch(short):
        raise ValueError(f"invalid short: {short!r}")
    try:
        original, rows = _rows(project)
    except OSError as e:
        raise ValueError(f"cannot read {project.wave_plan}: {e.strerror}") from e
    row = next((r for r in rows if r.short == short), None)
    if row is None:
        raise ValueError(f"no wave plan row {short!r} in project {project.name!r}")
    return original, row


def request(state_dir: Path, project: Project, short: str, text: str, strand: str, now: datetime) -> dict:
    _, row = _row(project, short)
    if row.approved:
        raise ValueError(f"row {short!r} is already approved")
    lacking = start_files.problem(state_dir, project.name, short)
    if lacking:
        file = start_files.path(state_dir, project.name, short)
        raise ValueError(f"start file {file} does not exist; write it first, then ask" if lacking == "missing"
                         else f"start file {file} has no line '**Model:** haiku|sonnet|opus'; add it first, then ask")
    return events.append(Path(state_dir), project.name,
                         {"kind": "approval_request", "strand": strand, "short": short, "text": text}, now)


def _quote(text: str) -> str:
    """The human's words as one table cell: no pipe, no line break, no inner double quote."""
    words = " ".join(text.split()).replace("|", "/").replace('"', "'")
    return words if len(words) <= QUOTE_MAX else words[:QUOTE_MAX] + "\u2026"


def grant(state_dir: Path, project: Project, short: str, by: str, source: str, now: datetime,
          text: str | None = None) -> str | None:
    """None on success; "already approved" (ignored); "error: <reason>" when nothing could be written."""
    plan_push.pull(project)
    try:
        original, row = _row(project, short)
    except ValueError as e:
        return f"error: {e}"
    if row.approved:
        return "already approved"
    value = f"yes ({by}, {now.astimezone(timezone.utc).date().isoformat()}, {source})"
    if source == "chat" and text:
        value += f' - "{_quote(text)}"'
    try:
        new_text = _set(original.decode("utf-8", errors="replace"), short, value)
    except ValueError as e:
        return f"error: {e}"
    reason = plan_edit.write_and_commit(project, new_text, original, f"chore(planning): approve {short}")
    if reason is not None:
        return f"error: {reason}"
    event = {"kind": "approval", "strand": SYSTEM_STRAND, "short": short, "decision": "approved", "by": by}
    if text:
        event["text"] = text
    if source != "cli":
        event["source"] = source
    events.append(Path(state_dir), project.name, event, now)
    return None


def _set(text: str, short: str, value: str) -> str:
    new = set_cell(text, short, "approval", value)
    if new is None:
        raise ValueError("wave plan has no approval column for this row")
    return new


def reject(state_dir: Path, project: Project, short: str, text: str, by: str, source: str,
           now: datetime) -> str | None:
    """None on success; "not open" when a request existed but is decided (ignored).

    ValueError when the row does not exist or was never requested (nothing existed to decide)."""
    _, row = _row(project, short)
    evs = events.read(Path(state_dir), project.name)[0]
    if not (row.requested or _about(evs, short, "approval_request") or _about(evs, short, "approval")):
        raise ValueError(f"approval of row {short!r} was never requested")
    if not any(a["short"] == short for a in open_approvals(project, evs, state_dir)):
        return "not open"
    event = {"kind": "approval", "strand": SYSTEM_STRAND, "short": short, "decision": "rejected",
             "text": text, "by": by}
    if source != "cli":
        event["source"] = source
    events.append(Path(state_dir), project.name, event, now)
    return None


def started(evs: list[dict], short: str) -> dict | None:
    """The latest start of the strand of this row (launched, or reporting by itself), None if there is none.

    Only events after the last recorded approval count: a short may have been used before. A row approved by hand
    in the plan has no such event; then every start counts."""
    strand = short.lower()
    granted = [i for i, e in _about(evs, short, "approval") if e.get("decision") == "approved"]
    return next((e for e in reversed(evs[granted[-1] + 1:] if granted else evs) if e.get("kind") in ("start", "report") and e.get("strand") == strand), None)


def outcome(state_dir: Path, project: Project, evs: list[dict], decision: dict, now: datetime,
            supervisor_on: bool = True) -> dict:
    """What became of a decided row: {"result": started|waiting|rejected, "reason": code, "detail": text}.

    The codes are fixed words; the page turns them into sentences."""
    short = str(decision.get("short", ""))

    def made(result: str, reason: str = "", detail: str = "") -> dict:
        return {"result": result, "reason": reason, "detail": detail}

    if decision.get("decision") == "rejected":
        return made("rejected")
    if started(evs, short) is not None:
        return made("started")
    if not (project.supervisor and supervisor_on):
        return made("waiting", "supervisor-off")
    base = Path(state_dir)
    if (base / "supervisor" / "pause").exists():
        return made("waiting", "supervisor-paused")
    triggers = events.load_json(base / "supervisor" / "triggers.json")
    trigger = f"approved:{short.lower()}"

    def listed(key: str) -> bool:
        items = triggers.get(key)
        return any(isinstance(i, dict) and i.get("id") == trigger for i in (items if isinstance(items, list) else []))

    if listed("parked") and not listed("open"):
        return made("waiting", "parked")
    asked = [q for q in events.open_questions(evs).values() if q.get("strand") == "supervisor"
             and re.search(rf"(?<![\w-]){re.escape(short)}(?![\w-])", f"{q.get('question')} {q.get('background')}")]
    if asked:
        return made("waiting", "question", str(asked[-1].get("id", "")))
    if start_files.problem(base, project.name, short):
        return made("waiting", "start-file")
    for name, reason in (("brake.json", "memory"), ("slots.json", "slot")):
        if events.load_json(base / "markers" / name).get(f"{project.name}/{short.lower()}") is True:
            return made("waiting", reason)
    if listed("open"):
        return made("waiting", "woken")
    try:
        row = next((r for r in _rows(project)[1] if r.short == short), None)
    except OSError:
        row = None
    if row is None:
        return made("waiting", "no-row")
    if row.starts_when.lower() not in ("", "now", "immediately", "sofort"):
        return made("waiting", "condition", row.starts_when)
    fresh = (now - timedelta(minutes=WOKEN_MINUTES)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return made("waiting", "woken" if str(decision.get("time", "")) >= fresh else "checked")
