import dataclasses
import json
import shlex
import subprocess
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
    local_command = (f"{launch.CLEAN_ENV}SF_PROJECT=proj-a SF_STRAND=alpha SF_STATE_DIR={REMOTE_STATE} "
                     f"CLAUDE_CODE_AUTO_COMPACT_WINDOW=200000 CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=false claude -n alpha --model sonnet "
                     f"--settings {shlex.quote(launch.SETTINGS_JSON)} --permission-mode auto 'Read {REMOTE_STATE}/start/proj-a/alpha.md and carry out the task "
                     "completely.'; exec bash")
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


def _second_bench_down(env, fake_ssh):
    second = Workbench("server-c", "user@server-c", "proj-a", Path("/srv/proj-a"))
    env.cfg = dataclasses.replace(env.cfg, workbenches=(*env.cfg.workbenches, second))
    fake_ssh.sessions[TARGET] = []
    fake_ssh.sessions["user@server-c"] = None


def _started(env, host, short="alpha"):
    event = {"kind": "start", "strand": short, "topic": "t", "text": "x"}
    events.append(Path(env.cfg.state_dir), "proj-a", {**event, "host": host} if host else event)


def test_other_workbench_down_does_not_block_the_start(env, fake_ssh):
    start_file(env.cfg)
    _second_bench_down(env, fake_ssh)
    _started(env, "server-c", "beta")  # another strand there does not matter
    assert go(env) == 0
    assert launch.strand_host(env.cfg, env.project, "alpha") == "server-b"


def test_strand_last_started_on_the_silent_workbench_is_not_started_twice(env, fake_ssh, capsys):
    start_file(env.cfg)
    _second_bench_down(env, fake_ssh)
    _started(env, "server-c")
    assert go(env) == 1
    err = capsys.readouterr().err
    assert "cannot check server-c" in err and "alpha was last started there" in err
    assert not [c for c in fake_ssh.calls if c[0] == "scp"]
    _started(env, None)  # started again on the main server since: the silent workbench no longer counts
    assert go(env) == 0


@pytest.mark.parametrize("lost", ["ssh answer", "start event"])
def test_start_without_event_on_a_workbench_that_falls_silent(env, fake_ssh, remote, capsys, monkeypatch, lost):
    start_file(env.cfg)
    _second_bench_down(env, fake_ssh)
    with monkeypatch.context() as m:
        if lost == "ssh answer":
            remote.tmux_exit = 255
        else:
            real = events.append

            def fail(state_dir, project, event, *a):
                if event["kind"] == "start":
                    raise OSError("disk full")
                return real(state_dir, project, event, *a)
            m.setattr(events, "append", fail)
        assert go(env) == 1
    remote.tmux_exit = 0
    fake_ssh.sessions[TARGET], fake_ssh.sessions["user@server-c"] = None, []
    capsys.readouterr()
    assert go(env, worktree="/srv/proj-a-alpha", host="server-c") == 1
    assert "cannot check server-b" in capsys.readouterr().err
    fake_ssh.sessions[TARGET] = []  # answers again, no session there: the start goes on and clears the mark
    fake_ssh.routes["user@server-c"] = remote
    assert go(env, worktree="/srv/proj-a-alpha", host="server-c") == 0
    assert json.loads((Path(env.cfg.state_dir) / "markers" / "start-attempts.json").read_text()) == {}


def test_unreadable_history_refuses_while_a_workbench_is_silent(env, fake_ssh, capsys, monkeypatch):
    start_file(env.cfg)
    _second_bench_down(env, fake_ssh)

    def broken(*a, **k):
        raise OSError("denied")
    monkeypatch.setattr(events, "read", broken)
    assert go(env) == 1
    assert "event file cannot be read" in capsys.readouterr().err


def test_azure_devops_strand_starts_only_on_the_main_server(env, fake_ssh, capsys, tmp_path):
    start_file(env.cfg)
    env.project = dataclasses.replace(env.project, ticket_source="azure-devops")
    assert go(env) == 1
    err = capsys.readouterr().err
    assert "azure-devops" in err and "server-a only" in err
    assert not fake_ssh.calls
    (tmp_path / "repo-alpha").mkdir()
    assert go(env, worktree=tmp_path / "repo-alpha", host="server-a") == 0


def _running(env, fake_ssh, local, remote_n):
    env.sessions = [(f"proj-a-l{i}", f"{env.folder}-l{i}") for i in range(local)]
    fake_ssh.sessions[TARGET] = [(f"proj-a-r{i}", f"{CLONE}-r{i}") for i in range(remote_n)]


def test_workbench_full_waits(env, fake_ssh, capsys):
    start_file(env.cfg)
    wb = dataclasses.replace(env.cfg.workbenches[0], max_strands=2)
    env.cfg = dataclasses.replace(env.cfg, workbenches=(wb,))
    _running(env, fake_ssh, 0, 2)
    assert go(env) == 75
    assert "host server-b has no free strand slot (2/2)" in capsys.readouterr().err
    assert not [c for c in fake_ssh.calls if c[0] == "scp"]


def test_local_start_ignores_workbench_load(env, fake_ssh, tmp_path):
    start_file(env.cfg)
    env.cfg = dataclasses.replace(env.cfg, max_strands=4)
    _running(env, fake_ssh, 0, 4)
    wt = tmp_path / "repo-alpha"
    wt.mkdir()
    assert launch.launch(env.cfg, env.project, "alpha", "sonnet", wt, "t") == 0


def test_test_slot_refused_on_workbench(env, fake_ssh, capsys):
    start_file(env.cfg)
    assert launch.launch(env.cfg, env.project, "alpha", "sonnet", WORKTREE, "t", host="server-b", slot="test") == 1
    assert "--slot test runs on server-a only" in capsys.readouterr().err
    assert not fake_ssh.calls


def test_unreadable_workbench_listing_refuses_start(env, fake_ssh, capsys):
    start_file(env.cfg)
    fake_ssh.sessions[TARGET] = None
    assert go(env) == 1
    assert "cannot check server-b" in capsys.readouterr().err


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


def test_low_memory_on_target_marks_the_wait(env, fake_ssh):
    start_file(env.cfg)
    env.mem["server-b"] = 3
    assert go(env) == 75
    state = Path(env.cfg.state_dir)
    assert json.loads((state / "markers" / "brake.json").read_text()) == {"proj-a/alpha": True}
    assert [n["title"] for n in notices(state)] == ["alpha: waiting for memory"]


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
    (sdir / "server").mkdir()
    (sdir / "server" / "projects.json").write_text(json.dumps({"projects": [
        {"name": "proj-a", "title": "Proj A", "folder": str(tmp_path / "repo")}]}), encoding="utf-8")
    state = types_ns()
    state.folder = str(tmp_path / "repo")
    state.mem = {"server-a": 10, "server-b": 20, "server-c": None, "server-d": 99}
    state.sessions = []
    monkeypatch.setattr(effects, "tmux_sessions", lambda: list(state.sessions))
    fake_ssh.sessions["user@server-b"] = []
    fake_ssh.sessions["user@server-c"] = []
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


def _azure(pick):
    path = Path(cli._config().state_dir) / "projects.json"
    data = json.loads(path.read_text())
    data["projects"][0]["ticket_source"] = "azure-devops"
    path.write_text(json.dumps(data))


def test_pick_host_azure_devops_only_main_server(pick, fake_ssh, capsys):
    _azure(pick)
    pick.mem.update({"server-a": 10, "server-b": 30})
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "alpha"]) == 0
    assert capsys.readouterr().out.strip() == "server-a"
    assert pick.asked == ["server-a"] and not fake_ssh.calls
    pick.mem["server-a"] = 2  # waits for the main server, even with room on a workbench
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "alpha"]) == 75
    assert [n["title"] for n in notices(cli._config().state_dir)] == ["alpha: waiting for memory"]


def test_pick_host_azure_devops_tickets_with_code_elsewhere_uses_workbenches(pick, capsys):
    _azure(pick)
    subprocess.run(["git", "init", "-q", pick.folder], check=True)
    subprocess.run(["git", "-C", pick.folder, "remote", "add", "origin", "https://github.com/org/r.git"], check=True)
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "alpha"]) == 0
    assert capsys.readouterr().out.strip() == "server-b"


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


def _fill_main(pick, n=4):
    pick.sessions = [(f"proj-a-m{i}", f"{pick.folder}-m{i}") for i in range(n)]


def test_pick_host_skips_full_main(pick, capsys):
    _fill_main(pick)
    pick.mem.update({"server-a": 30, "server-b": 10})
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "alpha"]) == 0
    assert capsys.readouterr().out.strip() == "server-b"


def test_pick_host_unreadable_listing_not_chosen(pick, fake_ssh, capsys):
    _fill_main(pick)
    fake_ssh.sessions["user@server-b"] = None
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "alpha"]) == 75
    assert capsys.readouterr().out.strip() == ""


def test_pick_host_slot_wait_kind(pick, fake_ssh, capsys):
    state_dir = Path(cli._config().state_dir)
    _fill_main(pick)
    fake_ssh.sessions["user@server-b"] = [(f"proj-a-r{i}", f"{CLONE}-r{i}") for i in range(4)]
    fake_ssh.sessions["user@server-c"] = [(f"proj-a-r{i}", f"/srv/proj-a-r{i}") for i in range(4)]
    pick.mem.update({"server-a": 30, "server-b": 30})
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "alpha"]) == 75
    assert "no host has a free strand slot and passes the memory brake" in capsys.readouterr().err
    assert [n["title"] for n in notices(state_dir)] == ["alpha: waiting for a free slot"]
    assert json.loads((state_dir / "markers" / "slots.json").read_text()) == {"proj-a/alpha": True}
    assert not (state_dir / "markers" / "brake.json").exists()
    # slots free, memory too low: the memory wait, as before
    pick.sessions = []
    fake_ssh.sessions["user@server-b"] = []
    fake_ssh.sessions["user@server-c"] = []
    pick.mem.update({"server-a": 2, "server-b": 3})
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "beta"]) == 75
    assert [n["title"] for n in notices(state_dir)][-1] == "beta: waiting for memory"
    assert json.loads((state_dir / "markers" / "brake.json").read_text()) == {"proj-a/beta": True}
    # success clears both marks of that strand
    pick.mem["server-b"] = 30
    assert cli.main(["pick-host", "--project", "proj-a", "--short", "alpha"]) == 0
    assert json.loads((state_dir / "markers" / "slots.json").read_text()) == {}


# ---- delivery to a strand on server-b ---------------------------------------

REMOTE_START = f"{REMOTE_STATE}/start/proj-a/alpha.md"
POINTER = f"Read follow-up 1 in {REMOTE_START}."


class Strand(Remote):
    """server-b as seen by deliver: a start file, a pane, an answer to `arrived`."""

    def __init__(self):
        super().__init__()
        self.files = {REMOTE_START: "Do the thing.\n"}
        self.pane = ""
        self.field = ""
        self.arrived = "no"
        self.typed = True  # the pane shows what is sent
        self.cat_fails = False

    def __call__(self, command, stdin):
        import shlex
        argv = shlex.split(command)
        if command.endswith("config state_dir"):
            return 0, REMOTE_STATE + "\n", ""
        if argv[0] == "cat" and argv[1] == ">>":
            self.files[argv[2]] += stdin
            return 0, "", ""
        if argv[0] == "cat":
            if self.cat_fails or argv[1] not in self.files:
                return 1, "", "no such file"
            return 0, self.files[argv[1]], ""
        if argv[:2] == ["tmux", "send-keys"] and "-l" in argv:
            if self.typed:
                self.pane += argv[-1] + "\n"
            return 0, "", ""
        if argv[:2] == ["tmux", "send-keys"]:
            return 0, "", ""
        if argv[:2] == ["tmux", "capture-pane"]:
            return 0, self.field if "-e" in argv else self.pane, ""
        if "arrived" in argv:
            return 0, self.arrived + "\n", ""
        return super().__call__(command, stdin)


@pytest.fixture
def strand(env, fake_ssh):
    s = Strand()
    fake_ssh.routes[TARGET] = s
    fake_ssh.sessions[TARGET] = [("proj-a-alpha", WORKTREE)]
    return s


def say(env, text="Please continue.", host="server-b", wait_s=0):
    return launch.deliver(env.cfg, env.project, "alpha", text, wait_s=wait_s, host=host)


def test_deliver_remote_appends_followup_and_sends_keys(env, fake_ssh, strand):
    assert say(env, "Please continue.") == 0
    cmds = ssh_commands(fake_ssh)
    read = next(i for i, c in enumerate(cmds) if c == f"cat {REMOTE_START}")
    append = next(i for i, c in enumerate(cmds) if c == f"cat >> {REMOTE_START}")
    send = next(i for i, c in enumerate(cmds) if c.startswith("tmux send-keys") and " -l " in c)
    enter = next(i for i, c in enumerate(cmds) if c == "tmux send-keys -t proj-a-alpha: Enter")
    assert read < append < send < enter
    assert cmds[send] == f"tmux send-keys -t proj-a-alpha: -l {launch.shlex.quote(POINTER)}"
    assert "Please continue." not in " ".join(cmds)  # the text goes by stdin, not into a command line
    assert strand.files[REMOTE_START] == "Do the thing.\n\n## Follow-up 1\n\nPlease continue.\n"
    assert not [c for c in fake_ssh.calls if c[0] == "scp"]


def test_deliver_remote_confirms_delivered(env, strand):
    assert say(env) == 0
    evs, _ = events.read(Path(env.cfg.state_dir), "proj-a")
    assert [(e["kind"], e["strand"], e["seq"], e["host"]) for e in evs] == [("delivered", "alpha", 1, "server-b")]


def test_deliver_remote_confirmed_by_arrived_on_server_b(env, fake_ssh, strand):
    strand.typed = False
    strand.arrived = "yes"
    assert say(env) == 0
    asked = [c for c in ssh_commands(fake_ssh) if " arrived " in c]
    assert asked and asked[0].startswith("sf-status arrived --session proj-a-alpha --text ")
    assert " --since " in asked[0]


def test_deliver_remote_undelivered_writes_event_exit_1(env, strand, capsys):
    strand.typed = False
    assert say(env) == 1
    evs, _ = events.read(Path(env.cfg.state_dir), "proj-a")
    assert [(e["kind"], e["seq"], e["host"]) for e in evs] == [("undelivered", 1, "server-b")]
    err = capsys.readouterr().err
    assert "sf-status: follow-up 1 did not arrive in proj-a-alpha on server-b" in err
    assert REMOTE_START in err


def test_deliver_remote_unreachable_exit_1_nothing_sent(env, fake_ssh, strand, capsys):
    fake_ssh.sessions[TARGET] = None
    assert say(env) == 1
    assert "sf-status: cannot reach server-b" in capsys.readouterr().err
    assert not [c for c in ssh_commands(fake_ssh) if c.startswith(("tmux send-keys", "cat"))]
    assert events.read(Path(env.cfg.state_dir), "proj-a")[0] == []


def test_deliver_remote_missing_session_or_start_file(env, fake_ssh, strand, capsys):
    fake_ssh.sessions[TARGET] = []
    assert say(env) == 1
    assert "tmux session proj-a-alpha does not exist on server-b" in capsys.readouterr().err
    fake_ssh.sessions[TARGET] = [("proj-a-alpha", WORKTREE)]
    strand.cat_fails = True
    assert say(env) == 1
    assert f"cannot append to {REMOTE_START}" in capsys.readouterr().err
    assert not [c for c in ssh_commands(fake_ssh) if c.startswith("tmux send-keys")]


def test_deliver_remote_quotes_session_names(env, fake_ssh, strand):
    # the strand name is validated, but the shell never sees an unquoted value anyway
    assert say(env, "it's `a` $(test)") == 0
    assert all("$(test)" not in c for c in ssh_commands(fake_ssh))
    assert "it's `a` $(test)" in strand.files[REMOTE_START]


def test_deliver_host_taken_from_start_event(env, fake_ssh, strand):
    start_file(env.cfg)
    fake_ssh.sessions[TARGET] = []
    assert go(env) == 0
    fake_ssh.sessions[TARGET] = [("proj-a-alpha", WORKTREE)]
    fake_ssh.calls.clear()
    assert launch.deliver(env.cfg, env.project, "alpha", "More.", wait_s=0) == 0
    assert any(c.startswith("tmux send-keys") for c in ssh_commands(fake_ssh))
    evs, _ = events.read(Path(env.cfg.state_dir), "proj-a")
    assert evs[-1]["kind"] == "delivered" and evs[-1]["host"] == "server-b"


def test_deliver_cli_host_option_overrides(env, strand, monkeypatch, fake_ssh):
    monkeypatch.setattr(cli, "_config", lambda: env.cfg)
    monkeypatch.setattr(cli, "_project", lambda name, state_dir: env.project)
    assert cli.main(["deliver", "--project", "proj-a", "--strand", "alpha", "--host", "server-b", "Hi."]) == 0
    assert strand.files[REMOTE_START].endswith("## Follow-up 1\n\nHi.\n")


def test_deliver_unknown_host_refused(env, capsys):
    assert say(env, host="server-z") == 1
    assert "'server-z' is not a workbench of project 'proj-a'" in capsys.readouterr().err


def test_local_strand_without_host_never_uses_ssh(env, fake_ssh):
    start_file(env.cfg)
    env.sessions = [("proj-a-alpha", str(env.folder) + "-alpha")]
    assert launch.deliver(env.cfg, env.project, "alpha", "x", wait_s=0) in (0, 1)
    assert not [c for c in fake_ssh.calls if c[0] == "ssh"]


def test_resend_remote_sends_pointer_only(env, fake_ssh, strand):
    strand.files[REMOTE_START] += "\n## Follow-up 1\n\ntext\n"
    assert launch.resend(env.cfg, env.project, "alpha", 1, wait_s=0, host="server-b") == 0
    sent = [c for c in ssh_commands(fake_ssh) if " -l " in c]
    assert sent == [f"tmux send-keys -t proj-a-alpha: -l {launch.shlex.quote(POINTER)}"]
    assert not [c for c in ssh_commands(fake_ssh) if c.startswith("cat >>")]


def test_arrived_cli_yes_no(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(effects, "message_arrived", lambda s, t, since: seen.append((s, t, since)) or t == "yes text")
    args = ["arrived", "--session", "proj-a-alpha", "--since", "2026-12-07T10:00:00+00:00", "--text"]
    assert cli.main(args + ["yes text"]) == 0
    assert capsys.readouterr().out.strip() == "yes"
    assert cli.main(args + ["other"]) == 0
    assert capsys.readouterr().out.strip() == "no"
    assert seen[0] == ("proj-a-alpha", "yes text", datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc))
    assert cli.main(["arrived", "--session", "s", "--text", "t", "--since", "garbage"]) == 1


# ---- closing a local request on the workbench ---------------------------------

def _started_on_b(env):
    events.append(Path(env.cfg.state_dir), "proj-a", {"kind": "start", "strand": "alpha", "topic": "t",
                                                      "text": "go", "host": "server-b"})


def test_local_result_is_mirrored_to_the_workbench(env, fake_ssh):
    _started_on_b(env)
    launch.mirror_local_result(env.cfg, env.project, "alpha", "alpha-l1", "failed", "boom 'x'")
    calls = [c for c in fake_ssh.calls if c[0] == "ssh" and " local result " in c[2]]
    assert len(calls) == 1 and calls[0][1] == TARGET
    assert calls[0][2] == "sf-status local result --project proj-a --id alpha-l1 --state failed -"
    assert calls[0][3] == "boom 'x'"  # the text goes by stdin


def test_local_result_of_a_local_strand_is_not_mirrored(env, fake_ssh):
    events.append(Path(env.cfg.state_dir), "proj-a", {"kind": "start", "strand": "alpha", "topic": "t", "text": "go"})
    launch.mirror_local_result(env.cfg, env.project, "alpha", "alpha-l1", "ok", "fine")
    assert not [c for c in fake_ssh.calls if c[0] == "ssh"]


def test_local_result_mirror_failure_is_only_a_warning(env, fake_ssh, remote, capsys):
    _started_on_b(env)
    fake_ssh.routes[TARGET] = lambda command, stdin: (1, "", "no request")
    launch.mirror_local_result(env.cfg, env.project, "alpha", "alpha-l1", "ok", "fine")
    assert "could not close the local request alpha-l1 on server-b" in capsys.readouterr().err


def test_pick_host_invalid_project_name_fails_cleanly(pick, capsys):
    assert cli.main(["pick-host", "--project", "Bad Name/..", "--short", "alpha"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("sf-status: ") and "Traceback" not in err
