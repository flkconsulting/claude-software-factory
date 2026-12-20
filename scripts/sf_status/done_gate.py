"""Checks behind the Stop hook's "done" gate: report file present and branch pushed.

Standard library plus sf_status.events. Git runs in the strand's cwd with a timeout and
never fetches; any Git trouble raises GateError (the hook then fails open).
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from sf_status import events


class GateError(Exception):
    pass


TAIL_BYTES = 65536


def last_own_report(state_dir: Path, project: str, strand: str) -> dict | None:
    """Last report of the strand within the last TAIL_BYTES of the events file (the gate runs inside a 5 s hook)."""
    items = _tail(events.events_file(state_dir, project))
    mine = [e for e in items if e.get("kind") == "report" and e.get("strand") == strand]
    return mine[-1] if mine else None


def _tail(path: Path) -> list[dict]:
    try:
        with open(path, "rb") as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - TAIL_BYTES))
            data = f.read()
            if size > TAIL_BYTES:
                data = data[data.find(b"\n") + 1:]  # drop the cut first line
    except OSError:
        return []
    out = []
    for line in data.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def _git(cwd: Path, deadline: float, *args: str) -> tuple[int, str]:
    left = deadline - time.monotonic()
    if left <= 0:
        raise GateError(f"git {args[0]}: time budget used up")
    try:
        done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                              timeout=left)
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise GateError(f"git {args[0]}: {type(exc).__name__}") from exc
    return done.returncode, done.stdout.strip()


def problems(state_dir: Path, project: str, strand: str, cwd: Path,
             timeout_s: float = 2.5) -> list[str]:
    """timeout_s is the total budget for all Git calls (the hook itself is limited to 5 s)."""
    deadline = time.monotonic() + timeout_s
    out: list[str] = []
    rel = f"reports/{project}/{strand}.md"
    try:
        text = (Path(state_dir) / rel).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        out.append(f"report file missing: {rel}")
    except OSError as exc:
        raise GateError(f"report file: {type(exc).__name__}") from exc
    else:
        first = text.splitlines()[0] if text.splitlines() else ""
        if not first.endswith(" DONE"):
            out.append('first line of the report does not end with " DONE"')

    code, head = _git(cwd, deadline, "rev-parse", "HEAD")
    if code != 0:
        raise GateError("git rev-parse HEAD failed")
    code, upstream = _git(cwd, deadline, "rev-parse", "@{u}")
    if code == 0 and upstream == head:
        return out
    tracked = code == 0
    code, branch = _git(cwd, deadline, "rev-parse", "--abbrev-ref", "HEAD")
    if code == 0 and branch != "HEAD":  # a push without -u sets no upstream, but it does move this ref
        code, pushed = _git(cwd, deadline, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}")
        if code == 0 and pushed == head:
            return out
    out.append("branch not pushed: HEAD differs from @{u}" if tracked else "branch has no upstream")
    return out
