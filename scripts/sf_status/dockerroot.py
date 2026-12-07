"""Warning when a main server keeps docker data on the same disk as `/` (once, until it was fixed and relapses)."""
import os
from datetime import datetime
from pathlib import Path

from . import effects, events
from .config import ServerConfig
from .projects import SYSTEM_STRAND, Project, _log


def same_disk(path: str, root: str = "/") -> bool | None:
    """True if `path` and `root` are on the same device; None if one of them cannot be read."""
    try:
        return os.stat(path).st_dev == os.stat(root).st_dev
    except OSError:
        return None


def check(cfg: ServerConfig, projects: list[Project], state_dir: Path, now: datetime) -> None:
    """Never raises; problems go to run.log."""
    try:
        if cfg.role != "main" or not projects:
            return
        root = effects.docker_root_dir()
        if root is None:
            return
        same = same_disk(root)
        if same is None:
            return
        path = Path(state_dir) / "markers" / "docker-root.json"
        warned = bool(events.load_json(path).get("warned"))
        if same and not warned:
            first = sorted(projects, key=lambda p: p.name)[0]
            events.append(state_dir, first.name, {
                "kind": "notice", "strand": SYSTEM_STRAND, "level": "warning",
                "title": f"Docker data on the system disk on {cfg.name}",
                "text": f"Docker keeps its data in {root}, on the same disk as /. A main server keeps it on a data "
                        f"disk: docs/05-server-setup.md, section \"Docker data on a data disk\"."}, now)
            events.save_json(path, {"warned": True})
        elif not same and warned:
            events.save_json(path, {"warned": False})
    except Exception as e:
        _log(state_dir, f"docker root check failed: {type(e).__name__}: {' '.join(str(e).split())}")
