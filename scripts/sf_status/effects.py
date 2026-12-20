"""All side effects of the server (tmux, git, claude, clock). Tests replace these functions."""
import json
import os
import re
import shlex
import signal
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .config import Workbench


def now() -> datetime:
    return datetime.now(timezone.utc)


def _run(args: list[str], timeout: int = 10, env: dict | None = None) -> subprocess.CompletedProcess | None:
    try:
        kw = {} if env is None else {"env": env}
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, **kw)
    except (OSError, subprocess.SubprocessError):
        return None


def read_meminfo(host: "Workbench | None" = None) -> str | None:
    """Text of /proc/meminfo; None if unreadable (a remote host: ssh failure, timeout or non-zero exit)."""
    if host is not None:
        r = ssh(host.ssh, "cat /proc/meminfo", 20)
        return r[1] if r is not None and r[0] == 0 else None
    try:
        return Path("/proc/meminfo").read_text(encoding="utf-8")
    except OSError:
        return None


def git(folder: Path, *args: str, timeout: int = 30) -> subprocess.CompletedProcess | None:
    """One git command in `folder`, never asking for a password; None if git is missing or times out."""
    return _run(["git", "-C", str(folder), *args], timeout=timeout, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})


def git_config(folder: Path, key: str) -> str | None:
    """Value of a git config key in a repository; None if unset or git is missing."""
    r = _run(["git", "-C", str(folder), "config", "--get", key])
    out = r.stdout.strip() if r and r.returncode == 0 else ""
    return out or None


def git_cherry(folder: Path, line: str, branch: str) -> list[str] | None:
    """Commit ids on `branch` that are not on `line` (lines marked "+" by git cherry, read only).

    Patch-equal commits count as arrived. None if git fails, times out or the branch is missing."""
    r = _run(["git", "-C", str(folder), "cherry", line, branch], timeout=30)
    if not r or r.returncode != 0:
        return None
    return [ln[2:].strip() for ln in r.stdout.splitlines() if ln.startswith("+ ")]


def git_path_clean(folder: Path, path: str) -> bool | None:
    """True if `git status --porcelain -- path` is empty (no change, nothing untracked); None if git fails."""
    r = _run(["git", "-C", str(folder), "status", "--porcelain", "--", path], timeout=30)
    if not r or r.returncode != 0:
        return None
    return r.stdout.strip() == ""


def git_commit_path(folder: Path, path: str, message: str) -> bool:
    """Commit only `path` locally (never pushes); False if adding or committing fails."""
    who = ["-c", "user.name=sf-status", "-c", "user.email=sf-status@localhost"]
    r = _run(["git", "-C", str(folder), "add", "--", path], timeout=30)
    if not r or r.returncode != 0:
        return False
    r = _run(["git", "-C", str(folder), *who, "commit", "-m", message, "--", path], timeout=60)
    if r and r.returncode == 0:
        return True
    _run(["git", "-C", str(folder), "reset", "-q", "--", path], timeout=30)  # leave nothing staged behind
    return False


def git_remote_head(folder: Path, branch: str) -> str | None:
    """Commit id of a branch on the remote origin; None if unreadable or missing."""
    r = _run(["git", "-C", str(folder), "ls-remote", "--heads", "origin", f"refs/heads/{branch}"],
             timeout=30, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if not r or r.returncode != 0:
        return None
    lines = r.stdout.strip().splitlines()
    return lines[0].split()[0] if lines and lines[0].split() else None


def parse_panes(stdout: str) -> list[tuple[str, str]]:
    """(session name, path of its first listed pane) from `#{session_name}|#{pane_current_path}` lines."""
    out: dict[str, str] = {}
    for line in stdout.splitlines():
        name, sep, path = line.partition("|")
        if sep and name and name not in out:
            out[name] = path
    return list(out.items())


def tmux_sessions() -> list[tuple[str, str]]:
    """(session name, current path of its first pane); empty if tmux is missing or has no server."""
    r = _run(["tmux", "list-panes", "-a", "-F", "#{session_name}|#{pane_current_path}"])
    if r is None or r.returncode != 0:
        return []
    return parse_panes(r.stdout)


_SSH_OPTIONS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]


def ssh(target: str, command: str, timeout: int = 30, stdin: str | None = None) -> tuple[int, str, str] | None:
    """Run a command on another server; (exit code, stdout, stderr), None on timeout or if ssh cannot start.

    `target` comes from the server config (no whitespace, no leading "-"); "--" ends the options anyway."""
    argv = ["ssh", *_SSH_OPTIONS, "-o", "ServerAliveInterval=15", "--", target, command]
    try:
        kw = {"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin}  # never read the caller's stdin
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, **kw)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return r.returncode, r.stdout, r.stderr


def scp(target: str, local: Path, remote_path: str, timeout: int = 30) -> bool:
    """Copy one local file to `remote_path` on another server; False on any failure."""
    argv = ["scp", *_SSH_OPTIONS, "--", str(local), f"{target}:{remote_path}"]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def scp_from(target: str, remote_path: str, local: Path, timeout: int = 30) -> bool:
    """Copy one file of another server to `local`; False on any failure."""
    argv = ["scp", *_SSH_OPTIONS, "--", f"{target}:{remote_path}", str(local)]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def remote_tmux_sessions(target: str) -> list[tuple[str, str]] | None:
    """Like tmux_sessions() on another server; None if the server cannot be reached (no tmux server is [])."""
    r = ssh(target, "tmux list-panes -a -F '#{session_name}|#{pane_current_path}' 2>/dev/null || true")
    if r is None or r[0] != 0:
        return None
    return parse_panes(r[1])


def run_sh(script: str, timeout: int = 120) -> tuple[int, str, str] | None:
    """Run a POSIX shell script on this server; (exit code, stdout, stderr), None on timeout or if sh cannot start."""
    r = _run(["sh", "-c", script], timeout=timeout)
    return None if r is None else (r.returncode, r.stdout, r.stderr)


def remote_state_dir(wb: "Workbench") -> str | None:
    """`state_dir` setting of sf-status on a workbench (first output line, an absolute path); None if unreadable."""
    r = ssh(wb.ssh, f"{wb.remote} config state_dir")
    if r is None or r[0] != 0:
        return None
    lines = r[1].splitlines()
    path = lines[0].strip() if lines else ""
    return path if path.startswith("/") else None


def remote_has_pre_push(wb: "Workbench", folder: str) -> bool | None:
    """Like projects.has_gitleaks_pre_push for a folder on a workbench; None if the host cannot be asked."""
    q = shlex.quote(folder)
    script = (f'f={q}; d=$(git -C "$f" config --get core.hooksPath 2>/dev/null); '
              'case "$d" in "") d="$f/.git/hooks";; "~/"*) d="$HOME/${d#"~/"}";; /*) ;; *) d="$f/$d";; esac; '
              'h="$d/pre-push"; if [ -f "$h" ] && [ -x "$h" ] && grep -q gitleaks "$h"; then echo yes; else echo no; fi')
    r = ssh(wb.ssh, "sh -c " + shlex.quote(script))
    if r is None or r[0] != 0:
        return None
    answer = r[1].strip()
    return True if answer == "yes" else False if answer == "no" else None


def remote_dir_exists(wb: "Workbench", path: str) -> bool | None:
    """True/False whether `path` is a directory on a workbench; None if the host cannot be asked."""
    r = ssh(wb.ssh, f"test -d {shlex.quote(path)}")
    if r is None or r[0] not in (0, 1):
        return None
    return r[0] == 0


def capture_pane(session: str) -> str | None:
    r = _run(["tmux", "capture-pane", "-p", "-t", f"{session}:"])
    return r.stdout if r and r.returncode == 0 else None


def capture_pane_escapes(session: str) -> str | None:
    """Visible pane with escape sequences (colours, dimming), lines joined."""
    r = _run(["tmux", "capture-pane", "-p", "-e", "-J", "-t", f"{session}:"])
    return r.stdout if r and r.returncode == 0 else None


def capture_history(session: str, lines: int = 400) -> str | None:
    """Visible pane plus the last `lines` lines of scrollback, plain text, lines joined."""
    r = _run(["tmux", "capture-pane", "-p", "-J", "-S", f"-{int(lines)}", "-t", f"{session}:"])
    return r.stdout if r and r.returncode == 0 else None


def send_enter(session: str) -> bool:
    r = _run(["tmux", "send-keys", "-t", f"{session}:", "Enter"])
    return bool(r and r.returncode == 0)


def _session_tree(session: str) -> tuple[list[str], list[tuple[str, str, int, float]]]:
    """Pane process ids of a session and (pid, command name, rss in kB, pcpu) of the pane processes and all
    processes below them (panes first); empty on any failure."""
    r = _run(["tmux", "list-panes", "-t", f"{session}:", "-F", "#{pane_pid}"])
    if r is None or r.returncode != 0:
        return [], []
    roots = [ln.strip() for ln in r.stdout.splitlines() if ln.strip().isdigit()]
    ps = _run(["ps", "-A", "-o", "pid=,ppid=,rss=,pcpu=,comm="])
    if not roots or ps is None or ps.returncode != 0:
        return roots, []
    kids: dict[str, list[tuple[str, str, int, float]]] = {}
    own: dict[str, tuple[str, str, int, float]] = {}
    for ln in ps.stdout.splitlines():
        parts = ln.split(None, 4)
        if len(parts) != 5:
            continue
        try:
            row = (parts[0], parts[4].strip(), int(parts[2]), float(parts[3]))
        except ValueError:
            continue
        own[parts[0]] = row
        kids.setdefault(parts[1], []).append(row)
    rows = [own[pid] for pid in roots if pid in own]
    seen, todo = set(roots), list(roots)
    while todo:
        for row in kids.get(todo.pop(), []):
            if row[0] not in seen:
                seen.add(row[0])
                rows.append(row)
                todo.append(row[0])
    return roots, rows


def _session_processes(session: str) -> tuple[list[str], list[tuple[str, str]]]:
    """Pane process ids of a session and (pid, command name) of all processes below them; empty on any failure."""
    roots, rows = _session_tree(session)
    return roots, [(pid, comm) for pid, comm, _, _ in rows if pid not in roots]


def session_usage(session: str) -> tuple[float, float] | None:
    """(resident memory in GB, sum of pcpu) of the pane processes of a session and everything below them;
    None on any failure."""
    roots, rows = _session_tree(session)
    if not rows:
        return None
    return sum(r[2] for r in rows) / 1048576, round(sum(r[3] for r in rows), 1)


def cpu_load_pct() -> float | None:
    """1-minute load average as percent of the CPU count, capped at 100; None if unknown."""
    try:
        return float(min(100, round(os.getloadavg()[0] / (os.cpu_count() or 1) * 100)))
    except (OSError, AttributeError, ZeroDivisionError):
        return None


def child_process_names(session: str) -> list[str]:
    """Command names of all processes below the pane processes of a session; [] on any failure."""
    return [comm for _, comm in _session_processes(session)[1]]


def _transcripts(session: str) -> list[Path]:
    """Transcripts of the Claude Code sessions running in a tmux session. Claude Code keeps one file
    ~/.claude/sessions/<pid>.json per running process; it names the session id."""
    roots, below = _session_processes(session)
    base = Path.home() / ".claude"
    found = []
    for pid in roots + [pid for pid, _ in below]:
        try:
            data = json.loads((base / "sessions" / f"{pid}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        sid = data.get("sessionId") if isinstance(data, dict) else None
        if isinstance(sid, str) and re.fullmatch(r"[0-9A-Za-z-]+", sid):
            found += (base / "projects").glob(f"*/{sid}.jsonl")
    return found


def last_transcript_message(session: str) -> str | None:
    """Time (UTC ISO, `YYYY-MM-DDTHH:MM:SSZ`) of the newest message of the Claude Code sessions in a tmux
    session; None if there is none or on any failure. Only the time leaves this function, never text."""
    newest: datetime | None = None
    try:
        for path in _transcripts(session):
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 262144))
                tail = f.read().decode("utf-8", errors="replace")
            for line in reversed(tail.splitlines()):
                try:
                    record = json.loads(line)
                    if not isinstance(record, dict) or record.get("type") not in ("user", "assistant"):
                        continue
                    stamp = datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00"))
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                if newest is None or stamp > newest:
                    newest = stamp
                break
    except (OSError, RuntimeError):
        return None
    return newest.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if newest else None


def _typed_text(record: dict) -> str | None:
    """Text of a transcript record that is a message typed into the session: sent (`user`), waiting in the
    queue while the session works (`enqueue`) or taken from the queue (`queued_command`)."""
    if record.get("isSidechain"):
        return None
    kind = record.get("type")
    value = None
    if kind == "user" and isinstance(record.get("message"), dict):
        value = record["message"].get("content")
        if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
            value = value[0].get("text")
    elif kind == "queue-operation" and record.get("operation") == "enqueue":
        value = record.get("content")
    elif kind == "attachment" and isinstance(record.get("attachment"), dict):
        if record["attachment"].get("type") == "queued_command":
            value = record["attachment"].get("prompt")
    return value if isinstance(value, str) else None


def message_arrived(session: str, text: str, since: datetime) -> bool:
    """True if a transcript of the tmux session holds exactly this typed message, not older than `since`.
    False means no proof (also on any failure), not proof of the opposite."""
    wanted = text.split()
    needle = json.dumps(text, ensure_ascii=False)[1:-1]  # cheap filter before parsing a line
    try:
        for path in _transcripts(session):
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if needle not in line:
                        continue
                    try:
                        record = json.loads(line)
                        typed = _typed_text(record) if isinstance(record, dict) else None
                        if typed is not None and typed.split() == wanted and \
                                datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00")) >= since:
                            return True
                    except (ValueError, KeyError, TypeError, AttributeError):
                        continue
    except (OSError, RuntimeError):
        return False
    return False


# Variables that identify the running (outer) session; auth, provider and config variables are not listed.
SESSION_ENV_NAMES = ("SF_SOURCE", "CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID",
                     "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_CHILD_NOTES_DIR", "CLAUDE_CODE_SESSION_ATTENDED",
                     "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN")


def strand_env(environ: dict) -> dict:
    """Environment without the session-identity variables (SESSION_ENV_NAMES, exact names only).

    A strand must not look like it was started from inside another session (it would not save its
    transcript) and must not pass the reserved-strand check as the supervisor. Auth, provider and
    config variables (e.g. CLAUDE_CODE_OAUTH_TOKEN, CLAUDE_CODE_USE_BEDROCK) stay, so the strand can log in.
    """
    return {k: v for k, v in environ.items() if k not in SESSION_ENV_NAMES}


def tmux_new_session(name: str, cwd: str, command: str) -> bool:
    r = _run(["tmux", "new-session", "-d", "-s", name, "-c", cwd, command], env=strand_env(dict(os.environ)))
    return bool(r and r.returncode == 0)


def tmux_send(session: str, text: str) -> bool:
    r = _run(["tmux", "send-keys", "-t", f"{session}:", "-l", text])
    if not (r and r.returncode == 0):
        return False
    r = _run(["tmux", "send-keys", "-t", f"{session}:", "Enter"])
    return bool(r and r.returncode == 0)


def _end_group(proc) -> None:
    """End the whole process group of proc: SIGTERM, up to 5 s for the leader, then SIGKILL for the group."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.SubprocessError:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.SubprocessError:
        pass
    for pipe in (proc.stdout, proc.stderr):
        try:
            if pipe is not None:
                pipe.close()
        except OSError:
            pass


def _one_line(text: str, limit: int = 300) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", text)).strip()[:limit]


def run_claude(prompt: str, cwd: str, model: str, timeout_s: int, env: dict, log=None) -> tuple[int, dict | None]:
    """Run one headless claude call, prompt on stdin; returns (exit code, parsed JSON result or None).

    Timeout: the process group gets SIGTERM, then SIGKILL, and the code is 124. Not startable: 127.
    A failed call (exit not 0) hands one sanitized line of at most 300 characters of stderr to `log`.
    """
    argv = ["claude", "-p", "--model", model, "--output-format", "json", "--permission-mode", "auto"]
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, cwd=cwd, env=env, start_new_session=True)
    except OSError:
        return 127, None
    try:
        out, err = proc.communicate(input=prompt, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _end_group(proc)
        return 124, None
    except (OSError, ValueError):
        _end_group(proc)
        return 1, None
    if log is not None and proc.returncode != 0 and isinstance(err, str) and err.strip():
        try:
            log(f"claude stderr: {_one_line(err)}")
        except Exception:
            pass
    try:
        data = json.loads(out)
    except (TypeError, ValueError):
        data = None
    return proc.returncode, data if isinstance(data, dict) else None


def spawn_detached(argv: list[str], cwd: str, env: dict) -> bool:
    """Start a process in its own session without waiting for it; False if it cannot be started."""
    try:
        subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return False
    return True


_COMPOSE_LABEL = "com.docker.compose.project="


def _docker_created(text: str) -> str:
    """`CreatedAt` of `docker ps` ("2026-12-07 10:00:00 +0000 UTC") as UTC ISO time; "" if unreadable."""
    try:
        parsed = datetime.strptime(" ".join(text.split()[:3]), "%Y-%m-%d %H:%M:%S %z")
    except ValueError:
        return ""
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_docker_ps(stdout: str) -> list[dict]:
    result: list[dict] = []
    for line in stdout.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or not isinstance(row.get("ID"), str) or not row["ID"]:
            continue
        labels = row.get("Labels") if isinstance(row.get("Labels"), str) else ""
        project = next((x[len(_COMPOSE_LABEL):] for x in labels.split(",") if x.startswith(_COMPOSE_LABEL)), "")
        result.append({"id": row["ID"], "name": str(row.get("Names") or ""), "project": project,
                       "image": str(row.get("Image") or ""), "created": _docker_created(str(row.get("CreatedAt") or "")),
                       "image_id": str(row.get("ImageID") or "")})
    return result


_DOCKER_PS = ["docker", "ps", "-a", "--no-trunc", "--format", "{{json .}}"]


def docker_ps(host: "Workbench | None" = None) -> list[dict] | None:
    """All containers (running or not) as {"id","name","project","image","created","image_id"}; None if docker or ssh fails."""
    if host is not None:
        r = ssh(host.ssh, shlex.join(_DOCKER_PS), 30)
        return _parse_docker_ps(r[1]) if r is not None and r[0] == 0 else None
    r = _run(_DOCKER_PS, timeout=30)
    return _parse_docker_ps(r.stdout) if r is not None and r.returncode == 0 else None


def docker_rm(ids: list[str], host: "Workbench | None" = None) -> bool:
    """`docker rm -f -v <ids>`: anonymous volumes go with the container; named volumes stay. True if docker accepted it."""
    if not ids:
        return True
    argv = ["docker", "rm", "-f", "-v", *ids]
    if host is not None:
        r = ssh(host.ssh, shlex.join(argv), 60)
        return r is not None and r[0] == 0
    r = _run(argv, timeout=60)
    return r is not None and r.returncode == 0


def _docker_run(argv: list[str], host: "Workbench | None", timeout: int) -> tuple[int, str] | None:
    """(returncode, stdout) of a docker call locally or over quoted ssh; None if it could not run."""
    if host is not None:
        r = ssh(host.ssh, shlex.join(argv), timeout)
        return (r[0], r[1]) if r is not None else None
    p = _run(argv, timeout=timeout)
    return (p.returncode, p.stdout) if p is not None else None


def docker_images(host: "Workbench | None" = None) -> list[dict] | None:
    """All images as {"repo","tag","id"} (full ids); None if docker or ssh fails."""
    r = _docker_run(["docker", "images", "--no-trunc", "--format", "{{json .}}"], host, 30)
    if r is None or r[0] != 0:
        return None
    result: list[dict] = []
    for line in r[1].splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("ID"), str) and row["ID"]:
            result.append({"repo": str(row.get("Repository") or ""), "tag": str(row.get("Tag") or ""), "id": row["ID"]})
    return result


def docker_rmi(refs: list[str], host: "Workbench | None" = None) -> bool:
    """`docker rmi <refs>` without `-f` (images in use stay); True if docker accepted it."""
    if not refs:
        return True
    r = _docker_run(["docker", "rmi", *refs], host, 120)
    return r is not None and r[0] == 0


def docker_image_prune(host: "Workbench | None" = None) -> bool:
    """`docker image prune -f` (dangling images only); True if docker accepted it."""
    r = _docker_run(["docker", "image", "prune", "-f"], host, 120)
    return r is not None and r[0] == 0


def docker_builder_prune(host: "Workbench | None" = None) -> str | None:
    """`docker builder prune -f --filter until=72h`: reclaimed space ("1.2GB", "0B" if none reported); None on failure."""
    r = _docker_run(["docker", "builder", "prune", "-f", "--filter", "until=72h"], host, 300)
    if r is None or r[0] != 0:
        return None
    m = re.search(r"Total(?: reclaimed space)?:\s*(\S+)", r[1])
    return m.group(1) if m else "0B"


def docker_root_dir() -> str | None:
    """Local docker data root (`docker info`); None if empty or docker fails."""
    r = _docker_run(["docker", "info", "--format", "{{.DockerRootDir}}"], None, 30)
    text = r[1].strip() if r is not None and r[0] == 0 else ""
    return text or None
