"""Server settings from the "server" section of ~/.claude/software-factory.json."""
import json
import re
from dataclasses import dataclass, fields
from pathlib import Path

from .events import ID_RE

DEFAULT_STATE_DIR = "~/.claude/software-factory/server"
SUPERVISOR_MODELS = ("haiku", "sonnet", "opus")
ROLES = ("main", "workbench", "local")
REMOTE_RE = re.compile(r"^[A-Za-z0-9_./~][A-Za-z0-9_./~-]*$")  # no leading "-": never an option


@dataclass(frozen=True)
class Workbench:
    name: str
    ssh: str
    project: str
    clone: Path
    remote: str = "sf-status"
    max_strands: int = 4


@dataclass(frozen=True)
class ServerConfig:
    enabled: bool = False
    supervisor: bool = False
    stall_minutes: int = 45
    supervisor_busy_minutes: int = 75
    supervisor_timeout_minutes: int = 30
    supervisor_model: str = "sonnet"
    heavy_slots: int = 2
    max_strands: int = 4
    safety_pass_hours: int = 3
    retry_limit: int = 3
    local_notice_hours: int = 8
    ticket_critical_hours: int = 24
    usage_report: bool = True
    nudge: bool = False  # the watcher may nudge a hung strand or re-deliver a pointer
    auto_compact_window: int = 200000
    state_dir: Path = Path(DEFAULT_STATE_DIR)
    name: str = "local"  # this server's name in the "server" column
    role: str = "local"  # "main" = main server (checks Docker data location), "workbench" = skips the
    # TICKETS.md/RELEASES.md checks the main server runs, "local" = everything else
    min_free_gb: int = 8
    workbenches: tuple[Workbench, ...] = ()


def host_names(cfg: ServerConfig) -> tuple[str, ...]:
    return (cfg.name, *(w.name for w in cfg.workbenches))


def find_workbench(cfg: ServerConfig, name: str) -> Workbench | None:
    return next((w for w in cfg.workbenches if w.name == name), None)


def _expand(value: str, home: Path) -> Path | None:
    if value == "~" or value.startswith("~/"):
        return home / value[2:] if value != "~" else home
    p = Path(value)
    return p if p.is_absolute() else None


def _workbenches(value, own_name: str) -> tuple[Workbench, ...]:
    if not isinstance(value, list):
        return ()
    result: list[Workbench] = []
    seen = {own_name}
    for e in value:
        if not isinstance(e, dict):
            continue
        name, ssh, project = e.get("name"), e.get("ssh"), e.get("project")
        clone, remote = e.get("clone"), e.get("remote", "sf-status")
        ok = (
            isinstance(name, str) and ID_RE.fullmatch(name) and name not in seen
            and isinstance(ssh, str) and ssh and not ssh.startswith("-")
            and not any(c.isspace() for c in ssh)
            and isinstance(project, str) and ID_RE.fullmatch(project)
            and isinstance(clone, str) and Path(clone).is_absolute()
            and isinstance(remote, str) and REMOTE_RE.fullmatch(remote)
        )
        if not ok:
            continue
        seen.add(name)
        limit = e.get("max_strands")
        if not (isinstance(limit, int) and not isinstance(limit, bool) and limit > 0):
            limit = 4
        result.append(Workbench(name, ssh, project, Path(clone), remote, limit))
    return tuple(result)


def _valid(name: str, value, default, home: Path):
    """Return the validated value or None if it is invalid."""
    if name == "role":
        return value if isinstance(value, str) and value in ROLES else None
    if isinstance(default, bool):
        return value if isinstance(value, bool) else None
    if isinstance(default, int):
        ok = isinstance(value, int) and not isinstance(value, bool) and value > 0
        return value if ok else None
    if name == "supervisor_model":
        return value if value in SUPERVISOR_MODELS else None
    if name == "name":
        return value if isinstance(value, str) and ID_RE.fullmatch(value) else None
    if name == "state_dir":
        return _expand(value, home) if isinstance(value, str) and value else None
    return None


def load_server_config(home: Path | None = None) -> ServerConfig:
    if home is None:
        try:
            home = Path.home()
        except (RuntimeError, KeyError, OSError) as e:
            raise ValueError("cannot determine the home folder (HOME unset)") from e
    values: dict = {}
    section: dict = {}
    try:
        data = json.loads((home / ".claude" / "software-factory.json").read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("server"), dict):
            section = data["server"]
    except (OSError, ValueError):
        pass
    defaults = ServerConfig()
    for f in fields(ServerConfig):
        if f.name == "workbenches":
            continue
        default = getattr(defaults, f.name)
        if f.name == "state_dir":
            default = _expand(DEFAULT_STATE_DIR, home)
        value = _valid(f.name, section[f.name], default, home) if f.name in section else None
        values[f.name] = default if value is None else value
    values["workbenches"] = _workbenches(section.get("workbenches"), values["name"])
    return ServerConfig(**values)
