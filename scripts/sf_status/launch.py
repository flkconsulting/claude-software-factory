"""Start a work strand in tmux and deliver follow-ups to it."""
import dataclasses
import os
import shlex
import sys
import time
from datetime import datetime
from pathlib import Path

from . import brake, collect, effects, events, pane, train
from .config import ServerConfig
from .projects import Project, project_for_path

MODELS = ("haiku", "sonnet", "opus")
FOLLOWUP_HEADING = "## Follow-up "
DELIVER_POLL_S = 1.0
# A strand must not inherit the session-identity variables of the supervisor or an outer Claude Code session
# (fixed names, see effects.SESSION_ENV_NAMES); auth, provider and config variables are kept.
CLEAN_ENV = "unset " + " ".join(effects.SESSION_ENV_NAMES) + "; "


def _fail(message: str) -> int:
    print(f"sf-status: {message}", file=sys.stderr)
    return 1


def _start_file(cfg: ServerConfig, project: Project, short: str) -> Path:
    return Path(cfg.state_dir) / "start" / project.name / f"{short}.md"


def followup_pointer(cfg: ServerConfig, project: Project, strand: str, seq: int) -> str:
    """The line typed into a strand; its full text stays in the start file."""
    return f"Read follow-up {seq} in {_start_file(cfg, project, strand)}."


def _release(state_dir: Path, host: str) -> None:
    try:
        brake.release(state_dir, host, effects.now())
    except OSError:
        pass  # the reservation expires by itself after brake.RESERVE_MINUTES


def launch(cfg: ServerConfig, project: Project, short: str, model: str, worktree: Path, topic: str) -> int:
    if not events.valid_id(short):
        return _fail(f"invalid strand name {short!r}")
    if model not in MODELS:
        return _fail(f"model must be one of {', '.join(MODELS)}")
    start_file = _start_file(cfg, project, short)
    if not start_file.is_file():
        return _fail(f"start file {start_file} does not exist")
    worktree = Path(worktree)
    if not worktree.is_dir():
        return _fail(f"worktree {worktree} does not exist")
    worktree = Path(os.path.realpath(worktree))
    # registrations made before real paths were stored may hold a symlinked folder
    project = dataclasses.replace(project, folder=os.path.realpath(project.folder))
    if worktree == Path(project.folder):
        return _fail(f"worktree {worktree} is the main checkout of project {project.name!r}; "
                     f"use a separate worktree ({project.folder}-{short})")
    if project_for_path([project], worktree) != project.name:
        return _fail(f"worktree {worktree} does not belong to project {project.name!r}")
    session = f"{project.name}-{short}"
    live = effects.tmux_sessions()
    running = collect.running_strand_sessions([project], project.name, Path(cfg.state_dir), live)
    if session in [name for name, _ in live]:
        return _fail(f"tmux session {session} already exists")
    if short.startswith(train.TRAIN_PREFIX):
        others = [s for s in train.open_train_strands(project, Path(cfg.state_dir), live) if s != short]
        if others:
            return _fail(f"a train strand is already running ({others[0]})")
    if len(running) >= cfg.max_strands:
        return _fail(f"project {project.name!r} already has {len(running)} running strands (max_strands {cfg.max_strands})")
    state_dir = Path(cfg.state_dir)
    try:
        with brake.start_lock(state_dir):
            at = effects.now()
            result = brake.evaluate(cfg, cfg.name, brake.parse_meminfo(effects.read_meminfo()),
                                    brake.load_reservations(state_dir, at), at)
            if result.ok:
                brake.reserve(state_dir, cfg.name, at)
    except (OSError, RuntimeError) as e:
        return _fail(f"memory brake failed: {e}")
    if not result.ok:
        print(f"sf-status: {result.reason}", file=sys.stderr)
        return brake.EXIT_WAIT
    prompt = f"Read {start_file} and carry out the task completely."
    command = (f"{CLEAN_ENV}CLAUDE_CODE_AUTO_COMPACT_WINDOW={int(cfg.auto_compact_window)} claude -n {shlex.quote(short)} "
               f"--model {model} --permission-mode auto {shlex.quote(prompt)}; exec bash")
    if not effects.tmux_new_session(session, str(worktree), command):
        _release(state_dir, cfg.name)
        return _fail(f"cannot start tmux session {session}")
    try:
        events.append(Path(cfg.state_dir), project.name,
                      {"kind": "start", "strand": short, "topic": topic, "model": model,
                       "text": f"Strand started in tmux session {session} with model {model}."})
    except (OSError, ValueError) as e:
        _release(state_dir, cfg.name)
        return _fail(f"strand started but the start event was not written: {e}")
    return 0


def deliver(cfg: ServerConfig, project: Project, strand: str, text: str, wait_s: float = 20) -> int:
    if not events.valid_id(strand):
        return _fail(f"invalid strand name {strand!r}")
    start_file = _start_file(cfg, project, strand)
    if not start_file.is_file():
        return _fail(f"start file {start_file} does not exist")
    session = f"{project.name}-{strand}"
    if session not in [name for name, _ in effects.tmux_sessions()]:
        return _fail(f"tmux session {session} does not exist")
    try:
        body = start_file.read_text(encoding="utf-8")
        seq = 1 + sum(1 for line in body.splitlines() if line.startswith(FOLLOWUP_HEADING))
        with open(start_file, "a", encoding="utf-8") as f:
            f.write(f"{'' if body.endswith(chr(10)) else chr(10)}\n{FOLLOWUP_HEADING}{seq}\n\n{text.rstrip()}\n")
    except OSError as e:
        return _fail(f"cannot append to {start_file}: {e}")
    pointer = followup_pointer(cfg, project, strand, seq)
    since = effects.now()
    if not effects.tmux_send(session, pointer):
        return _fail(f"cannot send to tmux session {session}")
    return _confirm(cfg, project, strand, session, seq, pointer, start_file, wait_s, since)


def _confirm(cfg: ServerConfig, project: Project, strand: str, session: str, seq: int, pointer: str,
             start_file: Path, wait_s: float, since: datetime, need: int = 1, enter_sent: bool = False) -> int:
    """Wait until the pointer is in the session transcript (sent at `since` or later), or in the pane and no
    longer in the input field.

    The pane alone is not enough: Claude Code uses the alternate screen, so tmux keeps no scrollback, and in a
    small window the answer pushes the pointer out of view in under a second. A pointer stuck in the input
    field (Enter swallowed) gets one Enter, never a second typing. A dimmed suggestion in the field is not input.
    `need` is how often the pointer must be in the pane (a resend needs one more than before)."""
    wanted = "".join(pointer.split())  # the pane may wrap the line
    deadline = time.monotonic() + wait_s
    while True:
        seen = "".join((effects.capture_history(session) or "").split()).count(wanted) >= need
        stuck = wanted in "".join(pane.input_field(effects.capture_pane_escapes(session) or "").split())
        if (seen and not stuck) or effects.message_arrived(session, pointer, since):
            break
        if stuck and not enter_sent:
            enter_sent = True
            effects.send_enter(session)
        if time.monotonic() >= deadline:
            try:
                events.append(Path(cfg.state_dir), project.name, {"kind": "undelivered", "strand": strand, "seq": seq})
            except (OSError, ValueError):
                pass
            return _fail(f"follow-up {seq} did not arrive in {session}; it stays in {start_file}")
        time.sleep(min(DELIVER_POLL_S, max(deadline - time.monotonic(), 0)))
    try:
        events.append(Path(cfg.state_dir), project.name, {"kind": "delivered", "strand": strand, "seq": seq})
    except (OSError, ValueError) as e:
        return _fail(f"delivered but the event was not written: {e}")
    return 0


def resend(cfg: ServerConfig, project: Project, strand: str, seq: int, wait_s: float = 20) -> int:
    """Send only the pointer of an existing follow-up again, with the same delivery checks."""
    if not events.valid_id(strand):
        return _fail(f"invalid strand name {strand!r}")
    start_file = _start_file(cfg, project, strand)
    try:
        body = start_file.read_text(encoding="utf-8")
    except OSError as e:
        return _fail(f"cannot read {start_file}: {e}")
    if not any(line.strip() == f"{FOLLOWUP_HEADING}{seq}" for line in body.splitlines()):
        return _fail(f"follow-up {seq} does not exist in {start_file}")
    session = f"{project.name}-{strand}"
    if session not in [name for name, _ in effects.tmux_sessions()]:
        return _fail(f"tmux session {session} does not exist")
    pointer = followup_pointer(cfg, project, strand, seq)
    wanted = "".join(pointer.split())
    since = effects.now()
    before = "".join((effects.capture_history(session) or "").split()).count(wanted)
    if wanted in "".join(pane.input_field(effects.capture_pane_escapes(session) or "").split()):
        # an earlier send is still in the input field: only Enter, never type it again
        if not effects.send_enter(session):
            return _fail(f"cannot send to tmux session {session}")
        return _confirm(cfg, project, strand, session, seq, pointer, start_file, wait_s, since,
                        need=max(before, 1), enter_sent=True)
    if not effects.tmux_send(session, pointer):
        return _fail(f"cannot send to tmux session {session}")
    return _confirm(cfg, project, strand, session, seq, pointer, start_file, wait_s, since, need=before + 1)
