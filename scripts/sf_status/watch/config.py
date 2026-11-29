"""Software-Factory-Watcher settings: the "watcher" section of ~/.claude/software-factory.json.

Standard library only. Never raises: every invalid field falls back to its default
or the entry is dropped, and one German line per case lands in `problems`.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from sf_status.events import ID_RE

DEFAULT_INTERVAL = 120
DEFAULT_SSH = "ssh"
DEFAULT_SSH_TIMEOUT = 90
DEFAULT_REMOTE = "sf-status"
DEFAULT_PERSON = "human"
PERSON_RE = re.compile(r"^[A-Za-z][A-Za-z .-]{0,39}$")  # same as `--by` of the server CLI
REMOTE_RE = re.compile(r"^[A-Za-z0-9_./~-]+$")


@dataclass(frozen=True)
class Server:
    name: str
    target: str
    remote: str = DEFAULT_REMOTE


@dataclass(frozen=True)
class WatchProject:
    name: str
    server: str
    clone: Path | None


@dataclass(frozen=True)
class WatchConfig:
    interval_seconds: int = DEFAULT_INTERVAL
    ssh: str = DEFAULT_SSH
    ssh_timeout_seconds: int = DEFAULT_SSH_TIMEOUT
    servers: tuple[Server, ...] = ()
    projects: tuple[WatchProject, ...] = ()
    state_dir: Path = Path.home() / ".claude" / "software-factory" / "watcher"
    problems: tuple[str, ...] = ()
    person: str = DEFAULT_PERSON


def _id(value) -> bool:
    return isinstance(value, str) and bool(ID_RE.fullmatch(value))


def _target(value) -> bool:
    return (isinstance(value, str) and bool(value) and not value.startswith("-")
            and not any(c.isspace() for c in value))


def _positive_int(section: dict, key: str, default: int, problems: list[str]) -> int:
    if key not in section:
        return default
    v = section[key]
    if type(v) is int and v > 0:
        return v
    problems.append(f"watcher.{key}: ung\u00fcltig, Standard {default} verwendet")
    return default


def _servers(raw, problems: list[str]) -> tuple[Server, ...]:
    out: list[Server] = []
    if raw is None:
        return ()
    if not isinstance(raw, list):
        problems.append("watcher.servers: keine Liste, ignoriert")
        return ()
    for i, item in enumerate(raw):
        where = f"watcher.servers[{i}]"
        if not isinstance(item, dict):
            problems.append(f"{where}: kein Objekt, verworfen")
            continue
        name, target = item.get("name"), item.get("target")
        remote = item.get("remote", DEFAULT_REMOTE)
        if not _id(name):
            problems.append(f"{where}: ung\u00fcltiger Name, verworfen")
        elif not _target(target):
            problems.append(f"{where}: ung\u00fcltiges Ziel (target), verworfen")
        elif not (isinstance(remote, str) and REMOTE_RE.fullmatch(remote)):
            problems.append(f"{where}: ung\u00fcltiger Befehl (remote), verworfen")
        elif any(s.name == name for s in out):
            problems.append(f"{where}: Server '{name}' doppelt, verworfen")
        else:
            out.append(Server(name, target, remote))
    return tuple(out)


def _expand(value: str, home: Path) -> Path | None:
    # By hand against home, not expanduser, so tests stay isolated.
    if value == "~":
        return home
    if value.startswith("~/"):
        return home / value[2:].lstrip("/")
    p = Path(value)
    return p if p.is_absolute() else None


def _projects(raw, servers: tuple[Server, ...], home: Path,
              problems: list[str]) -> tuple[WatchProject, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        problems.append("watcher.projects: keine Liste, ignoriert")
        return ()
    known = {s.name for s in servers}
    out: list[WatchProject] = []
    for i, item in enumerate(raw):
        where = f"watcher.projects[{i}]"
        if not isinstance(item, dict):
            problems.append(f"{where}: kein Objekt, verworfen")
            continue
        name, server, clone = item.get("name"), item.get("server"), item.get("clone")
        if not _id(name):
            problems.append(f"{where}: ung\u00fcltiger Name, verworfen")
            continue
        if not isinstance(server, str) or server not in known:
            problems.append(f"{where}: unbekannter Server '{server}'")
            continue
        path = None
        if clone is not None:
            path = _expand(clone, home) if isinstance(clone, str) and clone else None
            if path is None:
                problems.append(f"{where}.clone: kein absoluter Pfad, ignoriert")
        out.append(WatchProject(name, server, path))
    return tuple(out)


def load_watch_config(home: Path | None = None) -> WatchConfig:
    home_dir = home if home is not None else Path.home()
    base = home_dir / ".claude"
    state_dir = base / "software-factory" / "watcher"
    data: dict = {}
    try:
        loaded = json.loads((base / "software-factory.json").read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, ValueError):
        pass
    if "watcher" not in data:
        return WatchConfig(state_dir=state_dir)
    section = data["watcher"]
    if not isinstance(section, dict):
        return WatchConfig(state_dir=state_dir,
                           problems=("watcher: kein Objekt, Standardwerte verwendet",))
    problems: list[str] = []
    interval = _positive_int(section, "interval_seconds", DEFAULT_INTERVAL, problems)
    timeout = _positive_int(section, "ssh_timeout_seconds", DEFAULT_SSH_TIMEOUT, problems)
    ssh = section.get("ssh", DEFAULT_SSH)
    if not (isinstance(ssh, str) and ssh and not ssh.startswith("-")):
        problems.append(f"watcher.ssh: ung\u00fcltig, Standard '{DEFAULT_SSH}' verwendet")
        ssh = DEFAULT_SSH
    servers = _servers(section.get("servers"), problems)
    projects = _projects(section.get("projects"), servers, home_dir, problems)
    person = section.get("person", DEFAULT_PERSON)
    if not (isinstance(person, str) and PERSON_RE.fullmatch(person)):
        problems.append(f"watcher.person: ung\u00fcltig, Standard '{DEFAULT_PERSON}' verwendet")
        person = DEFAULT_PERSON
    return WatchConfig(interval, ssh, timeout, servers, projects, state_dir, tuple(problems), person)
