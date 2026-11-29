"""Approvals of wave-plan rows: the supervisor asks, the human grants or rejects.

A grant writes `yes (<by>, <UTC date>, <source>)` into the approval cell of the row and commits that
file locally (see plan_edit). A rejection changes nothing in the plan; it is an event that wakes the supervisor.
"""
from datetime import datetime, timezone
from pathlib import Path

from . import events, plan_edit
from .projects import SYSTEM_STRAND, Project
from .wave_plan import WaveRow, parse_wave_plan, set_cell


def _rows(project: Project) -> tuple[bytes, list[WaveRow]]:
    """(plan bytes, rows); OSError if the plan cannot be read."""
    original = (Path(project.folder) / project.wave_plan).read_bytes()
    return original, parse_wave_plan(original.decode("utf-8", errors="replace"))


def _about(evs: list[dict], short: str, kind: str) -> list[tuple[int, dict]]:
    return [(i, e) for i, e in enumerate(evs) if e.get("kind") == kind and e.get("short") == short]


def open_approvals(project: Project, evs: list[dict]) -> list[dict]:
    """Rows asked for (cell `requested` or an approval_request event), not approved, not rejected since."""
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
                    "why": latest.get("text", ""), "since": latest.get("time", "")})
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
    return events.append(Path(state_dir), project.name,
                         {"kind": "approval_request", "strand": strand, "short": short, "text": text}, now)


def grant(state_dir: Path, project: Project, short: str, by: str, source: str, now: datetime) -> str | None:
    """None on success; "already approved" (ignored); "error: <reason>" when nothing could be written."""
    try:
        original, row = _row(project, short)
    except ValueError as e:
        return f"error: {e}"
    if row.approved:
        return "already approved"
    value = f"yes ({by}, {now.astimezone(timezone.utc).date().isoformat()}, {source})"
    try:
        new_text = _set(original.decode("utf-8", errors="replace"), short, value)
    except ValueError as e:
        return f"error: {e}"
    reason = plan_edit.write_and_commit(project, new_text, original, f"chore(planning): approve {short}")
    if reason is not None:
        return f"error: {reason}"
    event = {"kind": "approval", "strand": SYSTEM_STRAND, "short": short, "decision": "approved", "by": by}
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
    if not any(a["short"] == short for a in open_approvals(project, evs)):
        return "not open"
    event = {"kind": "approval", "strand": SYSTEM_STRAND, "short": short, "decision": "rejected",
             "text": text, "by": by}
    if source != "cli":
        event["source"] = source
    events.append(Path(state_dir), project.name, event, now)
    return None
