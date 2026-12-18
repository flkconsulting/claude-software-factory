"""Start a work strand in tmux and deliver follow-ups to it."""
import dataclasses
import json
import os
import shlex
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import brake, effects, events, pane, projects, slots, train
from .config import ServerConfig, Workbench, find_workbench
from .projects import SYSTEM_STRAND, Project, project_for_path

MODELS = ("haiku", "sonnet", "opus")
FOLLOWUP_HEADING = "## Follow-up "
DELIVER_POLL_S = 1.0
# A strand must not inherit the session-identity variables of the supervisor or an outer Claude Code session
# (fixed names, see effects.SESSION_ENV_NAMES); auth, provider and config variables are kept.
CLEAN_ENV = "unset " + " ".join(effects.SESSION_ENV_NAMES) + "; "
# the status line of a strand writes its context/cost/rate-limit numbers (see statusline.py)
STATUSLINE_REFRESH_S = 30
SETTINGS_JSON = json.dumps(
    {"statusLine": {"type": "command", "command": "sf-status statusline", "refreshInterval": STATUSLINE_REFRESH_S}},
    separators=(",", ":"))


def _fail(message: str) -> int:
    print(f"sf-status: {message}", file=sys.stderr)
    return 1


def _start_file(cfg: ServerConfig, project: Project, short: str) -> Path:
    return Path(cfg.state_dir) / "start" / project.name / f"{short}.md"


def followup_pointer(cfg: ServerConfig, project: Project, strand: str, seq: int,
                     start_file: Path | str | None = None) -> str:
    """The line typed into a strand; its full text stays in the start file (`start_file`: its path on the
    strand's host, default the path on this server)."""
    return f"Read follow-up {seq} in {start_file or _start_file(cfg, project, strand)}."


def _release(state_dir: Path, host: str, entry: str | None = None) -> None:
    try:
        brake.release(state_dir, host, effects.now(), entry)
    except (OSError, RuntimeError):
        pass  # the reservation expires by itself after brake.RESERVE_MINUTES


def _command(cfg: ServerConfig, short: str, model: str, start_file: str, project: str, state_dir: str) -> str:
    """Shell command of the tmux session; the same text for a local and a remote strand (`state_dir`: the
    state folder on the strand's host). The SF_* identity follows CLEAN_ENV, so the unset cannot strip it."""
    prompt = f"Read {start_file} and carry out the task completely."
    # no grey input suggestions: nobody watches a strand, and a plain capture-pane shows them as typed text
    identity = (f"SF_PROJECT={shlex.quote(project)} SF_STRAND={shlex.quote(short)} "
                f"SF_STATE_DIR={shlex.quote(state_dir)}")
    return (f"{CLEAN_ENV}{identity} CLAUDE_CODE_AUTO_COMPACT_WINDOW={int(cfg.auto_compact_window)} "
            f"CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=false claude -n {shlex.quote(short)} "
            f"--model {model} --settings {shlex.quote(SETTINGS_JSON)} --permission-mode auto {shlex.quote(prompt)}; exec bash")


def _gate(cfg: ServerConfig, project: Project, short: str, model: str) -> str | None:
    """Checks every start shares, local or remote: strand name, model, start file (always on this server)."""
    if not events.valid_id(short):
        return f"invalid strand name {short!r}"
    if model not in MODELS:
        return f"model must be one of {', '.join(MODELS)}"
    start_file = _start_file(cfg, project, short)
    if not start_file.is_file():
        return f"start file {start_file} does not exist"
    return None


def _workbenches(cfg: ServerConfig, project: Project) -> list[Workbench]:
    return [wb for wb in cfg.workbenches if wb.project == project.name]


def _attempt(state_dir: Path, project: Project, short: str, host: str | None = "") -> str | None:
    """Workbench of a start without a start event yet (the answer of ssh can get lost while the session runs).

    `host` sets it, None clears it, the default only reads. Raises OSError if it cannot be written."""
    path = state_dir / "markers" / "start-attempts.json"
    marks = events.load_json(path)
    key = f"{project.name}/{short}"
    if host == "":
        return marks.get(key)
    if host != marks.get(key):
        marks.pop(key, None)
        events.save_json(path, {**marks, key: host} if host else marks)
    return host


def _clear_attempt(state_dir: Path, project: Project, short: str) -> None:
    """After a start event: it names the host from now on. A mark that stays only costs a refused start."""
    try:
        _attempt(state_dir, project, short, None)
    except OSError:
        pass


def _limits(cfg: ServerConfig, project: Project, short: str, live: list[tuple[str, str]],
            target: Workbench | None) -> tuple[str | None, list[tuple[Workbench, list[tuple[str, str]] | None]]]:
    """Name and train checks over all hosts of the project; (problem, the workbench listings it fetched).

    A start on a workbench (`target`) needs that workbench to answer. Another one that does not answer stops it only
    if the last start of this strand was there: its session may still run. A local start ignores silent workbenches."""
    state_dir = Path(cfg.state_dir)
    session = f"{project.name}-{short}"
    listings = [(wb, effects.remote_tmux_sessions(wb.ssh)) for wb in _workbenches(cfg, project)]
    if target is not None:
        silent = [wb.name for wb, listing in listings if listing is None]
        if target.name in silent:
            return f"cannot check {target.name}", listings
        if silent:
            try:
                events.read(state_dir, project.name)
            except OSError as e:  # strand_host would say "this server"
                return f"cannot check {', '.join(silent)}, and the event file cannot be read: {e}", listings
            for last in (strand_host(cfg, project, short), _attempt(state_dir, project, short)):
                if last in silent:
                    return f"cannot check {last}, and strand {short} was last started there", listings
    if session in [name for name, _ in live]:
        return f"tmux session {session} already exists", listings
    for wb, listing in listings:
        if session in [name for name, _ in listing or []]:
            return f"tmux session {session} already exists on {wb.name}", listings
    if short.startswith(train.TRAIN_PREFIX):
        if target is not None:
            return f"train strands run on {cfg.name} only", listings
        others = [s for s in train.open_train_strands(project, state_dir, live) if s != short]
        if others:
            return f"a train strand is already running ({others[0]})", listings
    return None, listings


def _slot_check(cfg: ServerConfig, project: Project, host: str, listing: list[tuple[str, str]],
                extra: int = 0) -> Callable[[], str | None]:
    """Check for `_brake`, run under the start lock: why `host` has no free strand slot, or None."""
    def check() -> str | None:
        items = projects.load(Path(cfg.state_dir))
        if project.name not in [p.name for p in items]:
            items = [*items, project]
        if slots.free(cfg, items, host, listing, extra):
            return None
        return (f"host {host} has no free strand slot ({slots.used(cfg, items, host, listing)}/"
                f"{slots.capacity(cfg, host)}): not started")
    return check


_WAIT_MARKS = {"memory": "brake.json", "slot": "slots.json"}


def record_wait(cfg: ServerConfig, project: str, short: str, waiting: bool, now: datetime | None = None,
                kind: str = "memory") -> None:
    """Keep the wait mark of a strand and give the one notice per waiting phase; shared by `pick-host` and
    `launch` (exit 75). kind "memory": markers/brake.json, read by the `memory:` wake; kind "slot":
    markers/slots.json (no free strand slot). Clearing touches only the mark of `kind`. Never raises."""
    state_dir = Path(cfg.state_dir)
    now = now or effects.now()
    key = f"{project}/{short}"
    path = state_dir / "markers" / _WAIT_MARKS[kind]
    try:
        marker = {k: v for k, v in events.load_json(path).items() if v is True}
        if waiting and key not in marker:  # the first wait of a phase: one notice, the marker follows it
            if kind == "slot":
                title = f"{short}: waiting for a free slot"
                text = f"No host has a free strand slot for strand {short}; it starts when a strand finishes."
            else:
                title = f"{short}: waiting for memory"
                text = (f"No host has {cfg.min_free_gb} GB of free memory for strand {short}; "
                        "it starts when memory is free.")
            events.append(state_dir, project, {
                "kind": "notice", "strand": SYSTEM_STRAND, "level": "info", "title": title, "text": text}, now)
            events.save_json(path, {**marker, key: True})
        elif not waiting and key in marker:
            del marker[key]
            events.save_json(path, marker)
    except (OSError, ValueError) as e:
        print(f"sf-status: cannot record the {kind} wait: {e}", file=sys.stderr)


def _brake(cfg: ServerConfig, state_dir: Path, host: str, wb: Workbench | None,
           slot_check: Callable[[], str | None]) -> tuple[brake.BrakeResult | None, str | None, str | None]:
    """Under the start lock: check the strand slots of `host` (`slot_check`), then its memory, then reserve.

    Returns (memory result, reservation entry if it passed, slot message if no slot is free); with a slot
    message the memory is not checked and nothing is reserved."""
    with brake.start_lock(state_dir):
        full = slot_check()
        if full:
            return None, None, full
        at = effects.now()
        result = brake.evaluate(cfg, host, brake.parse_meminfo(effects.read_meminfo(wb) if wb else effects.read_meminfo()),
                                brake.load_reservations(state_dir, at), at)
        return result, brake.reserve(state_dir, host, at) if result.ok else None, None


def _wait(cfg: ServerConfig, project: Project, short: str, result: brake.BrakeResult | None,
          slot_full: str | None) -> int:
    """Exit 75 of a start that has to wait: report why and keep the mark of that kind, clear the other."""
    print(f"sf-status: {slot_full or result.reason}", file=sys.stderr)
    kind = "slot" if slot_full else "memory"
    record_wait(cfg, project.name, short, True, kind=kind)
    record_wait(cfg, project.name, short, False, kind="memory" if slot_full else "slot")
    return brake.EXIT_WAIT


def launch(cfg: ServerConfig, project: Project, short: str, model: str, worktree: Path | str, topic: str,
           host: str | None = None, slot: str | None = None) -> int:
    wb = None
    if host is not None and host != cfg.name:
        wb = find_workbench(cfg, host)
        if wb is None or wb.project != project.name:
            return _fail(f"{host!r} is not a workbench of project {project.name!r}")
        if projects.main_only(project):
            return _fail(f"strands of project {project.name!r} run on {cfg.name} only: ticket source azure-devops, and the access to its code in Azure Repos is only there")
    if slot == "test" and wb is not None:
        return _fail(f"--slot test runs on {cfg.name} only")
    problem = _gate(cfg, project, short, model)
    if problem:
        return _fail(problem)
    if wb is not None:
        return _launch_remote(cfg, project, short, model, str(worktree), topic, wb)
    start_file = _start_file(cfg, project, short)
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
    problem, _ = _limits(cfg, project, short, live, None)
    if problem:
        return _fail(problem)
    state_dir = Path(cfg.state_dir)
    try:
        result, entry, slot_full = _brake(cfg, state_dir, cfg.name, None,
                                          _slot_check(cfg, project, cfg.name, live, 1 if slot == "test" else 0))
    except (OSError, RuntimeError) as e:
        return _fail(f"memory brake failed: {e}")
    if slot_full or not result.ok:
        return _wait(cfg, project, short, result, slot_full)
    for kind in _WAIT_MARKS:
        record_wait(cfg, project.name, short, False, kind=kind)
    if not effects.tmux_new_session(session, str(worktree), _command(cfg, short, model, str(start_file), project.name,
                                                                          str(cfg.state_dir))):
        _release(state_dir, cfg.name, entry)
        return _fail(f"cannot start tmux session {session}")
    try:
        events.append(Path(cfg.state_dir), project.name,
                      {"kind": "start", "strand": short, "topic": topic, "model": model,
                       "text": f"Strand started in tmux session {session} with model {model}."})
    except (OSError, ValueError) as e:
        _release(state_dir, cfg.name, entry)
        return _fail(f"strand started but the start event was not written: {e}")
    _clear_attempt(state_dir, project, short)
    return 0


def _launch_remote(cfg: ServerConfig, project: Project, short: str, model: str, worktree: str, topic: str,
                   wb: Workbench) -> int:
    clone = str(wb.clone)
    if not worktree.startswith("/"):
        return _fail(f"worktree {worktree} must be an absolute path on {wb.name}")
    if worktree.rstrip("/") == clone.rstrip("/"):
        return _fail(f"worktree {worktree} is the main checkout of project {project.name!r} on {wb.name}; "
                     f"use a separate worktree ({clone}-{short})")
    remote_project = dataclasses.replace(project, folder=clone)
    if project_for_path([remote_project], Path(worktree)) != project.name:
        return _fail(f"worktree {worktree} does not belong to project {project.name!r} on {wb.name}")
    session = f"{project.name}-{short}"
    problem, listings = _limits(cfg, project, short, effects.tmux_sessions(), wb)
    if problem:
        return _fail(problem)
    target_listing = next(listing for w, listing in listings if w.name == wb.name)
    hook = effects.remote_has_pre_push(wb, clone)
    if hook is None:
        return _fail(f"cannot check the pre-push hook in {clone} on {wb.name}")
    if not hook:
        return _fail(f"pre-push hook with gitleaks missing in {clone} on {wb.name}")
    exists = effects.remote_dir_exists(wb, worktree)
    if exists is None:
        return _fail(f"cannot check {worktree} on {wb.name}")
    if not exists:
        return _fail(f"worktree {worktree} does not exist on {wb.name}")
    state_dir = Path(cfg.state_dir)
    try:
        result, entry, slot_full = _brake(cfg, state_dir, wb.name, wb,
                                          _slot_check(cfg, project, wb.name, target_listing))
    except (OSError, RuntimeError) as e:
        return _fail(f"memory brake failed: {e}")
    if slot_full or not result.ok:
        return _wait(cfg, project, short, result, slot_full)
    for kind in _WAIT_MARKS:
        record_wait(cfg, project.name, short, False, kind=kind)
    done = False
    try:
        remote_state = effects.remote_state_dir(wb)
        if remote_state is None:
            return _fail(f"cannot read the state folder of {wb.name}")
        remote_dir = f"{remote_state.rstrip('/')}/start/{project.name}"
        remote_file = f"{remote_dir}/{short}.md"
        made = effects.ssh(wb.ssh, f"mkdir -p {shlex.quote(remote_dir)}")
        if made is None or made[0] != 0:
            return _fail(f"cannot create {remote_dir} on {wb.name}")
        if not effects.scp(wb.ssh, _start_file(cfg, project, short), remote_file):
            return _fail(f"cannot copy the start file to {wb.name}")
        command = shlex.join(["tmux", "new-session", "-d", "-s", session, "-c", worktree,
                              _command(cfg, short, model, remote_file, project.name, remote_state)])
        try:
            _attempt(state_dir, project, short, wb.name)
        except OSError as e:
            return _fail(f"cannot note the start on {wb.name}: {e}")
        ran = effects.ssh(wb.ssh, command)
        if ran is None or ran[0] != 0:
            return _fail(f"cannot start tmux session {session} on {wb.name}")
        try:
            events.append(state_dir, project.name,
                          {"kind": "start", "strand": short, "topic": topic, "model": model, "host": wb.name,
                           "text": f"Strand started in tmux session {session} on {wb.name} with model {model}."})
        except (OSError, ValueError) as e:
            return _fail(f"strand started but the start event was not written: {e}")
        done = True
        _clear_attempt(state_dir, project, short)
        return 0
    finally:
        if not done:  # every failure from the brake on gives the reservation back
            _release(state_dir, wb.name, entry)


@dataclasses.dataclass(frozen=True)
class Ops:
    """What delivery does to the host a strand runs on; local calls or ssh calls to a workbench.

    `sessions` and the capture operations give None when the host cannot be asked. `read`/`append` raise
    OSError. `start_file(strand)` is the path of the start file on that host (None if unknown)."""
    host: str | None
    sessions: Callable[[], list[tuple[str, str]] | None]
    send: Callable[[str, str], bool]
    history: Callable[[str], str | None]
    escapes: Callable[[str], str | None]
    enter: Callable[[str], bool]
    arrived: Callable[[str, str, datetime], bool]
    read: Callable[[Path], str]
    append: Callable[[Path, str], None]
    start_file: Callable[[str], Path | None]


def _append_local(path: Path, text: str) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(text)


def _local_ops(cfg: ServerConfig, project: Project) -> Ops:
    # every effect is looked up when it is called, so tests can replace it
    return Ops(
        host=None,
        sessions=lambda: effects.tmux_sessions(),
        send=lambda session, text: effects.tmux_send(session, text),
        history=lambda session: effects.capture_history(session),
        escapes=lambda session: effects.capture_pane_escapes(session),
        enter=lambda session: effects.send_enter(session),
        arrived=lambda session, text, since: effects.message_arrived(session, text, since),
        read=lambda path: path.read_text(encoding="utf-8"),
        append=_append_local,
        start_file=lambda strand: _start_file(cfg, project, strand),
    )


def _remote_ops(cfg: ServerConfig, project: Project, wb: Workbench) -> Ops:
    """Operations on a workbench over ssh; every value in a remote command is quoted, text goes by stdin."""
    cache: dict[str, str | None] = {}

    def run(command: str, stdin: str | None = None) -> tuple[int, str, str] | None:
        r = effects.ssh(wb.ssh, command, stdin=stdin)
        return r if r is not None and r[0] == 0 else None

    def tmux(*args: str) -> tuple[int, str, str] | None:
        return run(shlex.join(["tmux", *args]))

    def send(session: str, text: str) -> bool:
        return tmux("send-keys", "-t", f"{session}:", "-l", text) is not None and \
            tmux("send-keys", "-t", f"{session}:", "Enter") is not None

    def capture(session: str, *flags: str) -> str | None:
        r = tmux("capture-pane", "-p", *flags, "-J", "-t", f"{session}:")
        return None if r is None else r[1]

    def arrived(session: str, text: str, since: datetime) -> bool:
        # the transcript stays on the workbench: only the answer comes back
        r = run(f"{wb.remote} arrived --session {shlex.quote(session)} --text {shlex.quote(text)} "
                f"--since {shlex.quote(since.isoformat())}")
        return r is not None and r[1].strip() == "yes"

    def read(path: Path) -> str:
        r = run("cat " + shlex.quote(str(path)))
        if r is None:
            raise OSError(f"cannot read {path} on {wb.name}")
        return r[1]

    def append(path: Path, text: str) -> None:
        if run("cat >> " + shlex.quote(str(path)), stdin=text) is None:
            raise OSError(f"cannot append to {path} on {wb.name}")

    def start_file(strand: str) -> Path | None:
        if "state" not in cache:
            cache["state"] = effects.remote_state_dir(wb)
        state = cache["state"]
        return None if state is None else Path(state.rstrip("/")) / "start" / project.name / f"{strand}.md"

    return Ops(host=wb.name, sessions=lambda: effects.remote_tmux_sessions(wb.ssh), send=send,
               history=lambda session: capture(session, "-S", "-400"),
               escapes=lambda session: capture(session, "-e"),
               enter=lambda session: tmux("send-keys", "-t", f"{session}:", "Enter") is not None,
               arrived=arrived, read=read, append=append, start_file=start_file)


def ops_for(cfg: ServerConfig, project: Project, host: str | None) -> Ops:
    """Operations for the host of a strand: this server (host None or its own name) or a workbench of the project."""
    if host is None or host == cfg.name:
        return _local_ops(cfg, project)
    wb = find_workbench(cfg, host)
    if wb is None or wb.project != project.name:
        raise ValueError(f"{host!r} is not a workbench of project {project.name!r}")
    return _remote_ops(cfg, project, wb)


def strand_host(cfg: ServerConfig, project: Project, strand: str) -> str | None:
    """Host named by the last start event of the strand; None for a strand on this server."""
    try:
        history, _ = events.read(Path(cfg.state_dir), project.name)
    except (OSError, ValueError):
        return None
    host = None
    for e in history:
        if e.get("kind") == "start" and e.get("strand") == strand:
            host = e.get("host") if isinstance(e.get("host"), str) else None
    return host


def mirror_local_result(cfg: ServerConfig, project: Project, strand: str, request_id: str, state: str,
                        text: str) -> None:
    """Close the local request on the workbench its strand runs on (`sf-status local result` over ssh), so that
    the strand's own history there no longer shows it open. Best effort: a failure is only a warning."""
    host = strand_host(cfg, project, strand)
    if host is None or host == cfg.name:
        return
    wb = find_workbench(cfg, host)
    if wb is None or wb.project != project.name:
        return
    command = " ".join([wb.remote, "local", "result", "--project", shlex.quote(project.name),
                        "--id", shlex.quote(request_id), "--state", shlex.quote(state), "-"])
    r = effects.ssh(wb.ssh, command, stdin=text)
    if r is None or r[0] != 0:
        print(f"sf-status: could not close the local request {request_id} on {host}; "
              "the strand cannot make a new request there until it is closed", file=sys.stderr)


def _ops(cfg: ServerConfig, project: Project, strand: str, host: str | None) -> Ops | int:
    try:
        return ops_for(cfg, project, host if host is not None else strand_host(cfg, project, strand))
    except ValueError as e:
        return _fail(str(e))


def _place(ops: Ops) -> str:
    return f" on {ops.host}" if ops.host else ""


def deliver(cfg: ServerConfig, project: Project, strand: str, text: str, wait_s: float = 20,
            host: str | None = None) -> int:
    if not events.valid_id(strand):
        return _fail(f"invalid strand name {strand!r}")
    ops = _ops(cfg, project, strand, host)
    if isinstance(ops, int):
        return ops
    session = f"{project.name}-{strand}"
    if ops.host is None:
        start_file = ops.start_file(strand)
        if not start_file.is_file():
            return _fail(f"start file {start_file} does not exist")
    live = ops.sessions()
    if live is None:
        return _fail(f"cannot reach {ops.host}")
    if session not in [name for name, _ in live]:
        return _fail(f"tmux session {session} does not exist{_place(ops)}")
    start_file = ops.start_file(strand)
    if start_file is None:
        return _fail(f"cannot read the state folder of {ops.host}")
    try:
        body = ops.read(start_file)
        seq = 1 + sum(1 for line in body.splitlines() if line.startswith(FOLLOWUP_HEADING))
        ops.append(start_file, f"{'' if body.endswith(chr(10)) else chr(10)}\n{FOLLOWUP_HEADING}{seq}\n\n{text.rstrip()}\n")
    except OSError as e:
        return _fail(f"cannot append to {start_file}: {e}")
    pointer = followup_pointer(cfg, project, strand, seq, start_file)
    since = effects.now()
    if not ops.send(session, pointer):
        return _fail(f"cannot send to tmux session {session}{_place(ops)}")
    return _confirm(cfg, project, ops, strand, session, seq, pointer, start_file, wait_s, since)


def _confirm(cfg: ServerConfig, project: Project, ops: Ops, strand: str, session: str, seq: int, pointer: str,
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
        seen = "".join((ops.history(session) or "").split()).count(wanted) >= need
        stuck = wanted in "".join(pane.input_field(ops.escapes(session) or "").split())
        if (seen and not stuck) or ops.arrived(session, pointer, since):
            break
        if stuck and not enter_sent:
            enter_sent = True
            ops.enter(session)
        if time.monotonic() >= deadline:
            try:
                events.append(Path(cfg.state_dir), project.name, _event("undelivered", strand, seq, ops))
            except (OSError, ValueError):
                pass
            return _fail(f"follow-up {seq} did not arrive in {session}{_place(ops)}; "
                         f"it stays in {start_file}")
        time.sleep(min(DELIVER_POLL_S, max(deadline - time.monotonic(), 0)))
    try:
        events.append(Path(cfg.state_dir), project.name, _event("delivered", strand, seq, ops))
    except (OSError, ValueError) as e:
        return _fail(f"delivered but the event was not written: {e}")
    return 0


def _event(kind: str, strand: str, seq: int, ops: Ops) -> dict:
    event = {"kind": kind, "strand": strand, "seq": seq}
    if ops.host:
        event["host"] = ops.host
    return event


def resend(cfg: ServerConfig, project: Project, strand: str, seq: int, wait_s: float = 20,
           host: str | None = None) -> int:
    """Send only the pointer of an existing follow-up again, with the same delivery checks."""
    if not events.valid_id(strand):
        return _fail(f"invalid strand name {strand!r}")
    ops = _ops(cfg, project, strand, host)
    if isinstance(ops, int):
        return ops
    start_file = ops.start_file(strand)
    if start_file is None:
        return _fail(f"cannot read the state folder of {ops.host}")
    try:
        body = ops.read(start_file)
    except OSError as e:
        return _fail(f"cannot read {start_file}: {e}")
    if not any(line.strip() == f"{FOLLOWUP_HEADING}{seq}" for line in body.splitlines()):
        return _fail(f"follow-up {seq} does not exist in {start_file}")
    live = ops.sessions()
    if live is None:
        return _fail(f"cannot reach {ops.host}")
    session = f"{project.name}-{strand}"
    if session not in [name for name, _ in live]:
        return _fail(f"tmux session {session} does not exist{_place(ops)}")
    pointer = followup_pointer(cfg, project, strand, seq, start_file)
    wanted = "".join(pointer.split())
    since = effects.now()
    before = "".join((ops.history(session) or "").split()).count(wanted)
    if wanted in "".join(pane.input_field(ops.escapes(session) or "").split()):
        # an earlier send is still in the input field: only Enter, never type it again
        if not ops.enter(session):
            return _fail(f"cannot send to tmux session {session}")
        return _confirm(cfg, project, ops, strand, session, seq, pointer, start_file, wait_s, since,
                        need=max(before, 1), enter_sent=True)
    if not ops.send(session, pointer):
        return _fail(f"cannot send to tmux session {session}")
    return _confirm(cfg, project, ops, strand, session, seq, pointer, start_file, wait_s, since, need=before + 1)
