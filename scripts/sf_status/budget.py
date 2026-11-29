"""Daily cost budget: one warning notice per project and UTC day when the day's cost passes the budget."""
from datetime import datetime, timezone
from pathlib import Path

from . import events
from .projects import SYSTEM_STRAND, Project, _log

TITLE = "cost budget exceeded"


def check(state_dir: Path, items: list[Project], usage: dict | None, now: datetime) -> None:
    """Never raises; without usage nothing happens."""
    try:
        _check(Path(state_dir), items, usage, now)
    except Exception as e:  # a budget problem must not stop the run
        _log(Path(state_dir), f"budget check failed: {type(e).__name__}: {' '.join(str(e).split())}")


def _check(state_dir: Path, items: list[Project], usage: dict | None, now: datetime) -> None:
    if not isinstance(usage, dict):
        return
    by_project = usage.get("by_project") if isinstance(usage.get("by_project"), dict) else {}
    day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    path = state_dir / "markers" / "budget.json"
    marker = {k: v for k, v in events.load_json(path).items() if isinstance(v, str)}
    changed = False
    for p in items:
        spent = (by_project.get(p.name) or {}).get("usd")
        if p.budget_usd_day is None or not isinstance(spent, (int, float)) or isinstance(spent, bool):
            continue
        if spent <= p.budget_usd_day or marker.get(p.name) == day:
            continue
        events.append(state_dir, p.name, {
            "kind": "notice", "strand": SYSTEM_STRAND, "level": "warning", "title": TITLE,
            "text": f"{p.name}: ${spent:.2f} spent today, budget ${p.budget_usd_day:.2f} per day."}, now)
        marker[p.name] = day  # the marker follows the event
        events.save_json(path, marker)
        changed = True
    if changed:
        events.save_json(path, marker)
