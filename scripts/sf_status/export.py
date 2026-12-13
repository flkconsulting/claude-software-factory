"""`sf-status export`: what another server needs from this one (events, reports, stall signals, memory).

Read only. The other server pulls it over ssh; no raw pane or transcript text leaves this server."""
import dataclasses
import json
from pathlib import Path

from . import brake, collect, effects, events, machines, stall, strand_files
from .config import ServerConfig
from .projects import Project, _log

REPORT_MAX = 65536  # bytes per report file
TRUNCATED = "[truncated by export]"
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _version() -> str:
    try:
        data = json.loads((Path(__file__).resolve().parents[2] / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        version = data.get("version") if isinstance(data, dict) else None
        return version if isinstance(version, str) and version else "unknown"
    except (OSError, ValueError):
        return "unknown"


VERSION = _version()


def _cut_report(data: bytes) -> str:
    if len(data) <= REPORT_MAX:
        return data.decode("utf-8", errors="replace")
    room = REPORT_MAX - len(TRUNCATED) - 1  # the marker line and the newline before it
    head = data[:room]
    nl = head.rfind(b"\n")
    if nl > 0:
        head = head[:nl]  # cut at a line border; the first line stays whole
    text = head.decode("utf-8", errors="ignore")  # a cut inside a character drops its rest
    return f"{text}\n{TRUNCATED}"


def _reports(state_dir: Path, project: str) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        files = sorted((state_dir / "reports" / project).glob("*.md"))
    except OSError:
        return out
    for f in files:
        if not events.valid_id(f.stem):
            continue
        try:
            with open(f, "rb") as fh:
                data = fh.read(REPORT_MAX + 1)
        except OSError:
            continue
        out[f.stem] = _cut_report(data)
    return out


def _events(state_dir: Path, project: str, since: int) -> tuple[list[dict], int, bool]:
    try:
        size = events.events_file(state_dir, project).stat().st_size
    except FileNotFoundError:
        size = 0
    except OSError:
        return [], max(since, 0), False
    reset = since > size
    got, offset = events.read(state_dir, project, 0 if reset else since)
    return got, offset, reset


def _known(project: Project, clone: Path | None) -> list[Project]:
    return [project] + ([dataclasses.replace(project, folder=str(clone))] if clone is not None else [])


def _signals(project: Project, sessions: list[tuple[str, str]], state_dir: Path, clone: Path | None = None) -> dict[str, dict]:
    """Signals of the strand sessions; `clone` is the clone path the main server knows (it may name the worktrees
    while this server registered the project under another spelling, e.g. the real folder of a symlink)."""
    known = _known(project, clone)
    out: dict[str, dict] = {}
    files = strand_files.load(Path(state_dir))
    now = effects.now()
    for name, (owner, strand) in collect.strand_sessions(known, sessions).items():
        if owner != project.name or strand is None or strand == collect.SUPERVISOR_STRAND:
            continue
        pane = effects.capture_pane(name)
        out[name] = {"pane_hash": stall.pane_hash(pane) if pane is not None else None,
                     "last_message": effects.last_transcript_message(name),
                     "children": effects.child_process_names(name),
                     "helpers": machines.helper_count(files, owner, strand, now)}
    return out


def _mem() -> dict | None:
    text = effects.read_meminfo()
    mem = brake.parse_meminfo(text) if text is not None else None
    return {"total_kb": mem.total_kb, "available_kb": mem.available_kb} if mem else None


def build(cfg: ServerConfig, project: Project, since: int, clone: Path | None = None) -> dict:
    state_dir = Path(cfg.state_dir)
    got, offset, reset = _events(state_dir, project.name, since)
    sessions = effects.tmux_sessions()
    out = {
        "version": VERSION,
        "now": effects.now().strftime(TIME_FORMAT),
        "project": project.name,
        "offset": offset,
        "reset": reset,
        "events": got,
        "reports": _reports(state_dir, project.name),
        "sessions": [{"name": n, "path": p} for n, p in sessions],
        "signals": _signals(project, sessions, state_dir, clone),
        "mem": _mem(),
    }
    try:
        out["machine"] = machines.local(cfg, _known(project, clone), state_dir, sessions, effects.now())
    except Exception as e:  # optional part; an older or broken view must not fail the pickup
        _log(state_dir, f"export machine failed: {type(e).__name__}")
    return out
