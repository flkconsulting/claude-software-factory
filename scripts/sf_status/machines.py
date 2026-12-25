"""Per-host view of memory, load and strands for the strand page (`machines.json`).

`local` measures this server (also sent in the export); `build` joins it with the parts picked up from the
workbenches. Only numbers, state names and short tool targets; no content."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from . import brake, effects, strand_files
from .config import ServerConfig
from .projects import Project

if TYPE_CHECKING:
    from .collect import StrandView
    from .pickup import Snapshot

STATUS_MAX_AGE_S = 600  # a status line older than this is not shown
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
SUBSCRIPTION_MAX_AGE = timedelta(hours=1)  # older plan usage is hidden, not shown as current


def _parse(value) -> datetime | None:
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _lane(rec: dict, now: datetime) -> str:
    lane = rec.get("lane") if isinstance(rec.get("lane"), dict) else {}
    out = []
    for i in range(strand_files.LANE_BLOCKS - 1, -1, -1):
        kind = lane.get(strand_files.block_start(now - timedelta(seconds=i * strand_files.LANE_BLOCK_S)))
        out.append(kind if kind in strand_files.RANK else "-")
    return "".join(out)


def _helpers(rec: dict, now: datetime) -> list[dict]:
    raw = rec.get("helpers") if isinstance(rec.get("helpers"), dict) else {}
    out = []
    for h in raw.values():
        if not isinstance(h, dict):
            continue
        last = _parse(h.get("last"))
        if last is None or (now - last).total_seconds() > strand_files.HELPER_STALE_S:
            continue
        out.append({"type": h.get("type", ""), "since": h.get("since"), "tools": h.get("tools", 0)})
    return sorted(out, key=lambda h: str(h["since"]))


def helper_count(files: dict, project: str, strand: str, now: datetime) -> int | None:
    """Running helper agents of a strand according to its strand file (stale entries not counted);
    None (unknown) when the strand has no strand file, e.g. the strand view switch is off."""
    rec = files.get((strand_files._safe(project), strand_files._safe(strand)))
    if not isinstance(rec, dict) or "helpers" not in rec:
        return None
    return len(_helpers(rec, now))


def _status(rec: dict, now: datetime) -> dict | None:
    st = rec.get("status")
    t = _parse(st.get("time")) if isinstance(st, dict) else None
    if t is None or (now - t).total_seconds() > STATUS_MAX_AGE_S:
        return None
    return st


def _strand_row(project: str, strand: str, rec: dict, usage, now: datetime) -> dict:
    st = _status(rec, now) or {}
    return {
        "project": project, "strand": strand,
        "state": rec.get("state"), "since": rec.get("since"), "last": rec.get("last"),
        "activity": rec.get("activity"),
        "recent": rec.get("recent") if isinstance(rec.get("recent"), list) else [],
        "lane": _lane(rec, now),
        "rss_gb": round(usage[0], 2) if usage else None,
        "cpu_pct": usage[1] if usage else None,
        "context_pct": _num(st.get("context_pct")), "cost_usd": _num(st.get("cost_usd")),
        "helpers": _helpers(rec, now),
    }


def local(cfg: ServerConfig, projects: list[Project], state_dir: Path,
          sessions: list[tuple[str, str]], now: datetime) -> dict:
    from . import collect  # collect imports this module
    mem = brake.parse_meminfo(effects.read_meminfo())
    files = strand_files.load(state_dir)
    rows = []
    for name, (project, strand) in sorted(collect.strand_sessions(projects, sessions).items()):
        if strand is None or strand == collect.SUPERVISOR_STRAND:
            continue
        rec = files.get((strand_files._safe(project), strand_files._safe(strand))) or {}
        rows.append(_strand_row(project, strand, rec, effects.session_usage(name), now))
    return {"mem_total_gb": round(mem.total_gb, 1) if mem else None,
            "mem_used_gb": round(mem.total_gb - mem.available_gb, 1) if mem else None,
            "cpu_pct": effects.cpu_load_pct(), "strands": rows}


def _host(name: str, role: str, part, views: "dict[str, StrandView]") -> dict:
    part = part if isinstance(part, dict) else {}
    rows = []
    for r in part.get("strands") if isinstance(part.get("strands"), list) else []:
        if not isinstance(r, dict):
            continue
        view = views.get(f"{r.get('project')}/{r.get('strand')}")
        rows.append({**r, "branch": view.branch if view is not None else None})
    used = _num(part.get("mem_used_gb"))
    rss = sum(_num(r.get("rss_gb")) or 0 for r in rows)
    return {"name": name, "role": role, "mem_total_gb": _num(part.get("mem_total_gb")), "mem_used_gb": used,
            "cpu_pct": _num(part.get("cpu_pct")),
            "other_gb": None if used is None else round(max(0.0, used - rss), 1), "strands": rows}


def _page_usage(state_dir: Path) -> dict | None:
    """Plan usage the last page run reported (page/claude.save_limits)."""
    try:
        data = json.loads((Path(state_dir) / "page" / "subscription.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _window_end(value, now: datetime) -> str | None:
    """End of a limit window (epoch seconds) as ISO time; None when missing, unusable or already over."""
    try:
        end = datetime.fromtimestamp(_num(value), timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return end.strftime(TIME_FORMAT) if end > now else None


def _subscription(files: dict, now: datetime, page_usage: dict | None = None) -> dict | None:
    """Newest plan usage from a strand's status line or from the last page run."""
    newest = None
    for st in [rec.get("status") for rec in files.values()] + [page_usage]:
        t = _parse(st.get("time")) if isinstance(st, dict) else None
        if t is not None and (newest is None or t > newest[0]):
            newest = (t, st)
    if newest is None or now - newest[0] > SUBSCRIPTION_MAX_AGE:
        return None
    t, st = newest
    return {"five_hour_pct": _num(st.get("five_hour_pct")), "seven_day_pct": _num(st.get("seven_day_pct")),
            "five_hour_resets_at": _window_end(st.get("five_hour_resets_at"), now),
            "seven_day_resets_at": _window_end(st.get("seven_day_resets_at"), now),
            "time": t.astimezone(timezone.utc).strftime(TIME_FORMAT)}


def build(cfg: ServerConfig, projects: list[Project], state_dir: Path, local_part: dict,
          snaps: "dict[str, Snapshot]", strands: "dict[str, StrandView]", now: datetime) -> dict:
    hosts = [_host(cfg.name, "main", local_part, strands)]
    for wb in cfg.workbenches:
        snap = snaps.get(wb.name)
        hosts.append(_host(wb.name, "workbench", snap.machine if snap is not None and snap.ok else None, strands))
    return {"v": 1, "time": now.astimezone(timezone.utc).strftime(TIME_FORMAT), "hosts": hosts,
            "subscription": _subscription(strand_files.load(state_dir), now, _page_usage(state_dir))}
