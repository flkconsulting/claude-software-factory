"""Writing the wave plan: the one pattern shared by the train and the approvals.

check clean -> write -> commit locally (never push) -> on a failed commit put the original bytes back.
"""
from pathlib import Path

from . import effects
from .projects import Project

DIRTY = "wave plan has local changes"
UNCHECKED = "wave plan state cannot be checked"
UNWRITABLE = "wave plan cannot be written"
COMMIT_FAILED = "commit failed"


def check_clean(project: Project) -> str | None:
    """None if the wave plan has no uncommitted change; else the reason."""
    clean = effects.git_path_clean(Path(project.folder), project.wave_plan)
    if clean is True:
        return None
    return DIRTY if clean is False else UNCHECKED


def write_and_commit(project: Project, new_text: str, original: bytes, message: str) -> str | None:
    """Write `new_text` into the wave plan and commit that file only. None on success, else the reason.

    A failed write or commit puts `original` back; a failed clean check touches nothing."""
    reason = check_clean(project)
    if reason is not None:
        return reason
    path = Path(project.folder) / project.wave_plan
    try:
        path.write_bytes(new_text.encode("utf-8"))
    except OSError:
        _restore(path, original)  # a partial write must not stay
        return UNWRITABLE
    if not effects.git_commit_path(Path(project.folder), project.wave_plan, message):
        _restore(path, original)
        return COMMIT_FAILED
    return None


def _restore(path: Path, original: bytes) -> None:
    try:
        path.write_bytes(original)
    except OSError:
        pass
