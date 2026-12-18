"""Create the git worktree of a strand, on this server or on a workbench (over ssh)."""
import shlex
import sys

from . import effects, events
from .config import ServerConfig, find_workbench
from .projects import Project, main_only

EXIT_NO_BASE = 3


def worktree_script(folder: str, worktree: str, branch: str, base: str) -> str:
    """POSIX sh that makes `worktree` for `branch`: an existing worktree stays as it is, an existing local branch
    is checked out without -b, otherwise the branch starts at origin/<base> (exit 3 if that does not exist), which is not its upstream.
    Every value goes through shlex.quote and is only used as a quoted variable."""
    return "\n".join([
        f"F={shlex.quote(folder)}; WT={shlex.quote(worktree)}; BR={shlex.quote(branch)}; BASE={shlex.quote(base)}",
        'case "$BR" in -*) echo "invalid branch name" >&2; exit 2;; esac',
        'case "$BASE" in -*) echo "invalid base branch name" >&2; exit 2;; esac',
        'git -C "$F" fetch origin || { echo "git fetch origin failed in $F" >&2; exit 4; }',
        'if [ -d "$WT" ]; then exit 0; fi',
        'if git -C "$F" show-ref --verify --quiet "refs/heads/$BR"; then',
        '  exec git -C "$F" worktree add "$WT" "$BR"',
        "fi",
        'if ! git -C "$F" show-ref --verify --quiet "refs/remotes/origin/$BASE"; then',
        f'  echo "origin/$BASE does not exist" >&2; exit {EXIT_NO_BASE}',
        "fi",
        'exec git -C "$F" worktree add --no-track -b "$BR" "$WT" "origin/$BASE"',
    ])


def _fail(message: str) -> tuple[int, str]:
    print(f"sf-status: {message}", file=sys.stderr)
    return 1, ""


def prepare(cfg: ServerConfig, project: Project, host: str | None, short: str, branch: str,
            base: str) -> tuple[int, str]:
    """(exit code, worktree path '<folder>-<short>'); the folder is the project folder here or the clone on a
    workbench. An empty `base` means the main branch of the project."""
    if not events.valid_id(short):
        return _fail(f"invalid strand name {short!r}")
    if not events.BRANCH_RE.fullmatch(branch):
        return _fail(f"invalid branch name {branch!r}")
    base = base or project.main_branch
    if not events.BRANCH_RE.fullmatch(base):
        return _fail(f"invalid base branch name {base!r}")
    wb = None
    if host is not None and host != cfg.name:
        wb = find_workbench(cfg, host)
        if wb is None or wb.project != project.name:
            return _fail(f"{host!r} is not a workbench of project {project.name!r}")
        if main_only(project):
            return _fail(f"strands of project {project.name!r} run on {cfg.name} only: ticket source azure-devops, and the access to its code in Azure Repos is only there")
    folder = str(wb.clone) if wb else project.folder.rstrip("/")
    worktree = f"{folder}-{short}"
    script = worktree_script(folder, worktree, branch, base)
    result = effects.ssh(wb.ssh, "sh -c " + shlex.quote(script), 120) if wb else effects.run_sh(script)
    if result is None:
        return _fail(f"cannot prepare the worktree{' on ' + wb.name if wb else ''}: no answer")
    code, _, err = result
    if code != 0:
        if err.strip():
            print(err.rstrip(), file=sys.stderr)
        return code, ""
    return 0, worktree
