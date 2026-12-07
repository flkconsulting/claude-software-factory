import dataclasses
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sf_status import brake, cli, effects, events, launch
from sf_status.config import Workbench
from sf_status.projects import Project

TARGET = "user@server-b"
CLONE = "/home/user/proj-a"
WORKTREE = "/home/user/proj-a-alpha"
REMOTE_STATE = "/home/user/.sf/server"
GB = 1024 * 1024


def meminfo(gb: float) -> str:
    return f"MemTotal: {64 * GB} kB\nMemAvailable: {int(gb * GB)} kB\n"


class Remote:
    """Answers of server-b to the ssh commands launch sends; every answer can be switched."""

    def __init__(self):
        self.pre_push = "yes"
        self.dir_exists = True
        self.tmux_exit = 0
        self.state_dir = REMOTE_STATE + "\n"
        self.on_tmux = None

    def __call__(self, command, stdin):
        if command.endswith("config state_dir"):
            return (0, self.state_dir, "") if self.state_dir else (1, "", "")
        if command.startswith("sh -c") and "pre-push" in command:
            return 0, self.pre_push + "\n", ""
        if command.startswith("test -d"):
            return (0 if self.dir_exists else 1), "", ""
        if command.startswith("tmux new-session"):
            if self.on_tmux:
                self.on_tmux()
            return self.tmux_exit, "", "no server" if self.tmux_exit else ""
        return 0, "", ""  # mkdir -p and the like


@pytest.fixture
def remote(fake_ssh):
    r = Remote()
    fake_ssh.routes[TARGET] = r
    return r


@pytest.fixture
def env(tmp_path, monkeypatch, cfg, fake_ssh, remote):
    """server-a (local) and workbench server-b of project proj-a; 32 GB free on both."""
    wb = Workbench("server-b", TARGET, "proj-a", Path(CLONE))
    cfg = dataclasses.replace(cfg, name="server-a", workbenches=(wb,))
    folder = tmp_path / "repo"
    folder.mkdir()
    project = Project(name="proj-a", title="Proj A", folder=str(folder), main_branch="main", supervisor=False,
                      approval_quote=None, wave_plan="planning/wave-plan.md", never_touch=[])
    fake_ssh.sessions[TARGET] = []
    state = types_ns()
    state.mem = {"server-a": 32, "server-b": 32}
    state.sessions = []
    state.started = []
    monkeypatch.setattr(effects, "read_meminfo",
                        lambda host=None: meminfo(state.mem["server-b" if host else "server-a"]))
    monkeypatch.setattr(effects, "tmux_sessions", lambda: list(state.sessions))
    monkeypatch.setattr(effects, "tmux_new_session", lambda *a: state.started.append(a) or True)
    state.cfg, state.project, state.folder = cfg, project, folder
    return state


def types_ns():
    import types
    return types.SimpleNamespace()


def start_file(cfg, short="alpha"):
    path = Path(cfg.state_dir) / "start" / "proj-a" / f"{short}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Do the thing.\n", encoding="utf-8")
    return path


def go(env, short="alpha", worktree=WORKTREE, host="server-b", model="sonnet"):
    return launch.launch(env.cfg, env.project, short, model, worktree, "topic", host=host)


def ssh_commands(fake_ssh):
    return [c[2] for c in fake_ssh.calls if c[0] == "ssh"]


def test_launch_on_server_b_creates_session_there_only(env, fake_ssh):
    sf = start_file(env.cfg)
    assert go(env) == 0
    assert env.started == []
    tmux = [c for c in ssh_commands(fake_ssh) if c.startswith("tmux new-session -d -s proj-a-alpha")]
    assert len(tmux) == 1
    local_command = (f"{launch.CLEAN_ENV}CLAUDE_CODE_AUTO_COMPACT_WINDOW=200000 claude -n alpha --model sonnet "
                     f"--permission-mode auto 'Read {REMOTE_STATE}/start/proj-a/alpha.md and carry out the task "
                     "completely.'; exec bash")
    import shlex
    assert tmux[0] == shlex.join(["tmux", "new-session", "-d", "-s", "proj-a-alpha", "-c", WORKTREE, local_command])
    assert sf.is_file()


def test_start_file_copied_via_scp(env, fake_ssh):
    sf = start_file(env.cfg)
    assert go(env) == 0
    assert ("scp", TARGET, sf, f"{REMOTE_STATE}/start/proj-a/alpha.md") in fake_ssh.calls
    cmds = ssh_commands(fake_ssh)
    mkdir = next(i for i, c in enumerate(cmds) if c.startswith("mkdir -p"))
    assert f"{REMOTE_STATE}/start/proj-a" in cmds[mkdir]
    assert mkdir < next(i for i, c in enumerate(cmds) if c.startswith("tmux new-session"))


def test_start_event_has_host(env):
    start_file(env.cfg)
    assert go(env) == 0
    evs, _ = events.read(Path(env.cfg.state_dir), "proj-a")
    assert [(e["kind"], e["strand"], e["host"]) for e in evs] == [("start", "alpha", "server-b")]


def test_refuses_missing_pre_push_hook(env, fake_ssh, remote, capsys):
    start_file(env.cfg)
    remote.pre_push = "no"
    assert go(env) == 1
    assert f"sf-status: pre-push hook with gitleaks missing in {CLONE} on server-b" in capsys.readouterr().err
    assert not [c for c in fake_ssh.calls if c[0] == "scp"]
    assert not [c for c in ssh_commands(fake_ssh) if c.startswith(("tmux", "mkdir"))]


def test_refuses_name_running_on_other_host(env, fake_ssh, capsys):
    start_file(env.cfg)
    env.sessions = [("proj-a-alpha", str(env.folder) + "-alpha")]
    assert go(env) == 1
    assert "proj-a-alpha already exists" in capsys.readouterr().err
    assert not [c for c in fake_ssh.calls if c[0] == "scp"]


def test_refuses_name_running_on_target_itself(env, fake_ssh, capsys):
    start_file(env.cfg)
    fake_ssh.sessions[TARGET] = [("proj-a-alpha", WORKTREE)]
    assert go(env) == 1
    assert "proj-a-alpha already exists" in capsys.readouterr().err


def test_refuses_when_other_host_unreachable_for_name_check(env, fake_ssh, capsys):
    start_file(env.cfg)
    second = Workbench("server-c", "user@server-c", "proj-a", Path("/srv/proj-a"))
    env.cfg = dataclasses.replace(env.cfg, workbenches=(*env.cfg.workbenches, second))
    fake_ssh.sessions[TARGET] = []
    fake_ssh.sessions["user@server-c"] = None
    assert go(env) == 1
    assert "cannot check server-c" in capsys.readouterr().err
    assert not [c for c in fake_ssh.calls if c[0] == "scp"]


def _running(env, fake_ssh, local, remote_n):
    env.sessions = [(f"proj-a-l{i}", f"{env.folder}-l{i}") for i in range(local)]
    fake_ssh.sessions[TARGET] = [(f"proj-a-r{i}", f"{CLONE}-r{i}") for i in range(remote_n)]


def test_max_strands_counts_both_hosts(env, fake_ssh, capsys):
    start_file(env.cfg)
    env.cfg = dataclasses.replace(env.cfg, max_strands=4)
    _running(env, fake_ssh, 2, 2)
    assert go(env) == 1
    err = capsys.readouterr().err
    assert "max_strands 4" in err and "4 running strands" in err
    assert not [c for c in fake_ssh.calls if c[0] == "scp"]


def test_max_strands_counts_remote_in_local_launch_too(env, fake_ssh, capsys, tmp_path):
    start_file(env.cfg)
    env.cfg = dataclasses.replace(env.cfg, max_strands=4)
    _running(env, fake_ssh, 2, 2)
    wt = tmp_path / "repo-alpha"
    wt.mkdir()
    assert launch.launch(env.cfg, env.project, "alpha", "sonnet", wt, "t") == 1
    assert "max_strands 4" in capsys.readouterr().err and env.started == []


def test_no_per_host_limit(env, fake_ssh):
    start_file(env.cfg)
    env.cfg = dataclasses.replace(env.cfg, max_strands=5)
    _running(env, fake_ssh, 0, 4)
    assert go(env) == 0


def test_train_strand_refused_on_workbench(env, fake_ssh, capsys):
    start_file(env.cfg, "zug-1-0-0")
    assert go(env, "zug-1-0-0", "/home/user/proj-a-zug-1-0-0") == 1
    assert "train strands run on server-a only" in capsys.readouterr().err
    assert not [c for c in fake_ssh.calls if c[0] == "scp"]


def test_low_memory_on_target_exit_75_nothing_started(env, fake_ssh, capsys):
    start_file(env.cfg)
    env.mem["server-b"] = 3
    assert go(env) == 75
    assert "server-b" in capsys.readouterr().err
    assert not [c for c in fake_ssh.calls if c[0] == "scp"]
    assert not [c for c in ssh_commands(fake_ssh) if c.startswith("tmux")]
    assert env.started == []


def test_unreadable_memory_on_target_exit_75(env, fake_ssh, monkeypatch, capsys):
    start_file(env.cfg)
    monkeypatch.setattr(effects, "read_meminfo", lambda host=None: None)
    assert go(env) == 75
    assert "cannot read free memory of server-b" in capsys.readouterr().err


def test_two_concurrent_starts_second_waits(env, fake_ssh, monkeypatch):
    start_file(env.cfg, "alpha")
    start_file(env.cfg, "beta")
    env.mem["server-b"] = 12  # room for one reservation of 5 GB above min_free_gb 8: 12 -> ok, 12-5=7 -> wait
    slow = effects.read_meminfo

    def slow_meminfo(host=None):
        time.sleep(0.2)
        return slow(host)
    monkeypatch.setattr(effects, "read_meminfo", slow_meminfo)
    results = {}

    def run(short):
        results[short] = launch.launch(env.cfg, env.project, short, "sonnet", f"/home/user/proj-a-{short}", "t",
                                       host="server-b")
    threads = [threading.Thread(target=run, args=(s,)) for s in ("alpha", "beta")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(results.values()) == [0, 75]
    assert len([c for c in ssh_commands(fake_ssh) if c.startswith("tmux new-session")]) == 1


def test_reservation_released_on_ssh_failure(env, fake_ssh, remote, capsys):
    start_file(env.cfg)
    remote.tmux_exit = 1
    assert go(env) == 1
    assert "cannot start tmux session proj-a-alpha on server-b" in capsys.readouterr().err
    assert brake.load_reservations(Path(env.cfg.state_dir), effects.now()).get("server-b", []) == []


def test_reservation_released_when_scp_fails(env, fake_ssh, monkeypatch):
    start_file(env.cfg)
    monkeypatch.setattr(effects, "scp", lambda *a, **k: False)
    assert go(env) == 1
    assert brake.load_reservations(Path(env.cfg.state_dir), effects.now()).get("server-b", []) == []
    assert not [c for c in ssh_commands(fake_ssh) if c.startswith("tmux new-session")]


def test_release_takes_own_entry_not_newest(env, remote, monkeypatch):
    start_file(env.cfg)
    clock = [datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(effects, "now", lambda: clock[0])
    remote.tmux_exit = 1

    def other_launch():  # another launch reserves later, while this one is still starting
        clock[0] += timedelta(seconds=2)
        brake.reserve(Path(env.cfg.state_dir), "server-b", clock[0])
    remote.on_tmux = other_launch
    assert go(env) == 1
    left = brake.load_reservations(Path(env.cfg.state_dir), clock[0])["server-b"]
    assert left == ["2026-12-07T10:00:02Z"]


def test_unknown_or_foreign_project_workbench_refused(env, fake_ssh, capsys):
    start_file(env.cfg)
    assert go(env, host="server-c") == 1
    assert "server-c" in capsys.readouterr().err
    foreign = Workbench("server-b", TARGET, "proj-b", Path(CLONE))
    env.cfg = dataclasses.replace(env.cfg, workbenches=(foreign,))
    assert go(env) == 1
    assert "server-b" in capsys.readouterr().err
    assert fake_ssh.calls == []


def test_worktree_must_exist_and_differ_from_clone(env, remote, capsys):
    start_file(env.cfg)
    remote.dir_exists = False
    assert go(env) == 1
    assert "does not exist" in capsys.readouterr().err
    remote.dir_exists = True
    assert go(env, worktree=CLONE) == 1
    assert "main checkout" in capsys.readouterr().err


def test_host_equal_to_own_name_runs_locally(env, tmp_path):
    start_file(env.cfg)
    wt = tmp_path / "repo-alpha"
    wt.mkdir()
    assert launch.launch(env.cfg, env.project, "alpha", "sonnet", wt, "t", host="server-a") == 0
    assert len(env.started) == 1


# ---- pick-host --------------------------------------------------------------

@pytest.fixture
def pick(tmp_path, monkeypatch, fake_ssh):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SF_SOURCE", raising=False)
    sdir = tmp_path / ".claude" / "software-factory"
    sdir.mkdir(parents=True)
    (sdir.parent / "software-factory.json").write_text(json.dumps({"server": {
        "enabled": True, "name": "server-a",
        "workbenches": [
            {"name": "server-b", "ssh": "user@server-b", "project": "proj-a", "clone": CLONE},
            {"name": "server-c", "ssh": "user@server-c", "project": "proj-a", "clone": "/srv/proj-a"},
            {"name": "server-d", "ssh": "user@server-d", "project": "proj-z", "clone": "/srv/proj-z"},
        ]}}), encoding="utf-8")
    state = types_ns()
    state.mem = {"server-a": 10, "server-b": 20, "server-c": None, "server-d": 99}
    asked = []

    def read(host=None):
        name = host.name if host else "server-a"
        asked.append(name)
        return None if state.mem[name] is None else meminfo(state.mem[name])
    monkeypatch.setattr(effects, "read_meminfo", read)
    state.asked = asked
    return state


def notices(state_dir):
    return [e for e in events.read(Path(state_dir), "proj-a")[0] if e["kind"] == "notice"]


def test_pick_host_prefers_more_free_memory_and_skips_failing(pick, capsys):
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "alpha"]) == 0
    assert capsys.readouterr().out.strip() == "server-b"
    assert "server-d" not in pick.asked  # a workbench of another project is not asked
    pick.mem["server-b"] = None
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "alpha"]) == 0
    assert capsys.readouterr().out.strip() == "server-a"


def test_pick_host_wait_notice_once_per_phase(pick, capsys):
    state_dir = cli._config().state_dir
    pick.mem.update({"server-a": 2, "server-b": 3})
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "alpha"]) == 75
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "alpha"]) == 75
    found = notices(state_dir)
    assert [(n["level"], n["title"]) for n in found] == [("info", "alpha: waiting for memory")]
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "beta"]) == 75  # other strand: own phase
    assert len(notices(state_dir)) == 2
    pick.mem["server-b"] = 30
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "alpha"]) == 0
    pick.mem["server-b"] = 3
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "alpha"]) == 75
    assert [n["title"] for n in notices(state_dir)].count("alpha: waiting for memory") == 2
    assert json.loads((Path(state_dir) / "markers" / "brake.json").read_text()) == {
        "proj-a/alpha": True, "proj-a/beta": True}
