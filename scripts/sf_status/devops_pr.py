"""Pull requests for the customer: draft first, publish only after the owner's vote. Never completes a PR."""
import contextlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import devops_guard

try:  # Windows (the Watcher) has no fcntl; the wake-up and `pr create` run on the POSIX server only
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

APPROVING = (5, 10)  # approved with suggestions, approved
OPEN_THREAD = ("active", "pending")
_PIPELINE_BAD = ("failed", "error")


class PrError(Exception):
    """Refusal or usage problem; code 1 = refused/failed, 2 = usage or unknown target."""

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


@dataclass
class PrStatus:
    votes: dict[str, int] = field(default_factory=dict)
    open_threads: list[int] = field(default_factory=list)
    pipeline: str = "none"


def _read(path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise PrError(f"cannot read {path}: {type(e).__name__}", 2) from None


TARGET_RE = re.compile(r"feature/v\d+\.\d+")  # own-org: PRs go to a version branch (fullmatch)


def _own_org(client) -> bool:
    """Mode of the client's settings; missing settings count as customer (strict)."""
    return bool(getattr(getattr(client, "s", None), "own_org", False))


def _guard(client, *texts: str) -> None:
    if _own_org(client):  # own-org: no customer in the loop, D-/Q-/F- numbers are fine
        return
    reasons = [r for t in texts for r in devops_guard.check_internals(t)]
    if reasons:
        raise PrError("rejected, nothing sent: " + "; ".join(dict.fromkeys(reasons)), 1)


def create(project, client, source: str, ticket: str | None, title: str, body_file: Path,
           target: str | None = None) -> dict:
    """Draft PR, no reviewer. customer: to main, title 'AB#<id> <title>', ticket required, no target.

    own-org: to the version branch `target` (feature/vX.Y, required), ticket optional (then AB#<id>).
    """
    own = _own_org(client)
    if own:
        if target is None or TARGET_RE.fullmatch(target) is None:
            raise PrError(f"mode own-org needs --target feature/vX.Y, got {target!r}", 2)
    elif target is not None:
        raise PrError("--target is only allowed with mode own-org; customer PRs go to main", 2)
    m = re.fullmatch(r"(?:T-)?(\d+)", ticket or "")
    if m is None and (ticket is not None or not own):
        raise PrError(f"ticket {ticket!r} must look like T-<id>", 2)
    body = _read(body_file)
    _guard(client, title, body, source)
    items = None
    if m is not None:
        title, items = f"AB#{m.group(1)} {title}", [int(m.group(1))]
    extra = {"target": target} if own else {}  # customer: the client's default target main
    return client.create_pr(source, title, body, True, work_item_ids=items, **extra)


def franks_approval(pr: dict, owner_id: str) -> tuple[bool, str]:
    """(approved, reason). Azure resets votes to 0 on a new push, so 0 also means 'not yet or reset'."""
    reviewers = pr.get("reviewers") or []
    mine = next((r for r in reviewers if r.get("id") == owner_id), None)
    if mine is None:
        return False, "no vote of the owner yet (a vote of another identity does not count)"
    vote = mine.get("vote", 0)
    if vote in APPROVING:
        return True, "approved"
    if vote == 0:
        return False, "owner vote is 0: no vote yet, or reset by a new push; vote again"
    if vote == -10:
        return False, "owner rejected the pull request"
    if vote == -5:
        return False, "owner set 'waiting for author'"
    return False, f"owner vote {vote} is not an approval"


def _pipeline(statuses: list[dict]) -> str:
    latest: dict[tuple, dict] = {}
    for s in statuses:
        ctx = s.get("context") or {}
        key = (ctx.get("genre", ""), ctx.get("name", ""))
        old = latest.get(key)
        if old is None or (s.get("creationDate") or "", s.get("id") or 0) >= (old.get("creationDate") or "", old.get("id") or 0):
            latest[key] = s
    states = [s.get("state") for s in latest.values() if s.get("state") != "notApplicable"]
    if not states:
        return "none"
    if any(x in _PIPELINE_BAD for x in states):
        return "failed"
    if any(x != "succeeded" for x in states):
        return "pending"
    return "succeeded"


def status(client, pr_id: int) -> PrStatus:
    pr = client.pr(pr_id)
    threads = [t for t in client.threads(pr_id)
               if t.get("status") in OPEN_THREAD and not t.get("isDeleted")
               and any(c.get("commentType") != "system" for c in (t.get("comments") or [{}]))]
    return PrStatus(votes={r["id"]: r.get("vote", 0) for r in pr.get("reviewers") or [] if "id" in r},
                    open_threads=[int(t["id"]) for t in threads],
                    pipeline=_pipeline(client.pr_statuses(pr_id)))


def publish(project, client, pr_id: int) -> dict:
    """Take the PR out of draft, only with the owner's current approval; customer: also set the customer reviewer."""
    pr = client.pr(pr_id)
    if not pr.get("isDraft"):
        raise PrError(f"PR {pr_id} is not a draft", 1)
    ok, why = franks_approval(pr, client.s.owner_id)
    if not ok:
        raise PrError(f"publish refused: {why}", 1)
    _guard(client, pr.get("title") or "", pr.get("description") or "")
    if not _own_org(client) and client.s.customer_reviewer:  # own-org: no customer to ask
        client.add_reviewer(pr_id, client.s.customer_reviewer)
    return client.publish_pr(pr_id)


def reply(client, pr_id: int, thread_id: int, text_file: Path) -> dict:
    text = _read(text_file)
    _guard(client, text)
    if int(thread_id) not in {int(t["id"]) for t in client.threads(pr_id)}:
        raise PrError(f"thread {thread_id} does not exist in PR {pr_id}", 2)
    return client.reply(pr_id, thread_id, text)


def new_events(prev: dict, now: PrStatus) -> list[str]:
    """New open threads ('thread:<id>') and a pipeline that just failed ('pipeline-failed')."""
    seen = set(prev.get("open_threads", []))
    events = [f"thread:{i}" for i in now.open_threads if i not in seen]
    if now.pipeline == "failed" and prev.get("pipeline") != "failed":
        events.append("pipeline-failed")
    return events


# Watched pull requests (ruling R20): <state_dir>/devops/<project>.prs.json =
# {"<pr_id>": {"open_threads": [...], "pipeline": "...", "owner_vote": n, "source_branch": "..."}}; written by `pr create` and the wake commit.
def _prs_path(state_dir, project: str) -> Path:
    from .events import valid_id
    if not valid_id(project):
        raise ValueError("invalid project name")
    return Path(state_dir) / "devops" / f"{project}.prs.json"


def load_prs(state_dir, project: str) -> dict:
    try:
        data = json.loads(_prs_path(state_dir, project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if str(k).isdigit() and isinstance(v, dict)}


@contextlib.contextmanager
def prs_lock(state_dir, project: str):
    """Exclusive lock around a read-modify-write of the watch store (sidecar file, released on close)."""
    if fcntl is None:
        raise RuntimeError("the watch store needs a POSIX server (fcntl)")
    path = _prs_path(state_dir, project).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def merge_prs(state_dir, project: str, queried, new_store: dict) -> None:
    """Write the result of a wake-up query without losing PRs added meanwhile: only the queried IDs are replaced."""
    with prs_lock(state_dir, project):
        current = load_prs(state_dir, project)
        merged = {k: v for k, v in current.items() if k not in queried}
        merged.update(new_store)
        save_prs(state_dir, project, merged)


def save_prs(state_dir, project: str, prs: dict) -> None:
    path = _prs_path(state_dir, project)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(prs, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def snapshot(st: PrStatus, owner_id: str) -> dict:
    return {"open_threads": sorted(st.open_threads), "pipeline": st.pipeline, "owner_vote": st.votes.get(owner_id, 0)}


def record(state_dir, project: str, client, pr_id: int, source: str = "") -> None:
    """Put a new PR under watch with its current state, so that nothing fires at once.

    If the state cannot be read now, a new PR is taken as empty (no threads, no pipeline, no vote).
    """
    try:
        state = snapshot(status(client, pr_id), client.s.owner_id)
    except Exception:  # the PR exists already; a failed first look must not hide that
        state = {"open_threads": [], "pipeline": "none", "owner_vote": 0}
    if source:
        state["source_branch"] = source  # the supervisor wakes the strand that works on this branch
    with prs_lock(state_dir, project):
        prs = load_prs(state_dir, project)
        prs[str(int(pr_id))] = state
        save_prs(state_dir, project, prs)
