"""Strand slots per server: capacity, running strands and whether one more may start."""
import dataclasses
import os

from . import collect
from .config import ServerConfig, find_workbench
from .projects import Project


def capacity(cfg: ServerConfig, host: str) -> int:
    """max_strands of the main server or of the workbench `host`; 0 for an unknown host."""
    if host == cfg.name:
        return cfg.max_strands
    wb = find_workbench(cfg, host)
    return wb.max_strands if wb else 0


def used(cfg: ServerConfig, items: list[Project], host: str, listing: list[tuple[str, str]]) -> int:
    """Running strands on `host`: all projects on the main server, the workbench's project on a workbench."""
    state_dir = cfg.state_dir
    if host == cfg.name:
        # tmux reports resolved paths; a registration made with a symlinked folder must still match
        items = [dataclasses.replace(p, folder=os.path.realpath(p.folder)) for p in items]
        return sum(len(collect.running_strand_sessions(items, p.name, state_dir, listing)) for p in items)
    wb = find_workbench(cfg, host)
    if wb is None:
        return 0
    project = next((p for p in items if p.name == wb.project), None)
    if project is None:
        return 0
    remote = dataclasses.replace(project, folder=str(wb.clone))
    return len(collect.running_strand_sessions([remote], project.name, state_dir, listing))


def free(cfg: ServerConfig, items: list[Project], host: str, listing: list[tuple[str, str]] | None,
         extra: int = 0) -> bool:
    """True if `host` has a free slot; an unknown listing (host not reachable) is never free."""
    if listing is None:
        return False
    return used(cfg, items, host, listing) < capacity(cfg, host) + extra
