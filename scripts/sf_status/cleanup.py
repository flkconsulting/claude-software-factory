"""Automatic cleanup at the end of a collect run: docker stacks of finished strands and old ryuk containers.

Only two kinds of container are ever removed: a compose stack whose project is `<project>-<short>` (or starts
with `<project>-<short>-`) of a strand whose last report is done/blocked, and testcontainers/ryuk containers
older than RYUK_HOURS. A stack belongs to the strand with the longest matching name; everything else stays.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import effects, events
from .collect import FINISHED
from .config import ServerConfig, find_workbench
from .projects import SYSTEM_STRAND, Project, _log

RYUK_HOURS = 2
RYUK_IMAGE = "testcontainers/ryuk"


def _owner(compose: str, names: dict[str, str]) -> str | None:
    """Key of `names` (full stack names `<project>-<short>`) that owns the compose project: longest match."""
    hits = [k for k in names if compose == k or compose.startswith(k + "-")]
    return max(hits, key=len) if hits else None


def _is_ryuk(image: str) -> bool:
    """testcontainers/ryuk with or without registry prefix and tag; look-alikes (ryuk-tools/x) are not."""
    first = image.split("/", 1)[0]
    if "/" in image and ("." in first or ":" in first or first == "localhost"):
        image = image.split("/", 1)[1]
    return image == RYUK_IMAGE or image.startswith((RYUK_IMAGE + ":", RYUK_IMAGE + "@"))


def _older_than(created: str, now: datetime, hours: int) -> bool:
    try:
        made = datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return now - made > timedelta(hours=hours)


def plan(containers: list[dict], project: str, strands: dict[str, str], now: datetime,
         foreign: dict[str, str] | None = None) -> list[dict]:
    """The containers to remove. `strands` = {short: last report state or "running"} of this project;
    `foreign` = stack names `<project>-<short>` of other projects, which compete for the longest match."""
    names = {f"{project}-{short}": state for short, state in strands.items()}
    competing = dict(foreign or {})
    for key, state in names.items():  # same stack name in two projects: stays unless both are finished
        other = competing.get(key)
        competing[key] = state if other is None or other in FINISHED else other
    remove = []
    for cont in containers:
        if _is_ryuk(str(cont.get("image") or "")):
            if _older_than(str(cont.get("created") or ""), now, RYUK_HOURS):
                remove.append(cont)
            continue
        compose = cont.get("project") or ""
        owner = _owner(compose, competing) if compose else None
        if owner is not None and owner in names and competing[owner] in FINISHED:
            remove.append(cont)
    return remove


def strand_states(state_dir: Path, project: str) -> dict[str, str]:
    """{short: state of the last report; "running" if the last event of the strand is a start or a follow-up delivery
    after its done/blocked report} of a project."""
    states: dict[str, str] = {}
    for e in events.read(state_dir, project)[0]:  # file order: the last start or report of a strand counts
        strand = e.get("strand")
        if not isinstance(strand, str):
            continue
        if e.get("kind") == "start":  # a finished short name may be started again
            states[strand] = "running"
        elif e.get("kind") == "report":
            states[strand] = str(e.get("state") or "running")
        elif e.get("kind") == "delivered" and states.get(strand) in FINISHED:
            # a follow-up reopens a finished strand; its own `IN PROGRESS` report line writes no event
            states[strand] = "running"
    states.pop(SYSTEM_STRAND, None)
    return states


def _clean_host(state_dir: Path, now: datetime, host_name: str, wb, scope: list[str],
                all_states: dict[str, dict[str, str]]) -> None:
    containers = effects.docker_ps(wb)
    if containers is None:
        return
    chosen: dict[str, str] = {}  # container id -> project that asked for it
    for project in scope:
        foreign = {f"{p}-{s}": st for p, states in all_states.items() if p != project for s, st in states.items()}
        for cont in plan(containers, project, all_states[project], now, foreign):
            chosen.setdefault(cont["id"], project)
    if not chosen:
        return
    if not effects.docker_rm(list(chosen), wb):
        _log(state_dir, f"cleanup {host_name}: docker rm failed for {len(chosen)} containers")
        return
    events.append(state_dir, next(iter(chosen.values())), {
        "kind": "notice", "strand": SYSTEM_STRAND, "level": "info", "title": f"cleaned {len(chosen)} containers on {host_name}",
        "text": f"Removed {len(chosen)} containers of finished strands or old ryuk on {host_name}."}, now)


def run(cfg: ServerConfig, projects: list[Project], state_dir: Path, now: datetime, remote: dict) -> None:
    """Clean this server and every workbench whose export was read in this run. Never raises."""
    try:
        all_states = {p.name: strand_states(state_dir, p.name) for p in projects}
        targets = [(cfg.name, None, [p.name for p in projects])]
        for host, snap in sorted(remote.items()):
            wb = find_workbench(cfg, host)
            if wb is not None and snap.ok and wb.project in all_states:
                targets.append((host, wb, [wb.project]))
    except Exception as e:
        _log(state_dir, f"cleanup: {type(e).__name__}: {e}")
        return
    for host_name, wb, scope in targets:
        try:
            _clean_host(state_dir, now, host_name, wb, scope, all_states)
        except Exception as e:
            _log(state_dir, f"cleanup {host_name}: {type(e).__name__}: {e}")
