"""Nudging (needs server.nudge): hung strands, follow-up steps and follow-ups that did not arrive.

State lives in markers/nudge.json. Every check is wrapped: one failure never stops the others or the run.
"""
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import collect, effects, events, launch, pane
from .config import ServerConfig
from .projects import Project

NUDGE_GAP = 3600
HUNG_NOTICE_AFTER = 40 * 60
RESEND_AFTER = 5 * 60
UNDELIVERED_NOTICE_AFTER = 15 * 60
SENT_BEFORE = 120  # the pointer was sent at most this long before its `undelivered` event
WINDOW = 6 * 3600
CHILDREN = ("pytest", "playwright", "vitest")  # npm/node also run under Claude Code itself (MCP): they do not count
HUNG_RE = re.compile(r"shell still running|waiting for .{0,80}notification", re.I)
NUDGE_TEXT = "Your background run has ended or hangs; check its output and restart it if needed, with tee and until."
MARKER = "nudge"
SEND_WAIT_S = 2.0
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _flat(text: str | None) -> str:
    return "".join((text or "").split())


def _time(value) -> float | None:
    try:
        return datetime.strptime(value, TIME_FORMAT).replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", str(text).lower()).strip()


def _notice(state_dir: Path, project: str, title: str, text: str, now: datetime) -> None:
    events.append(state_dir, project, {"kind": "notice", "strand": "server", "level": "warning",
                                       "title": title, "text": text}, now)


def check_hung(cfg: ServerConfig, items: list[Project], state_dir: Path, marker: dict, now: datetime) -> None:
    ts = now.timestamp()
    nudged = marker.setdefault("nudged", {})
    since = marker.setdefault("hung_since", {})
    noticed = marker.setdefault("hung_noticed", [])
    listing = effects.tmux_sessions()
    seen: set[str] = set()
    for project in items:
        try:
            evs = events.read(state_dir, project.name)[0]
            reports = collect._last_reports(evs)
            sessions = collect.running_strand_sessions(items, project.name, state_dir, listing)
        except (OSError, ValueError):
            continue
        for session in sessions:
            strand = session.removeprefix(project.name + "-")
            if not events.valid_id(strand) or reports.get(strand, {}).get("state") in collect.FINISHED:
                continue
            key = f"{project.name}/{strand}"
            screen = effects.capture_pane(session)
            if screen is None or not pane.idle(screen):
                continue
            tail = "\n".join(screen.splitlines()[-15:])
            if not HUNG_RE.search(tail) or any(n in CHILDREN for n in effects.child_process_names(session)):
                continue
            seen.add(key)
            since.setdefault(key, ts)
            if ts - float(nudged.get(key, 0)) >= NUDGE_GAP:
                nudged[key] = ts  # one try per gap, even if the delivery fails
                effects.tmux_send(session, NUDGE_TEXT)
                time.sleep(SEND_WAIT_S)
                ok = _flat(NUDGE_TEXT[:40]) in _flat(effects.capture_history(session))
                events.append(state_dir, project.name, {"kind": "nudge", "case": "hung", "strand": strand,
                                                        "text": NUDGE_TEXT, "delivered": ok}, now)
            if ts - float(since[key]) >= HUNG_NOTICE_AFTER and key not in noticed:
                noticed.append(key)
                _notice(state_dir, project.name, f"{strand}: idle for 40 minutes without done",
                        f"{strand} has waited for {int((ts - float(since[key])) // 60)} minutes for a background "
                        "run or an answer and sent no done report. Please have a look.", now)
    for key in list(since):  # a hang that ended starts fresh next time
        if key not in seen:
            since.pop(key, None)
            if key in noticed:
                noticed.remove(key)


def check_follow_ups(cfg: ServerConfig, items: list[Project], state_dir: Path, marker: dict, now: datetime) -> None:
    handled = marker.setdefault("follow_ups", [])
    for project in items:
        try:
            evs = events.read(state_dir, project.name)[0]
        except (OSError, ValueError):
            continue
        reports = collect._last_reports(evs)
        titles = {_norm(t.get("title", "")) for t in _open_tasks(evs)}
        for e in evs:
            fid = e.get("id")
            if e.get("kind") != "follow_up" or not events.valid_id(fid) or f"{project.name}/{fid}" in handled:
                continue
            strand = e.get("strand")
            if reports.get(strand, {}).get("state") != e.get("on"):
                continue
            if e.get("who") == "supervisor":
                events.append(state_dir, project.name, {"kind": "follow_up_due", "strand": strand,
                                                        "follow_up_id": fid}, now)
            else:
                title = str(e.get("step", ""))[:200]
                if _norm(title) not in titles:
                    titles.add(_norm(title))
                    events.append(state_dir, project.name, {
                        "kind": "task", "strand": strand, "id": f"fu-{fid}", "title": title,
                        "why": f"Follow-up after {strand} ({e.get('on')})"}, now)
            handled.append(f"{project.name}/{fid}")


def _open_tasks(evs: list[dict]) -> list[dict]:
    tasks: dict[str, dict] = {}
    for e in evs:
        if e.get("kind") == "task" and isinstance(e.get("id"), str):
            tasks[e["id"]] = e
        elif e.get("kind") == "task_done":
            tasks.pop(e.get("id"), None)
    return list(tasks.values())


def _arrived(cfg: ServerConfig, project: Project, strand: str, seq, since: datetime) -> bool:
    """Did the pointer of follow-up `seq` arrive in the strand's window, asked on the strand's own host."""
    try:
        ops = launch.ops_for(cfg, project, launch.strand_host(cfg, project, strand))
        start_file = ops.start_file(strand)
    except ValueError:
        return False
    if start_file is None:  # the host cannot be asked: not proven, the resend has its own checks
        return False
    return ops.arrived(f"{project.name}-{strand}", launch.followup_pointer(cfg, project, strand, seq, start_file), since)


def check_delivery(cfg: ServerConfig, items: list[Project], state_dir: Path, marker: dict, now: datetime) -> None:
    first_run = "delivery" not in marker  # the first run only records what exists
    delivery = marker.setdefault("delivery", {})
    ts = now.timestamp()
    for project in items:
        try:
            evs = events.read(state_dir, project.name)[0]
        except (OSError, ValueError):
            continue
        first: dict[tuple, float] = {}
        resolved: set[tuple] = set()
        for e in evs:
            k = (e.get("strand"), e.get("seq"))
            if e.get("kind") == "undelivered":
                t = _time(e.get("time"))
                if t is not None:
                    first.setdefault(k, t)
            elif e.get("kind") == "delivered":
                resolved.add(k)
            elif e.get("kind") == "start":  # a new strand of that name counts its follow-ups from 1 again
                first = {x: t for x, t in first.items() if x[0] != k[0]}
                resolved = {x for x in resolved if x[0] != k[0]}
        for (strand, seq), t0 in first.items():
            key = f"{project.name}/{strand}/{seq}"
            entry = delivery.get(key)
            if entry is not None and entry.setdefault("t0", t0) != t0:
                entry = None  # the same follow-up number of an earlier strand
            if entry is None:
                if first_run or ts - t0 > WINDOW:
                    delivery[key] = {"done": True, "t0": t0}
                    continue
                entry = delivery[key] = {"t0": t0}
            if entry.get("done"):
                continue
            if (strand, seq) in resolved or ts - t0 > WINDOW:
                entry["done"] = True
                continue
            if events.valid_id(strand) and _arrived(cfg, project, strand, seq,
                                                    datetime.fromtimestamp(t0, timezone.utc) - timedelta(seconds=SENT_BEFORE)):
                # it did arrive, only the pane did not show it: sending it again would repeat the order
                events.append(state_dir, project.name, {"kind": "delivered", "strand": strand, "seq": seq}, now)
                entry["done"] = True
                continue
            age = ts - t0
            if not entry.get("resent"):
                if age >= RESEND_AFTER:
                    entry["resent"] = True  # one resend per follow-up, whatever its outcome
                    launch.resend(cfg, project, strand, seq)
                continue
            if age >= UNDELIVERED_NOTICE_AFTER:
                entry["done"] = True
                text = f"follow-up {seq} to {strand} not delivered"
                _notice(state_dir, project.name, text,
                        f"Follow-up {seq} is in the start file of {strand} but did not arrive in its window, "
                        "also not after a second try. Please have a look.", now)
                events.append(state_dir, project.name, {"kind": "nudge", "case": "undelivered",
                                                        "strand": strand, "text": text}, now)


def run(cfg: ServerConfig, items: list[Project], state_dir: Path, now: datetime) -> None:
    """Run all checks; never raises. Does nothing unless server.nudge is true."""
    if not cfg.nudge:
        return
    try:
        state_dir = Path(state_dir)
        path = state_dir / "markers" / f"{MARKER}.json"
        marker = events.load_json(path)
        for check in (check_hung, check_follow_ups, check_delivery):
            try:
                check(cfg, items, state_dir, marker, now)
            except Exception:
                pass
            try:
                events.save_json(path, marker)
            except Exception:
                pass
    except Exception:
        return
