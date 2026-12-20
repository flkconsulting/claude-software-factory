"""Push of the planning repository after an approval (project setting `push_plan`, off by default).

`sf-status` commits approvals locally; with the switch on, `run` also pushes them, so that other clones see them.
Only a planning repository of its own (never the code repository), only its checked-out branch, only a
fast-forward, only commits made by sf-status itself, never with force. The pre-push hook (gitleaks) runs as usual.
"""
import re
from datetime import datetime
from pathlib import Path

from . import effects, events, plan_edit
from .projects import SYSTEM_STRAND, Project, has_gitleaks_pre_push

FAIL_LIMIT = 5  # runs in a row until the one notice
AUTHOR = "sf-status@localhost"


def _folder(project: Project) -> Path:
    return plan_edit.location(project)[1]


def _out(folder: Path, *args: str, timeout: int = 30) -> str | None:
    r = effects.git(folder, *args, timeout=timeout)
    return r.stdout.strip() if r is not None and r.returncode == 0 else None


def _common_dir(folder: Path) -> Path | None:
    """The git directory shared by all worktrees: equal for two folders of the same repository."""
    out = _out(folder, "rev-parse", "--git-common-dir")
    return (Path(folder) / out).resolve() if out else None


def _same_repository(a: Path, b: Path) -> bool:
    """Two clones of one repository: same origin or a common first commit."""
    def origin(folder: Path) -> str:
        url = (_out(folder, "remote", "get-url", "origin") or "").lower().rstrip("/").removesuffix(".git")
        return re.sub(r"^(?:[a-z+]+://)?(?:[^@/]*@)?([^:/]+)[:/]+", r"\1/", url)

    def roots(folder: Path) -> set[str]:
        return set((_out(folder, "rev-list", "--max-parents=0", "HEAD") or "").split())
    return bool(origin(a) and origin(a) == origin(b)) or bool(roots(a) & roots(b))


def check(project: Project) -> str | None:
    """Why this project must not push its planning repository; None if it may."""
    folder = _folder(project)
    plan, code = _common_dir(folder), _common_dir(Path(project.folder))
    if plan is None:
        return "the wave plan is not in a readable git repository"
    if code is None or plan == code:
        return "the wave plan lies in the code repository; only a planning repository of its own is pushed"
    if _same_repository(folder, Path(project.folder)):
        return "the planning repository is a clone of the code repository"
    if not _out(folder, "symbolic-ref", "--short", "HEAD"):
        return "the planning repository has no branch checked out"
    if not _out(folder, "remote", "get-url", "origin"):
        return "the planning repository has no remote origin"
    top = _out(folder, "rev-parse", "--show-toplevel")
    if not top or not has_gitleaks_pre_push(Path(top)):
        return "the planning repository has no executable pre-push hook containing gitleaks"
    return None


def pull(project: Project) -> None:
    """Fast-forward the planning repository before an approval is written; silent, the approval never depends on it."""
    if not project.push_plan:
        return
    folder = _folder(project)
    branch = _out(folder, "symbolic-ref", "--short", "HEAD")
    if branch and _fetch(folder, branch):
        _out(folder, "merge", "--ff-only", "--quiet", f"refs/remotes/origin/{branch}")


def _fetch(folder: Path, branch: str) -> bool:
    return _out(folder, "fetch", "--quiet", "origin", f"refs/heads/{branch}:refs/remotes/origin/{branch}") is not None


def _push(project: Project) -> str | None:
    """None: nothing to push or pushed; else the reason."""
    folder = _folder(project)
    waiting = _out(folder, "log", "--format=%ae", "HEAD", "--not", "--remotes=origin")
    if waiting is not None and AUTHOR not in waiting.splitlines():
        return None  # no approval waits
    branch = _out(folder, "symbolic-ref", "--short", "HEAD")
    if not branch:
        return "no branch checked out"
    remote = f"refs/remotes/origin/{branch}"
    ahead = _out(folder, "log", "--format=%ae", f"{remote}..HEAD")
    if ahead is None:
        return f"origin/{branch} is unknown here"
    if not ahead:
        return None
    reason = check(project)
    if reason:
        return reason
    if set(ahead.splitlines()) != {AUTHOR}:
        return "other commits that are not pushed yet lie on the branch"
    if not _fetch(folder, branch):
        return "fetch failed"
    if _out(folder, "merge-base", "--is-ancestor", remote, "HEAD") is None:
        return f"origin/{branch} has commits that are missing here"
    if _out(folder, "push", "origin", f"HEAD:refs/heads/{branch}", timeout=90) is None:
        return "push refused"
    return None


def run(items: list[Project], state_dir: Path, now: datetime, log) -> None:
    """Push waiting approvals of every project with the switch on; retried on each run, never raises."""
    path = Path(state_dir) / "markers" / "plan_push.json"
    marker = events.load_json(path)
    before = dict(marker)
    for p in items:
        if not p.push_plan:
            marker.pop(p.name, None)
            continue
        try:
            reason = _push(p)
        except Exception as e:  # noqa: BLE001 - a failing push must not stop the run
            reason = f"{type(e).__name__}: {e}"
        if reason is None:
            marker.pop(p.name, None)
            continue
        n = marker.get(p.name) if isinstance(marker.get(p.name), int) else 0
        marker[p.name] = n + 1
        log(state_dir, f"plan push {p.name}: {reason}")
        if n + 1 == FAIL_LIMIT:
            try:
                events.append(Path(state_dir), p.name, {
                    "kind": "notice", "strand": SYSTEM_STRAND, "level": "warning",
                    "title": "approval not pushed",
                    "text": f"An approval is committed on this server only: {reason}. It counts here; other "
                            "clones of the planning repository do not see it. Each run tries again."}, now)
            except (OSError, ValueError):
                marker[p.name] = n  # the notice comes with the next try
    if marker != before:
        try:
            events.save_json(path, marker)
        except OSError as e:
            log(state_dir, f"plan push: marker not written: {e}")
