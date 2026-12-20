"""State collector: reads events, report files and tmux; writes only its own events and markers.

Events are written before the markers that remember them. Strands are never restarted.
"""
import dataclasses
import os
import re
import sys
from collections.abc import Callable, Container
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from . import brake, checks, effects, events, machines, stall, strand_files, usage as usage_mod
from .config import ServerConfig, find_workbench
from .planning import load_releases, load_tickets, overview
from .projects import SYSTEM_STRAND, Project, _log, project_for_path
from .wave_plan import parse_wave_plan

if TYPE_CHECKING:
    from .pickup import Snapshot  # pickup imports export, which imports collect

REPORT_STATES = {"DONE": "done", "BLOCKED": "blocked"}
NOTICE_DAYS = 7
MAX_NOTICES = 50
MAX_RECENT = 20
MAX_RUNS = 5
HUMAN_WAIT = ("human", "heavy-run")
SUPERVISOR_STRAND = "supervisor"  # runs without a tmux session
STALL_TITLE = ": possibly stalled"
GONE_TITLE = ": tmux session missing"
FINISHED = ("done", "blocked")
LOCAL_TITLE = ("local step ", " waiting")  # around the request id
PRICES_FILE = Path(__file__).with_name("prices.json")


@dataclass
class StrandView:
    project: str
    strand: str
    state: str
    since: str
    branch: str | None = None
    text: str = ""
    stalled: bool = False
    waiting_for: str = ""
    topic: str = ""
    wave: str = ""
    order: str = ""
    model: str = ""
    progress: int | None = None
    usd: float | None = None
    host: str = ""  # server the strand was started on (last start event); empty = this server
    unreachable: bool = False  # its workbench did not answer in this run
    helpers: int | None = 0  # helper agents running now (strand file); None when unknown (no strand file)


@dataclass
class State:
    strands: dict[str, StrandView] = field(default_factory=dict)
    questions: list[dict] = field(default_factory=list)
    tasks: list[dict] = field(default_factory=list)
    notices: list[dict] = field(default_factory=list)
    runs: list[dict] = field(default_factory=list)
    usage: dict | None = None
    recent: list[dict] = field(default_factory=list)
    triggers: dict | None = None  # supervisor/triggers.json content, filled by render.write
    local: list[dict] = field(default_factory=list)  # open local step requests, oldest first
    tickets: list[dict] = field(default_factory=list)  # planning.overview per project with a TICKETS.md
    train: list[dict] = field(default_factory=list)  # train.board_entry per project with the train on
    board: list[dict] = field(default_factory=list)  # per project: latest note, quota, tomorrow lines
    info: list[dict] = field(default_factory=list)  # ignored and nudge events of the last 24 h, newest first
    reviews: list[dict] = field(default_factory=list)  # open image review rounds, one per strand
    supervisor_on: bool = True  # server.supervisor of the settings
    approvals: list[dict] = field(default_factory=list)  # open approvals of wave-plan rows (approvals.open_approvals)
    hosts: list[dict] = field(default_factory=list)  # memory and brake per host; empty without workbenches
    machines: dict | None = None  # machines.build: memory, load and strand rows per host (also machines.json)


_load_json = events.load_json
_save_json = events.save_json


def _devops_findings(cfg, project: Project, state_dir: Path, when: datetime) -> list[checks.Finding]:
    """Board notices of an azure-devops project; never raises (a broken setting only drops the notices)."""
    try:
        from . import devops_auth, devops_cli, devops_map, devops_pull, planning
        try:
            settings = devops_cli._settings_of(project)
        except ValueError:
            settings = None
        health = devops_pull.load_health(state_dir, project.name)
        cert = (devops_auth.cert_expires(settings.credential)
                if settings is not None and settings.auth == "service-principal" else None)
        return checks.devops_findings(project, settings, health["notes"], when.date(), health["pull_failures"],
                                       devops_pull.load_wake_failures(state_dir, project.name), cert,
                                       _waiting_tickets(project, devops_map, planning))
    except Exception as e:
        _log(state_dir, f"devops notices {project.name} failed: {type(e).__name__}")
        return []


_TICKET_NR = re.compile(r"T-\d+")


def _waiting_tickets(project: Project, devops_map, planning) -> tuple[str, ...]:
    """T-numbers of the mirrored TICKETS.md rows in state new; empty unless the file carries the mirror header."""
    try:
        text = (planning.planning_dir(project) / "TICKETS.md").read_text(encoding="utf-8")
    except OSError:
        return ()
    if devops_map.inspect_file(text)[0] != "ok":
        return ()
    return tuple(t.nr for t in planning.parse_tickets(text).rows if t.state == "new" and _TICKET_NR.fullmatch(t.nr))


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sort_events(evs: list[dict]) -> list[dict]:
    """Events in board order: time, then strand, then kind."""
    return sorted(evs, key=lambda e: (str(e.get("time", "")), str(e.get("strand", "")), str(e.get("kind", ""))))


def _last_reports(evs: list[dict]) -> dict[str, dict]:
    last: dict[str, dict] = {}
    for e in evs:
        if e.get("kind") == "report" and e.get("strand"):
            last[e["strand"]] = e
    return last


def strand_states(evs: list[dict]) -> dict[str, str]:
    """{strand: state of its last report; "running" if a start or a delivered follow-up came after its done/blocked
    report}. The follow-up reopens the strand; its own `IN PROGRESS` report line writes no event."""
    states: dict[str, str] = {}
    for e in evs:
        strand, kind = e.get("strand"), e.get("kind")
        if not isinstance(strand, str):
            continue
        if kind == "start" or (kind == "delivered" and states.get(strand) in FINISHED):
            states[strand] = "running"
        elif kind == "report":
            states[strand] = str(e.get("state") or "running")
    return states


def _silent_starts(evs: list[dict], since: str, until: str) -> dict[str, dict]:
    """Strands launched on a server (the event names the model) since `since` that have not reported after that.
    A start after `until` is too fresh: the list of sessions may be older than the event."""
    out: dict[str, dict] = {}
    for e in evs:
        if e.get("kind") == "start" and e.get("model") and since <= str(e.get("time", "")) <= until:
            out[e.get("strand")] = {"state": "running"}
        elif e.get("kind") == "report":
            out.pop(e.get("strand"), None)
    return out


def _strand_view(project: str, strand: str, reports: list[dict], start: dict | None = None) -> StrandView:
    since, state, branch, progress = "", "", None, None
    for e in reports:
        if e.get("state") != state:
            state, since = e.get("state", ""), e.get("time", "")
        branch = e.get("branch") or branch
        if isinstance(e.get("progress"), int):
            progress = e["progress"]
    start = start or {}
    return StrandView(project, strand, state, since, branch, str(reports[-1].get("text", "")),
                      host=str(start.get("host") or ""),
                      waiting_for=str(reports[-1].get("waiting_for") or ""),
                      topic=str(start.get("topic") or ""), wave=str(start.get("wave") or ""),
                      order=str(start.get("order") or ""), model=str(start.get("model") or ""),
                      progress=progress)


def _read_reports(state_dir: Path, project: str) -> list[tuple[str, str]]:
    """(short, first line) of every report file of a project."""
    out = []
    folder = state_dir / "reports" / project
    try:
        files = sorted(folder.glob("*.md"))
    except OSError:
        return out
    for f in files:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                first = fh.readline().strip()
        except OSError:
            continue
        if events.valid_id(f.stem):
            out.append((f.stem, first))
    return out


def _report_events(state_dir: Path, projects: list[Project], now: datetime) -> set[str]:
    """Write one report event per new first line; returns "<project>/<short>" of the report files
    that say the strand has ended or waits (a file still `IN PROGRESS` does not)."""
    marker_path = state_dir / "markers" / "reports.json"
    marker = _load_json(marker_path)
    new = dict(marker)
    present: set[str] = set()
    for p in projects:
        for short, line in _read_reports(state_dir, p.name):
            key = f"{p.name}/{short}"
            parts = line.rsplit(" ", 1)
            if len(parts) == 2 and parts[1] in REPORT_STATES:
                present.add(key)
            if marker.get(key) == line:
                continue
            if len(parts) == 2 and parts[1] in REPORT_STATES:
                events.append(state_dir, p.name, {"kind": "report", "strand": short,
                                                  "state": REPORT_STATES[parts[1]],
                                                  "text": f"Report: {line}"[:500], "source": "report-file"}, now)
            new[key] = line
    if new != marker:
        _save_json(marker_path, new)
    return present


def _runs(state_dir: Path) -> list[dict]:
    out = []
    for f in (state_dir / "supervisor" / "runs").glob("*.json"):
        d = _load_json(f)
        if d:
            out.append(d)
    out.sort(key=lambda d: str(d.get("start", "")), reverse=True)
    return out[:MAX_RUNS]


def _reset_stall(entry: dict) -> bool:
    """Forget the pane hash and stall start, so a resumed strand is measured anew."""
    changed = any(k in entry for k in ("hash", "since")) or bool(entry.get("reported"))
    entry.pop("hash", None)
    entry.pop("since", None)
    entry["reported"] = False
    return changed


def _waits_for_local(rep: dict, open_ids: Container[str]) -> bool:
    """Waiting for a local step ("local <id>") whose request is still open; "localhost db" is not one,
    and a refused or already answered request is measured like any other wait."""
    waiting = str(rep.get("waiting_for", ""))
    return waiting.lower().startswith("local ") and waiting[6:].strip() in open_ids


def _obsolete(notice: dict, finished: dict[tuple[str, str], str],
              answered: frozenset[tuple[str, str]] = frozenset()) -> bool:
    """A stall or missing-session notice of a strand that reported done or blocked after it,
    or a local step notice whose request has a result."""
    title = str(notice.get("title", ""))
    if title.startswith(LOCAL_TITLE[0]) and title.endswith(LOCAL_TITLE[1]):
        rid = title[len(LOCAL_TITLE[0]):-len(LOCAL_TITLE[1])]
        return (str(notice.get("project", "")), rid) in answered
    strand = notice.get("strand")
    if not isinstance(strand, str) or notice.get("title") not in (strand + STALL_TITLE, strand + GONE_TITLE):
        return False
    done_at = finished.get((str(notice.get("project", "")), strand))
    return done_at is not None and done_at >= str(notice.get("time", ""))


def cutoff_iso(now: float) -> str:
    return _iso(now - NOTICE_DAYS * 86400)


def shown_notices(all_events: list[dict], cutoff: str) -> list[dict]:
    """Notices of the event list as the board shows them: the last MAX_NOTICES of _live_notices."""
    return _live_notices(all_events, cutoff)[-MAX_NOTICES:]


def _live_notices(all_events: list[dict], cutoff: str) -> list[dict]:
    """Notices not older than cutoff, not obsolete, not dismissed, without the MAX_NOTICES cap.
    Events carry their project; the list may span several projects."""
    answered = frozenset((str(e.get("project", "")), str(e.get("request_id", "")))
                         for e in all_events if e.get("kind") == "local_result")
    finished = {(str(e.get("project", "")), e["strand"]): str(e.get("time", "")) for e in all_events
                if e.get("kind") == "report" and e.get("state") in FINISHED and isinstance(e.get("strand"), str)}
    dismissed = {(str(e.get("project", "")), str(e.get("notice_time", "")), str(e.get("notice_title", "")))
                 for e in all_events if e.get("kind") == "dismiss"}
    return [e for e in all_events if e.get("kind") == "notice" and str(e.get("time", "")) >= cutoff
            and (str(e.get("project", "")), str(e.get("time", "")), str(e.get("title", ""))) not in dismissed
            and not _obsolete(e, finished, answered)]


def strand_sessions(projects: list[Project], sessions: list[tuple[str, str]]) -> dict[str, tuple[str, str | None]]:
    """tmux session -> (project, strand name or None), by session name and pane path only.

    The known-strand rule (report or start event) is the caller's business.
    """
    out: dict[str, tuple[str, str | None]] = {}
    for name, path in sessions:
        project = project_for_path(projects, Path(path))
        if project is None:
            continue
        out[name] = (project, name.removeprefix(project + "-") if name.startswith(project + "-") else None)
    return out


def running_strand_sessions(projects: list[Project], name: str, state_dir: Path,
                           sessions: list[tuple[str, str]] | None = None) -> list[str]:
    """tmux sessions '<name>-<strand>' of project `name` that still count: no supervisor, no done/blocked strand.

    `sessions` is the tmux listing if the caller already has it.
    """
    try:
        states = strand_states(events.read(state_dir, name)[0])
    except OSError:
        states = {}  # events unreadable: count every session (safe side)
    found = []
    listing = effects.tmux_sessions() if sessions is None else sessions
    for session, (project, strand) in strand_sessions(projects, listing).items():
        if project != name or strand is None or strand == SUPERVISOR_STRAND:
            continue
        if states.get(strand) in FINISHED:
            continue
        found.append(session)
    return found


INFO_HOURS = 24
INFO_MAX = 20


def board_entry(project: str, evs: list[dict]) -> dict | None:
    """Latest board note (without target), quota text and tomorrow lines of a project, or None if there are none."""
    note = quota = tomorrow = None
    for e in evs:  # evs are in board order
        kind = e.get("kind")
        if kind == "note" and "to" not in e:
            note = e
        elif kind == "quota":
            quota = e.get("text")
        elif kind == "tomorrow":
            tomorrow = e.get("lines")
    quota = quota if isinstance(quota, str) and quota else None
    tomorrow = [x for x in tomorrow if isinstance(x, str)] if isinstance(tomorrow, list) else []
    if note is None and quota is None and not tomorrow:
        return None
    return {"project": project, "note": note.get("text") if note else None,
            "note_time": note.get("time") if note else None, "quota": quota, "tomorrow": tomorrow}


def info_items(all_events: list[dict], since: str) -> list[dict]:
    """ignored, nudge and shown info-level notice events not older than `since`, newest first, at most INFO_MAX."""
    shown = {(str(e.get("project", "")), str(e.get("time", "")), str(e.get("title", "")))
             for e in _live_notices(all_events, since) if e.get("level") == "info"}
    out = []
    for e in reversed(all_events):
        kind = e.get("kind")
        if kind not in ("ignored", "nudge", "notice") or str(e.get("time", "")) < since:
            continue
        if kind == "notice":
            if (str(e.get("project", "")), str(e.get("time", "")), str(e.get("title", ""))) not in shown:
                continue
            text = f"{e.get('title')}: {e.get('text')}"
        elif kind == "ignored":
            text = f"{e.get('target')}: {e.get('reason')} ({e.get('source', 'cli')})"
        else:
            text = str(e.get("text", ""))
        out.append({"project": e.get("project"), "kind": kind, "time": e.get("time"),
                    "strand": e.get("strand"), "text": text})
        if len(out) == INFO_MAX:
            break
    return out


def _last_starts(evs: list[dict]) -> dict[str, dict]:
    """Last start event per strand."""
    return {e["strand"]: e for e in sort_events(evs) if e.get("kind") == "start" and isinstance(e.get("strand"), str)}


def _mirror_reports(cfg: ServerConfig, state_dir: Path, remote: "dict[str, Snapshot]") -> None:
    """Copy the report files picked up from a workbench to <state_dir>/reports/<project>/<short>.md, so that
    they run through _report_events like local ones. Only for strands whose last start event names that host;
    the report file of a local strand is never touched."""
    for host, snap in sorted(remote.items()):
        wb = find_workbench(cfg, host)
        if wb is None or not snap.ok:
            continue
        starts = _last_starts(events.read(state_dir, wb.project)[0])
        for short, text in sorted(snap.reports.items()):
            if not events.valid_id(short):
                continue
            if str((starts.get(short) or {}).get("host") or "") != host:
                _log(state_dir, f"mirror {host}: report {short} not mirrored, strand was not started on {host}")
                continue
            target = state_dir / "reports" / wb.project / f"{short}.md"
            try:
                try:
                    if target.read_text(encoding="utf-8", errors="replace") == text:
                        continue
                except FileNotFoundError:
                    pass
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".tmp")
                with open(tmp, "w", encoding="utf-8", newline="") as f:
                    f.write(text)
                os.replace(tmp, target)
            except OSError as e:
                _log(state_dir, f"mirror {host}: report {short} not written: {e}")


def collect(cfg: ServerConfig, projects: list[Project], now: float,
            transcripts_root: Path | None = None, remote: "dict[str, Snapshot] | None" = None) -> State:
    state_dir = Path(cfg.state_dir)
    when = datetime.fromtimestamp(now, timezone.utc)
    limit_s = cfg.stall_minutes * 60
    snaps = remote or {}

    def write(project: str, event: dict) -> None:
        events.append(state_dir, project, event, when)

    _mirror_reports(cfg, state_dir, snaps)
    report_files = _report_events(state_dir, projects, when)

    def load_events(project: str) -> list[dict]:
        return sort_events(events.read(state_dir, project)[0])

    per_project = {p.name: load_events(p.name) for p in projects}
    last = {p: _last_reports(evs) for p, evs in per_project.items()}
    # launched strands count as known before their first report
    started = {p: {e["strand"] for e in evs if e.get("kind") == "start" and isinstance(e.get("strand"), str)}
               for p, evs in per_project.items()}

    # tmux sessions -> (project, strand); strand None means unknown
    tmux_listing = effects.tmux_sessions()
    sessions = {name: (project, strand if strand in last[project] or strand in started[project] else None)
                for name, (project, strand) in strand_sessions(projects, tmux_listing).items()}

    # strands started on a workbench: measured only while that workbench answered (and runs our version)
    starts = {p: _last_starts(evs) for p, evs in per_project.items()}
    rsessions: dict[str, tuple[str, str, str]] = {}  # tmux session on a workbench -> (host, project, strand)
    for host, snap in sorted(snaps.items()):
        wb = find_workbench(cfg, host)
        proj = next((p for p in projects if wb is not None and p.name == wb.project), None)
        if wb is None or proj is None or not snap.ok:
            continue
        shifted = dataclasses.replace(proj, folder=str(wb.clone))
        for name, (project, strand) in strand_sessions([shifted], snap.sessions).items():
            if strand is not None and strand != SUPERVISOR_STRAND and name not in sessions \
                    and (strand in last[project] or strand in started[project]):
                rsessions[name] = (host, project, strand)

    def is_local(host: str) -> bool:
        return host in ("", cfg.name)

    def strand_host(project: str, strand: str) -> str:
        host = str((starts[project].get(strand) or {}).get("host") or "")
        return host or (rsessions.get(f"{project}-{strand}") or ("",))[0]

    def measurable(host: str) -> bool:
        """Local, or a workbench whose export was read in this run."""
        return is_local(host) or (host in snaps and snaps[host].ok)

    files = strand_files.load(state_dir)

    def helpers_of(name: str) -> int | None:
        """Running helper agents of a strand session, local or from the signals of its workbench; None if unknown."""
        if name in sessions:
            n = machines.helper_count(files, sessions[name][0], sessions[name][1] or "", when)
        elif name in rsessions:
            n = snaps[rsessions[name][0]].signals.get(name, {}).get("helpers")
        else:
            n = None
        return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else None

    def unreachable(host: str) -> bool:
        """Only after 2 failures (pickup.FAILS_UNTIL_DOWN; not imported: import cycle) in a row (or no snapshot although one was asked for)."""
        if is_local(host) or remote is None:
            return False
        snap = snaps.get(host)
        return snap is None or (not snap.reachable and snap.fails >= 2)

    held = {f"{p}-{strand}" for p in per_project for strand in last[p] if not measurable(strand_host(p, strand))}

    marker_path = state_dir / "markers" / "stall.json"
    marker = {k: dict(v) for k, v in _load_json(marker_path).items() if isinstance(v, dict)}
    wrote = False

    def measure(name: str, project: str, strand: str, get_hash: Callable[[], str | None]) -> None:
        """Stall check of one session, local or on a workbench: same rules, same limit."""
        nonlocal wrote
        entry = marker.setdefault(name, {})
        rep = last[project].get(strand) or {"state": "running"}  # started, no report yet: measured as running
        entry["gone"] = False
        if rep.get("state") not in ("running", "waiting") or (
                rep.get("state") == "waiting"
                and (any(w in str(rep.get("waiting_for", "")).lower() for w in HUMAN_WAIT)
                     or _waits_for_local(rep, events.open_local(per_project[project])))):
            if _reset_stall(entry):
                wrote = True
            return
        pane = get_hash()
        if pane is None:
            return
        marker[name], report_now = stall.check(entry, pane, now, limit_s)
        if report_now:
            minutes = int((now - float(marker[name].get("since", now))) // 60)
            write(project, {"kind": "stall", "strand": strand, "session": name, "minutes": minutes})
            write(project, {"kind": "notice", "strand": strand, "level": "warning",
                            "title": f"{strand}{STALL_TITLE}",
                            "text": f"{name}: screen unchanged for {minutes} min, possibly stalled."})
        wrote = True

    def local_hash(name: str) -> str | None:
        pane = effects.capture_pane(name)
        return stall.pane_hash(pane) if pane is not None else None

    for name, (project, strand) in sorted(sessions.items()):
        entry = marker.setdefault(name, {})
        if strand is None:
            if not entry.get("hinted"):
                write(project, {"kind": "notice", "strand": SYSTEM_STRAND, "level": "info",
                                "title": f"{name}: unknown tmux session",
                                "text": f"{name}: tmux session in this project does not belong to a known "
                                        "strand. Register it with sf-status report or close it."})
                entry["hinted"] = True
                wrote = True
            continue
        if strand == SUPERVISOR_STRAND:
            continue
        measure(name, project, strand, lambda n=name: local_hash(n))
    for name, (host, project, strand) in sorted(rsessions.items()):
        measure(name, project, strand, lambda n=name, h=host: snaps[h].signals.get(n, {}).get("pane_hash"))

    # expected sessions that are gone (running/waiting, no report file, no tmux session)
    for name, entry in marker.items():
        if name not in sessions and name not in rsessions and name not in held and _reset_stall(entry):
            wrote = True
    for project, reps in last.items():
        silent = _silent_starts(per_project[project], _iso(now - 24 * 3600), _iso(now - 300))
        for strand, rep in sorted({**reps, **silent}.items()):
            name = f"{project}-{strand}"
            if strand == SUPERVISOR_STRAND:
                continue
            host = strand_host(project, strand)
            present = name in sessions if is_local(host) else name in rsessions
            if (rep.get("state") not in ("running", "waiting") or present or name in held
                    or f"{project}/{strand}" in report_files):
                continue
            entry = marker.setdefault(name, {})
            if not entry.get("gone"):
                write(project, {"kind": "notice", "strand": strand, "level": "info",
                                "title": f"{strand}{GONE_TITLE}",
                                "text": f"{name}: tmux session not found and no report. Please check."})
                entry["gone"] = True
                wrote = True
    if wrote:
        _save_json(marker_path, marker)

    # a local step request that stays open too long gets one warning notice
    local_path = state_dir / "markers" / "local.json"
    stored_noticed = _load_json(local_path).get("noticed")
    noticed = {x for x in stored_noticed if isinstance(x, str)} if isinstance(stored_noticed, list) else set()
    kept: set[str] = set()
    for p in projects:
        for rid, req in events.open_local(load_events(p.name)).items():
            key = f"{p.name}/{rid}"
            if key in noticed:
                kept.add(key)
            elif str(req.get("time", "9")) <= _iso(now - cfg.local_notice_hours * 3600):
                write(p.name, {"kind": "notice", "strand": req.get("strand", SYSTEM_STRAND), "level": "warning",
                               "title": f"{LOCAL_TITLE[0]}{rid}{LOCAL_TITLE[1]}",
                               "text": f"{rid}: no local result after {cfg.local_notice_hours} h. "
                                       "Is the local machine running the watcher?"})
                kept.add(key)
    if kept != noticed:
        _save_json(local_path, {"noticed": sorted(kept)})

    # findings on planning/TICKETS.md and planning/RELEASES.md, one notice per ticket and finding
    found: dict[str, list[checks.Finding]] = {}
    keep: list[str] = []
    overviews: list[dict] = []
    for p in projects:
        tickets, releases = load_tickets(p), load_releases(p)
        if tickets is not None:
            overviews.append(overview(p.name, tickets, releases))
        if cfg.role == "workbench":  # the main server checks the same planning files already
            continue
        found[p.name] = (
            (checks.ticket_findings(tickets, releases, when, cfg.ticket_critical_hours) if tickets is not None else [])
            + (checks.release_findings(releases) if releases is not None else []))
        if cfg.role == "main" and p.ticket_source == "azure-devops":
            found[p.name] += _devops_findings(cfg, p, state_dir, when)
        found[p.name] += checks.role_findings(p, cfg.role)
        if releases is None:
            keep.append(f"{p.name}/backport-")
        else:
            backports, kept_keys = checks.backport_findings(p, releases)
            found[p.name] += backports
            keep.extend(kept_keys)
    if cfg.role != "workbench":
        checks.emit_once(state_dir, found, when, tuple(keep))

    from . import approvals as approvals_mod, review as review_mod  # review imports launch, which imports collect

    # build the view from the events as they are now
    all_events: list[dict] = []
    result = State()
    cutoff = cutoff_iso(now)
    open_q: list[dict] = []
    tasks: dict[tuple[str, str], dict] = {}
    local: list[dict] = []
    reviews: list[dict] = []
    approvals: list[dict] = []
    for p in projects:
        evs = load_events(p.name)
        all_events.extend(evs)
        reviews.extend(review_mod.open_reviews(evs))
        approvals.extend(approvals_mod.open_approvals(p, evs, state_dir))
        by_strand: dict[str, list[dict]] = {}
        last_start: dict[str, dict] = {}
        for e in evs:
            if e.get("kind") == "start" and isinstance(e.get("strand"), str):
                last_start[e["strand"]] = e
            if e.get("kind") == "report" and e.get("strand"):
                by_strand.setdefault(e["strand"], []).append(e)
            elif e.get("kind") == "task" and isinstance(e.get("id"), str):
                tasks[(p.name, e["id"])] = e
            elif e.get("kind") == "task_done":
                tasks.pop((p.name, e.get("id")), None)
        open_q.extend(events.open_questions(evs).values())
        last_result: dict[str, str] = {}
        for e in evs:
            if e.get("kind") == "local_result":
                last_result[str(e.get("strand", ""))] = f"{e.get('state')}: {e.get('text', '')}"
        for rid, req in events.open_local(evs).items():
            local.append({"project": p.name, "id": rid, "strand": req.get("strand", ""),
                          "step": req.get("step", ""), "branch": req.get("branch", ""),
                          "commit": req.get("commit", ""), "since": req.get("time", ""),
                          "last_result": last_result.get(str(req.get("strand", "")), "")})
        for strand, reps in by_strand.items():
            view = _strand_view(p.name, strand, reps, last_start.get(strand))
            m = marker.get(f"{p.name}-{strand}", {})
            view.stalled = bool(m.get("reported")) and not m.get("gone") and view.state in ("running", "waiting")
            view.unreachable = unreachable(view.host)
            view.helpers = helpers_of(f"{p.name}-{strand}") if view.state in ("running", "waiting") else 0
            result.strands[f"{p.name}/{strand}"] = view
    train_entries = []
    if any(p.train for p in projects):
        from . import train as train_mod  # train imports collect
        train_marker = train_mod.load_marker(state_dir)
        for p in projects:
            if not p.train:
                continue
            try:
                plan = (Path(p.folder) / p.wave_plan).read_text(encoding="utf-8", errors="replace")
            except OSError:
                plan = ""
            entry = train_mod.board_entry(p, load_tickets(p), load_releases(p), parse_wave_plan(plan),
                                          result.strands, train_marker, when)
            if entry["date"] is not None:
                train_entries.append(entry)
    result.train = train_entries
    all_events = sort_events(all_events)
    result.questions = sort_events(open_q)
    result.tasks = sort_events(list(tasks.values()))
    result.local = sorted(local, key=lambda r: str(r["since"]))
    result.tickets = overviews
    result.reviews = sorted(reviews, key=lambda r: (str(r['since']), str(r['strand'])))
    result.supervisor_on = cfg.supervisor
    result.approvals = sorted(approvals, key=lambda a: (str(a["since"]), str(a["project"]), str(a["short"])))
    result.notices = shown_notices(all_events, cutoff)
    result.board = [b for p in projects if (b := board_entry(p.name, sort_events(
        [e for e in all_events if e.get("project") == p.name]))) is not None]
    result.info = info_items(all_events, _iso(now - INFO_HOURS * 3600))
    result.recent = all_events[-MAX_RECENT:]
    result.runs = _runs(state_dir)
    if cfg.usage_report:
        try:
            root = transcripts_root if transcripts_root is not None else usage_mod.DEFAULT_ROOT
            result.usage = usage_mod.summarize(root, when.date(), usage_mod.load_prices(PRICES_FILE), projects)
        except Exception:  # the report is optional; a changed transcript format must not stop the run
            result.usage = None
    by_strand = (result.usage or {}).get("by_strand") or {}
    for key, view in result.strands.items():
        usd = (by_strand.get(key) or {}).get("usd")
        view.usd = usd if isinstance(usd, (int, float)) else None
    rows = _host_rows(cfg, state_dir, when, snaps, remote is not None, result.strands, projects, tmux_listing)  # also writes hosts.json
    if cfg.workbenches:
        result.hosts = rows
    live = {(strand_files._safe(project), strand_files._safe(strand))
            for project, strand in strand_sessions(projects, tmux_listing).values() if strand is not None}
    try:
        strand_files.prune(state_dir, live, when)
    except Exception as e:  # housekeeping only; never stops the run
        _log(state_dir, f"strand files prune failed: {type(e).__name__}")
    if strand_view_enabled():
        try:
            local_part = machines.local(cfg, projects, state_dir, tmux_listing, when)
            result.machines = machines.build(cfg, projects, state_dir, local_part, snaps, result.strands, when)
            _save_json(state_dir / "machines.json", result.machines)
        except Exception as e:  # the machine view is optional; the rest of the run goes on without it
            result.machines = None
            _log(state_dir, f"machine view failed: {type(e).__name__}")
    else:  # switch off: no machine view; a leftover file must not keep showing old numbers
        try:
            (state_dir / "machines.json").unlink(missing_ok=True)
        except OSError:
            pass
    return result


def strand_view_enabled() -> bool:
    """The `strand_view.enabled` switch of ~/.claude/software-factory.json (same reader as the hooks)."""
    hooks = str(Path(__file__).resolve().parent.parent.parent / "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    from sf_config import load_config
    return load_config().strand_view.enabled


def _host_rows(cfg: ServerConfig, state_dir: Path, when: datetime, snaps: "dict[str, Snapshot]",
               asked: bool, strands: dict[str, StrandView], collected: list[Project],
               main_listing: list[tuple[str, str]]) -> list[dict]:
    """Memory and brake state per host (this server first) and the hosts marker the watcher reads."""
    from . import projects as projects_mod, slots  # slots imports collect
    reservations = brake.load_reservations(state_dir, when)
    registered = projects_mod.load(state_dir)
    items = [*registered, *(p for p in collected if p.name not in {r.name for r in registered})]
    rows: list[dict] = []
    for name in (cfg.name, *(w.name for w in cfg.workbenches)):
        main = name == cfg.name
        snap = snaps.get(name)
        if main:
            mem, up = brake.parse_meminfo(effects.read_meminfo()), True
        else:
            up = snap is not None and (snap.reachable or snap.fails < 2)
            mem = snap.mem if snap is not None and snap.ok else None
        result = brake.evaluate(cfg, name, mem, reservations, when)
        if not main and asked and not up:
            state = "unreachable"
        elif mem is None:
            state = "unknown"
        else:
            state = "ok" if result.ok else "low"
        open_strands = sum(1 for v in strands.values()
                           if v.state in ("running", "waiting") and (v.host in ("", name) if main else v.host == name))
        if main:
            used = slots.used(cfg, items, name, main_listing)
        else:
            used = slots.used(cfg, items, name, snap.sessions) if snap is not None and snap.ok else None
        rows.append({"name": name, "role": "main" if main else "workbench",
                     "free_gb": None if result.free_gb is None else round(result.free_gb, 1),
                     "total_gb": None if mem is None else round(mem.total_gb, 1),
                     "reserved_gb": result.reserved_gb, "min_free_gb": cfg.min_free_gb,
                     "brake": state, "strands": open_strands,
                     "slots": used, "max_strands": slots.capacity(cfg, name)})
    _save_json(state_dir / "markers" / "hosts.json",
               {r["name"]: {"free_gb": r["free_gb"], "ok": r["brake"] == "ok",
                            "slot": r["slots"] is not None and r["slots"] < r["max_strands"]} for r in rows})
    return rows
