"""Pick up events, stall signals, reports and memory from the workbenches (second servers) once per collect run.

The workbench is only read (`sf-status export` over ssh); it never writes to this server. Events are written
before the marker that remembers the offset, and duplicates (crash between the two, a reset after the event
file there was truncated) are suppressed by the hash of the original event.
"""
import hashlib
import json
import os
import shlex
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import brake, effects, events, export, review
from .collect import GONE_TITLE, STALL_TITLE
from .config import ServerConfig, Workbench
from .projects import SYSTEM_STRAND, Project, _log

TIMEOUT_S = 60
RECENT_MAX = 200
FAILS_UNTIL_DOWN = 2
_KEYS = ("version", "now", "project", "offset", "reset", "events", "reports", "sessions", "signals", "mem")


@dataclass(frozen=True)
class Snapshot:
    host: str
    ok: bool = False  # a valid export of the same version was read and its events were written
    reachable: bool = False  # the host answered with a valid export (version may differ)
    sessions: list[tuple[str, str]] = field(default_factory=list)
    signals: dict[str, dict] = field(default_factory=dict)
    reports: dict[str, str] = field(default_factory=dict)  # full text by short name
    mem: brake.Mem | None = None
    machine: dict | None = None  # machines.local of the workbench; None for an older export
    version_ok: bool = True
    fails: int = 0  # consecutive failed pickups; "unreachable" (flag, notice) needs FAILS_UNTIL_DOWN of them
    down: bool = False


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_time(text) -> datetime | None:
    try:
        return datetime.strptime(text, export.TIME_FORMAT).replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _parse(result) -> dict | None:
    """The export object if `result` (the ssh result) is a complete, well-typed answer; else None."""
    if result is None or result[0] != 0:
        return None
    try:
        data = json.loads(result[1])
    except ValueError:
        return None
    if not isinstance(data, dict) or any(k not in data for k in _KEYS):
        return None
    mem = data["mem"]
    ok = (isinstance(data["version"], str) and _parse_time(data["now"]) is not None
          and isinstance(data["project"], str) and _is_int(data["offset"]) and data["offset"] >= 0
          and isinstance(data["reset"], bool)
          and isinstance(data["events"], list) and all(isinstance(e, dict) for e in data["events"])
          and isinstance(data["reports"], dict)
          and all(isinstance(k, str) and isinstance(v, str) for k, v in data["reports"].items())
          and isinstance(data["sessions"], list)
          and all(isinstance(s, dict) and isinstance(s.get("name"), str) and isinstance(s.get("path"), str)
                  for s in data["sessions"])
          and isinstance(data["signals"], dict)
          and all(isinstance(k, str) and isinstance(v, dict) for k, v in data["signals"].items())
          and (mem is None or (isinstance(mem, dict) and _is_int(mem.get("total_kb"))
                               and _is_int(mem.get("available_kb")))))
    return data if ok else None


def _signals(raw: dict, remote_now: datetime) -> dict[str, dict]:
    """Signals as sent, plus `age_s`: seconds since the last transcript message by the clock of the workbench."""
    out: dict[str, dict] = {}
    for name, sig in raw.items():
        last = _parse_time(sig.get("last_message"))
        out[name] = {**sig, "age_s": max(0, int((remote_now - last).total_seconds())) if last else None}
    return out


def _notice(state_dir: Path, project: str, level: str, title: str, text: str, now: datetime) -> None:
    events.append(state_dir, project, {"kind": "notice", "strand": SYSTEM_STRAND, "level": level,
                                       "title": title, "text": text}, now)


def _known_hashes(state_dir: Path, project: str, host: str, remote_project: str, recent: list) -> set[str]:
    """Hashes of events already stored from `host` (the stored events carry the local project name)."""
    known = {h for h in recent if isinstance(h, str)}
    for e in events.read(state_dir, project)[0]:
        if e.get("host") == host:
            known.add(events.event_hash({**e, "project": remote_project}))
    return known


def _write_events(state_dir: Path, project: str, host: str, data: dict, recent: list, now: datetime) -> list[str]:
    """Write the new events of an export; returns the updated hash list (newest last, at most RECENT_MAX)."""
    got = data["events"]
    hashes = list(recent)
    if not got:
        return hashes[-RECENT_MAX:]
    known = _known_hashes(state_dir, project, host, data["project"], recent)
    for e in got:
        h = events.event_hash(e)  # of the original, before append_picked rewrites the project
        if h in known:
            continue
        if e.get("kind") == "stall" or (e.get("kind") == "notice"
                                        and str(e.get("title", "")).endswith((STALL_TITLE, GONE_TITLE))):
            hashes.append(h)  # this server measures the strands there itself: one report per stall, not two
            continue
        if e.get("kind") == "local_result":  # this server records results and closes the request there itself
            hashes.append(h)
            continue
        try:
            events.append_picked(state_dir, project, e, host, now)
        except ValueError as err:
            _log(state_dir, f"pickup {host}: event skipped: {' '.join(str(err).split())[:200]}")
            continue
        hashes.append(h)
    return hashes[-RECENT_MAX:]


def _pull_images(wb: Workbench, project: str, state_dir: Path) -> None:
    """Fetch the images of open review rounds asked for on the workbench: the event names them, the files stay there.
    A failed copy is tried again by the next run; only a PNG with the hash of the event is kept."""
    remote_dir = None
    for e in events.read(state_dir, project)[0]:
        if e.get("kind") != "review_request" or e.get("host") != wb.name or not events.valid_id(e.get("strand")):
            continue
        folder = review.round_dir(state_dir, project, e["strand"], e["round"])
        if not any(r["strand"] == e["strand"] and r["round"] == e["round"]
                   for r in review.open_reviews(events.read(state_dir, project)[0])):
            continue
        for image in e["images"]:
            name = image.get("name")
            if not (isinstance(name, str) and events.IMAGE_NAME_RE.fullmatch(name)) or (folder / name).exists():
                continue
            remote_dir = remote_dir or effects.remote_state_dir(wb)
            if remote_dir is None:
                return
            folder.mkdir(parents=True, exist_ok=True)
            part = folder / f"{name}.part"
            try:
                if not effects.scp_from(wb.ssh, f"{remote_dir}/reviews/{project}/{e['strand']}/{e['round']}/{name}", part):
                    _log(state_dir, f"pickup {wb.name}: image {e['strand']}/{e['round']}/{name} not copied")
                    return
                data = part.read_bytes()
                if (len(data) <= review.MAX_BYTES and data.startswith(review.PNG_MAGIC)
                        and hashlib.sha256(data).hexdigest() == image.get("sha256")):
                    os.replace(part, folder / name)
                else:
                    _log(state_dir, f"pickup {wb.name}: image {e['strand']}/{e['round']}/{name} differs from its event")
            finally:
                part.unlink(missing_ok=True)


def _failed(wb: Workbench, project: Project, state_dir: Path, now: datetime, marker: dict) -> Snapshot:
    """Count one failed pickup (bad answer, timeout or an exception); the notice comes with the 2nd in a row."""
    host = wb.name
    entry = marker.get(host) if isinstance(marker.get(host), dict) else {}
    fails = (entry.get("fails") if _is_int(entry.get("fails")) else 0) + 1
    down = entry.get("down") is True
    marker[host] = {"offset": 0, "recent": [], "version_noticed": False, **entry, "fails": fails, "down": down}
    if fails >= FAILS_UNTIL_DOWN and not down:
        try:
            _notice(state_dir, project.name, "warning", f"{host}: workbench unreachable",
                    f"{host}: no valid answer from {wb.ssh} {fails} times in a row. Strands there are not measured.", now)
            marker[host]["down"] = down = True
        except Exception as e:  # tried again in the next run
            _log(state_dir, f"pickup {host}: notice not written: {type(e).__name__}: {' '.join(str(e).split())[:200]}")
    return Snapshot(host, fails=fails, down=down)


def _pickup_one(wb: Workbench, project: Project, state_dir: Path, now: datetime, marker: dict) -> Snapshot:
    host = wb.name
    entry = marker.get(host) if isinstance(marker.get(host), dict) else {}
    offset = entry.get("offset") if _is_int(entry.get("offset")) and entry["offset"] >= 0 else 0
    recent = entry.get("recent") if isinstance(entry.get("recent"), list) else []
    fails = entry.get("fails") if _is_int(entry.get("fails")) else 0
    down = entry.get("down") is True
    version_noticed = entry.get("version_noticed") is True
    data = _parse(effects.ssh(wb.ssh, f"{wb.remote} export --project {project.name} --since {offset} --clone {shlex.quote(str(wb.clone))}", TIMEOUT_S))
    if data is None:
        return _failed(wb, project, state_dir, now, marker)

    def recovered() -> None:
        """After the marker says "up": the notice comes once the whole pickup worked, the marker right after it."""
        if down:
            _notice(state_dir, project.name, "info", f"{host}: workbench reachable again",
                    f"{host}: answers again; picking up events from offset {offset}.", now)
            events.save_json(state_dir / "markers" / "pickup.json", marker)

    remote_now = _parse_time(data["now"])
    if data["version"] != export.VERSION:
        if not version_noticed:
            _notice(state_dir, project.name, "warning", f"{host}: sf-status version differs",
                    f"{host} runs {data['version']}, this server {export.VERSION}. Nothing is picked up "
                    "until both clones are on the same version.", now)
        marker[host] = {"offset": offset, "recent": recent, "fails": 0, "down": False, "version_noticed": True}
        recovered()
        return Snapshot(host, ok=False, reachable=True, version_ok=False)
    recent = _write_events(state_dir, project.name, host, data, recent, now)
    marker[host] = {"offset": data["offset"], "recent": recent, "fails": 0, "down": False, "version_noticed": False}
    recovered()
    try:
        _pull_images(wb, project.name, state_dir)
    except Exception as e:  # images never make a good pickup fail
        _log(state_dir, f"pickup {host}: images: {type(e).__name__}: {' '.join(str(e).split())[:200]}")
    mem = data["mem"]
    return Snapshot(
        host, ok=True, reachable=True,
        sessions=[(s["name"], s["path"]) for s in data["sessions"]],
        signals=_signals(data["signals"], remote_now),
        reports=dict(data["reports"]),
        mem=brake.Mem(mem["total_kb"], mem["available_kb"]) if mem else None,
        machine=data.get("machine") if isinstance(data.get("machine"), dict) else None)


def pickup(cfg: ServerConfig, projects: list[Project], state_dir: Path, now: datetime) -> dict[str, Snapshot]:
    """One snapshot per workbench of a known project, by host name. Never raises; one host never stops another."""
    state_dir = Path(state_dir)
    marker_path = state_dir / "markers" / "pickup.json"
    marker = events.load_json(marker_path)
    old = json.dumps(marker, sort_keys=True)
    out: dict[str, Snapshot] = {}
    for wb in cfg.workbenches:
        project = next((p for p in projects if p.name == wb.project), None)
        if project is None:
            continue
        try:
            out[wb.name] = _pickup_one(wb, project, state_dir, now, marker)
        except Exception as e:  # a host problem must never stop the collect run
            _log(state_dir, f"pickup {wb.name}: {type(e).__name__}: {' '.join(str(e).split())[:200]}")
            try:
                out[wb.name] = _failed(wb, project, state_dir, now, marker)
            except Exception:
                out[wb.name] = Snapshot(wb.name)
    if json.dumps(marker, sort_keys=True) != old:
        events.save_json(marker_path, marker)
    return out
