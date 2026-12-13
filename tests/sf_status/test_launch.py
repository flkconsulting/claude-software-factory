import shlex
import dataclasses
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from sf_status import brake, cli, collect, effects, events, launch, projects
from sf_status.projects import Project


class Fake:
    def __init__(self):
        self.sessions = []  # (name, path)
        self.started = []
        self.sent = []
        self.pane = ""
        self.deliver_ok = True
        self.field = ""  # capture-pane output with escapes
        self.enters = []
        self.arrived = False  # the session transcript holds the pointer
        self.asked = []  # message_arrived calls


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    f.meminfo = "MemTotal: 33554432 kB\nMemAvailable: 33554432 kB\n"  # 32 GB free
    monkeypatch.setattr(effects, "read_meminfo", lambda host=None: f.meminfo)
    monkeypatch.setattr(effects, "tmux_sessions", lambda: list(f.sessions))
    monkeypatch.setattr(effects, "tmux_new_session", lambda *a: f.started.append(a) or True)

    def send(session, text):
        f.sent.append((session, text))
        if f.deliver_ok:
            f.pane += text + "\n"
        return True
    monkeypatch.setattr(effects, "tmux_send", send)
    monkeypatch.setattr(effects, "capture_history", lambda s: f.pane)
    monkeypatch.setattr(effects, "capture_pane_escapes", lambda s: f.field)
    monkeypatch.setattr(effects, "send_enter", lambda s: f.enters.append(s) or True)
    monkeypatch.setattr(effects, "message_arrived", lambda *a: f.asked.append(a) or f.arrived)
    return f


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    return Project(name="demo", title="Demo", folder=str(folder), main_branch="main", supervisor=False,
                   approval_quote=None, wave_plan="planning/wave-plan.md", never_touch=[])


@pytest.fixture
def worktree(tmp_path):
    p = tmp_path / "repo-alpha"
    p.mkdir()
    return p


def start_file(cfg, short="alpha", text="Do the thing.\n"):
    path = Path(cfg.state_dir) / "start" / "demo" / f"{short}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_launch_command_line(cfg, project, worktree, fake):
    sf = start_file(cfg)
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "topic") == 0
    name, cwd, command = fake.started[0]
    assert name == "demo-alpha" and cwd == str(worktree)
    assert command == (f"{launch.CLEAN_ENV}SF_PROJECT=demo SF_STRAND=alpha SF_STATE_DIR={cfg.state_dir} "
                       f"CLAUDE_CODE_AUTO_COMPACT_WINDOW=200000 CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=false claude -n alpha --model sonnet "
                       f"--settings {shlex.quote(launch.SETTINGS_JSON)} --permission-mode auto 'Read {sf} and carry out the task completely.'; exec bash")
    assert "dangerously" not in command
    evs, _ = events.read(Path(cfg.state_dir), "demo")
    assert [e["kind"] for e in evs] == ["start"] and evs[0]["strand"] == "alpha" and evs[0]["topic"] == "topic"
    assert evs[0]["model"] == "sonnet"


def test_command_sets_strand_identity(cfg):
    import json
    import shlex
    command = launch._command(cfg, "strang-a", "sonnet", "/home/user/s.md", "proj-a", "/home/user/state")
    assert command.startswith(launch.CLEAN_ENV)
    words = shlex.split(command.split("; ", 1)[1].rsplit("; exec bash", 1)[0])
    assert words[:3] == ["SF_PROJECT=proj-a", "SF_STRAND=strang-a", "SF_STATE_DIR=/home/user/state"]
    settings = json.loads(words[words.index("--settings") + 1])
    assert settings == {"statusLine": {"type": "command", "command": "sf-status statusline",
                                       "refreshInterval": 30}}
    assert launch.STATUSLINE_REFRESH_S == 30


def test_command_quotes_identity(cfg):
    command = launch._command(cfg, "strang-a", "sonnet", "/home/user/s.md", "proj-a", "/home/user/a b")
    assert "SF_STATE_DIR='/home/user/a b'" in command


def _server_a(cfg):
    return dataclasses.replace(cfg, name="server-a")


def test_launch_refuses_low_memory(cfg, project, worktree, fake, capsys):
    cfg = _server_a(cfg)
    start_file(cfg)
    fake.meminfo = "MemTotal: 33554432 kB\nMemAvailable: 6395494 kB\n"  # 6.1 GB
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 75
    assert fake.started == []
    err = capsys.readouterr().err
    assert "sf-status: host server-a has 6.1 GB available, min_free_gb is 8: not started" in err
    assert brake.load_reservations(Path(cfg.state_dir), effects.now()) == {}


def test_launch_exit_75_marks_the_wait_with_one_notice_per_phase(cfg, project, worktree, fake):
    cfg = _server_a(cfg)
    start_file(cfg)
    fake.meminfo = "MemTotal: 33554432 kB\nMemAvailable: 6395494 kB\n"
    state = Path(cfg.state_dir)
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 75
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 75
    assert json.loads((state / "markers" / "brake.json").read_text()) == {"demo/alpha": True}
    titles = [e["title"] for e in events.read(state, "demo")[0] if e["kind"] == "notice"]
    assert titles == ["alpha: waiting for memory"]
    fake.meminfo = "MemTotal: 33554432 kB\nMemAvailable: 33554432 kB\n"
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 0
    assert json.loads((state / "markers" / "brake.json").read_text()) == {}


def test_launch_unreadable_memory_refuses(cfg, project, worktree, fake, capsys):
    cfg = _server_a(cfg)
    start_file(cfg)
    fake.meminfo = None
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 75
    assert fake.started == []
    assert "cannot read free memory of server-a" in capsys.readouterr().err


def test_launch_reserves_memory(cfg, project, worktree, fake):
    cfg = _server_a(cfg)
    start_file(cfg)
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 0
    assert len(brake.load_reservations(Path(cfg.state_dir), effects.now())["server-a"]) == 1


def test_launch_second_start_sees_reservation(cfg, project, worktree, fake, tmp_path, capsys):
    cfg = _server_a(cfg)
    start_file(cfg)
    start_file(cfg, "beta")
    wt2 = tmp_path / "repo-beta"
    wt2.mkdir()
    fake.meminfo = "MemTotal: 33554432 kB\nMemAvailable: 12582912 kB\n"  # 12 GB: one start fits, 7 GB left
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 0
    assert launch.launch(cfg, project, "beta", "sonnet", wt2, "t") == 75
    assert len(fake.started) == 1


def test_launch_releases_reservation_on_tmux_failure(cfg, project, worktree, fake, monkeypatch):
    cfg = _server_a(cfg)
    start_file(cfg)
    monkeypatch.setattr(effects, "tmux_new_session", lambda *a: False)
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 1
    assert brake.load_reservations(Path(cfg.state_dir), effects.now())["server-a"] == []


def test_launch_quotes_paths(cfg, project, tmp_path, fake):
    wt = tmp_path / "repo-a b"
    wt.mkdir()
    sf = start_file(cfg)
    assert launch.launch(cfg, project, "alpha", "opus", wt, "t") == 0
    assert fake.started[0][1] == str(wt)


def test_launch_quotes_start_file_with_space(cfg, project, worktree, fake, tmp_path):
    import dataclasses
    import shlex
    spaced = tmp_path / "state dir"
    cfg = dataclasses.replace(cfg, state_dir=spaced)
    sf = start_file(cfg)
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 0
    command = fake.started[0][2]
    assert shlex.quote(f"Read {sf} and carry out the task completely.") in command
    assert " " in str(sf)


def test_launch_refuses_existing_session(cfg, project, worktree, fake, capsys):
    start_file(cfg)
    fake.sessions = [("demo-alpha", str(worktree))]
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 1
    assert fake.started == [] and "already exists" in capsys.readouterr().err


def test_launch_waits_when_server_full(cfg, project, worktree, fake, tmp_path, capsys):
    cfg = dataclasses.replace(cfg, max_strands=2)
    start_file(cfg)
    fake.sessions = [("demo-one", str(tmp_path / "repo-one")), ("demo-two", str(tmp_path / "repo-two")),
                     ("other-x", "/nowhere")]
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 75
    assert fake.started == [] and "no free strand slot (2/2)" in capsys.readouterr().err


def test_launch_counts_other_projects_on_server(cfg, project, worktree, fake, tmp_path):
    cfg = dataclasses.replace(cfg, max_strands=2)
    other_folder = tmp_path / "other"
    other_folder.mkdir()
    other = dataclasses.replace(project, name="other", folder=str(other_folder))
    projects._save(Path(cfg.state_dir), [other])
    start_file(cfg)
    fake.sessions = [("demo-one", str(tmp_path / "repo-one")), ("other-x", str(tmp_path / "other-x"))]
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 75
    assert fake.started == []


def test_slot_wait_notice_once_and_no_memory_mark(cfg, project, worktree, fake, tmp_path):
    cfg = dataclasses.replace(cfg, max_strands=1)
    start_file(cfg)
    state = Path(cfg.state_dir)
    fake.sessions = [("demo-one", str(tmp_path / "repo-one"))]
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 75
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 75
    titles = [e["title"] for e in events.read(state, "demo")[0] if e["kind"] == "notice"]
    assert titles == ["alpha: waiting for a free slot"]
    assert not (state / "markers" / "brake.json").exists()
    assert json.loads((state / "markers" / "slots.json").read_text()) == {"demo/alpha": True}
    fake.sessions = []
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 0
    assert "demo/alpha" not in json.loads((state / "markers" / "slots.json").read_text())


def test_slot_wait_clears_memory_mark_and_back(cfg, project, worktree, fake, tmp_path):
    cfg = dataclasses.replace(cfg, max_strands=1)
    start_file(cfg)
    state = Path(cfg.state_dir)
    launch.record_wait(cfg, "demo", "alpha", True, kind="memory")
    assert json.loads((state / "markers" / "brake.json").read_text()) == {"demo/alpha": True}
    fake.sessions = [("demo-one", str(tmp_path / "repo-one"))]
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 75
    assert "demo/alpha" not in json.loads((state / "markers" / "brake.json").read_text())
    assert json.loads((state / "markers" / "slots.json").read_text()) == {"demo/alpha": True}
    fake.sessions = []
    fake.meminfo = "MemTotal: 33554432 kB\nMemAvailable: 1048576 kB\n"  # 1 GB: memory brake
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 75
    assert "demo/alpha" not in json.loads((state / "markers" / "slots.json").read_text())
    assert json.loads((state / "markers" / "brake.json").read_text()) == {"demo/alpha": True}


def test_test_slot_one_over_max(cfg, project, worktree, fake, tmp_path):
    cfg = dataclasses.replace(cfg, max_strands=2)
    start_file(cfg)
    fake.sessions = [("demo-one", str(tmp_path / "repo-one")), ("demo-two", str(tmp_path / "repo-two"))]
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 75
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t", slot="test") == 0
    fake.sessions.append(("demo-alpha", str(worktree)))
    start_file(cfg, "beta")
    (tmp_path / "repo-beta").mkdir()
    assert launch.launch(cfg, project, "beta", "sonnet", tmp_path / "repo-beta", "t", slot="test") == 75


def test_launch_refuses_foreign_worktree(cfg, project, fake, tmp_path, capsys):
    start_file(cfg)
    foreign = tmp_path / "elsewhere"
    foreign.mkdir()
    assert launch.launch(cfg, project, "alpha", "sonnet", foreign, "t") == 1
    assert fake.started == [] and "does not belong" in capsys.readouterr().err


@pytest.mark.parametrize("short,model", [("Bad Name", "sonnet"), ("alpha", "gpt"), ("alpha", "")])
def test_launch_refuses_bad_names(cfg, project, worktree, fake, short, model, capsys):
    start_file(cfg)
    assert launch.launch(cfg, project, short, model, worktree, "t") == 1
    assert fake.started == [] and capsys.readouterr().err.count("\n") == 1


def test_launch_refuses_missing_start_file(cfg, project, worktree, fake, capsys):
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 1
    assert "start file" in capsys.readouterr().err


def test_launch_tmux_failure(cfg, project, worktree, fake, monkeypatch, capsys):
    start_file(cfg)
    monkeypatch.setattr(effects, "tmux_new_session", lambda *a: False)
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 1
    assert "cannot start tmux session" in capsys.readouterr().err
    assert events.read(Path(cfg.state_dir), "demo")[0] == []


def live(fake, worktree):
    fake.sessions = [("demo-alpha", str(worktree))]


def test_deliver_appends_numbered_followup(cfg, project, worktree, fake):
    sf = start_file(cfg)
    live(fake, worktree)
    assert launch.deliver(cfg, project, "alpha", "First text", wait_s=0) == 0
    assert launch.deliver(cfg, project, "alpha", "Second text", wait_s=0) == 0
    body = sf.read_text(encoding="utf-8")
    assert "## Follow-up 1\n\nFirst text" in body and "## Follow-up 2\n\nSecond text" in body
    evs, _ = events.read(Path(cfg.state_dir), "demo")
    assert [(e["kind"], e["seq"]) for e in evs] == [("delivered", 1), ("delivered", 2)]


def test_deliver_sends_only_pointer(cfg, project, worktree, fake):
    sf = start_file(cfg)
    live(fake, worktree)
    secret = "free text <script> rm -rf"
    assert launch.deliver(cfg, project, "alpha", secret, wait_s=0) == 0
    assert fake.sent == [("demo-alpha", f"Read follow-up 1 in {sf}.")]
    assert secret not in fake.sent[0][1]


def test_deliver_unconfirmed_exit_1(cfg, project, worktree, fake, capsys):
    start_file(cfg)
    live(fake, worktree)
    fake.deliver_ok = False
    assert launch.deliver(cfg, project, "alpha", "x", wait_s=0) == 1
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "Traceback" not in err
    assert [(e["kind"], e["seq"]) for e in events.read(Path(cfg.state_dir), "demo")[0]] == [("undelivered", 1)]


class Clock:
    def __init__(self):
        self.now = 0.0
        self.slept = []

    def sleep(self, s):
        self.slept.append(s)
        self.now += s


def test_deliver_accepts_pointer_seen_before_it_scrolls_away(cfg, project, worktree, fake, monkeypatch):
    # a fast strand answers within seconds and pushes the pointer out of the visible pane
    sf = start_file(cfg)
    live(fake, worktree)
    clock = Clock()
    monkeypatch.setattr(launch.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(launch.time, "sleep", clock.sleep)
    monkeypatch.setattr(effects, "capture_history",
                        lambda s: f"Read follow-up 1 in {sf}.\n" if clock.now < 5 else "answer text only\n")
    assert launch.deliver(cfg, project, "alpha", "x", wait_s=20) == 0
    evs, _ = events.read(Path(cfg.state_dir), "demo")
    assert [(e["kind"], e["seq"]) for e in evs] == [("delivered", 1)]
    assert sum(clock.slept) < 5


def test_deliver_gives_up_after_wait(cfg, project, worktree, fake, monkeypatch, capsys):
    start_file(cfg)
    live(fake, worktree)
    fake.deliver_ok = False
    clock = Clock()
    monkeypatch.setattr(launch.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(launch.time, "sleep", clock.sleep)
    assert launch.deliver(cfg, project, "alpha", "x", wait_s=20) == 1
    assert "did not arrive" in capsys.readouterr().err
    assert 20 <= sum(clock.slept) <= 22
    assert [(e["kind"], e["seq"]) for e in events.read(Path(cfg.state_dir), "demo")[0]] == [("undelivered", 1)]


SEP = "\u2500" * 20


def test_deliver_pointer_stuck_sends_enter_once(cfg, project, worktree, fake, monkeypatch, capsys):
    sf = start_file(cfg)
    live(fake, worktree)
    fake.field = f"{SEP}\n\u276f Read follow-up 1 in {sf}.\n{SEP}\n"
    clock = Clock()
    monkeypatch.setattr(launch.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(launch.time, "sleep", clock.sleep)
    assert launch.deliver(cfg, project, "alpha", "x", wait_s=20) == 1
    assert len(fake.sent) == 1 and fake.enters == ["demo-alpha"]
    assert "did not arrive" in capsys.readouterr().err
    evs, _ = events.read(Path(cfg.state_dir), "demo")
    assert [(e["kind"], e["seq"]) for e in evs] == [("undelivered", 1)]


def test_deliver_enter_unsticks_pointer(cfg, project, worktree, fake, monkeypatch):
    sf = start_file(cfg)
    live(fake, worktree)
    stuck = f"{SEP}\n\u276f Read follow-up 1 in {sf}.\n{SEP}\n"
    fake.field = stuck
    monkeypatch.setattr(launch.time, "sleep", lambda s: None)
    monkeypatch.setattr(effects, "send_enter", lambda s: fake.enters.append(s) or setattr(fake, "field", "") or True)
    assert launch.deliver(cfg, project, "alpha", "x", wait_s=20) == 0
    assert fake.enters == ["demo-alpha"] and len(fake.sent) == 1


def test_deliver_counts_only_sent_pointer(cfg, project, worktree, fake):
    sf = start_file(cfg)
    live(fake, worktree)
    # a dimmed suggestion repeating the pointer is not input
    fake.field = f"{SEP}\n\u276f \x1b[2mRead follow-up 1 in {sf}.\x1b[0m\n{SEP}\n"
    assert launch.deliver(cfg, project, "alpha", "x", wait_s=0) == 0
    assert fake.enters == []
    evs, _ = events.read(Path(cfg.state_dir), "demo")
    assert [(e["kind"], e["seq"]) for e in evs] == [("delivered", 1)]


def test_deliver_accepts_pointer_in_transcript_when_the_pane_never_shows_it(cfg, project, worktree, fake, monkeypatch):
    # Claude Code uses the alternate screen: no scrollback, a 9-line window shows the pointer for under a second
    sf = start_file(cfg)
    live(fake, worktree)
    sent_at = datetime(2026, 12, 1, 9, 20, 50, tzinfo=timezone.utc)
    monkeypatch.setattr(effects, "now", lambda: sent_at)
    fake.deliver_ok = False
    fake.arrived = True
    assert launch.deliver(cfg, project, "alpha", "x", wait_s=0) == 0
    assert fake.asked == [("demo-alpha", f"Read follow-up 1 in {sf}.", sent_at)]
    evs, _ = events.read(Path(cfg.state_dir), "demo")
    assert [(e["kind"], e["seq"]) for e in evs] == [("delivered", 1)]


def test_resend_accepts_pointer_in_transcript(cfg, project, worktree, fake):
    start_file(cfg)
    live(fake, worktree)
    assert launch.deliver(cfg, project, "alpha", "First", wait_s=0) == 0
    fake.deliver_ok = False
    fake.arrived = True
    assert launch.resend(cfg, project, "alpha", 1, wait_s=0) == 0


def test_resend_enter_only_accepts_pointer_in_transcript(cfg, project, worktree, fake):
    sf = start_file(cfg)
    live(fake, worktree)
    fake.deliver_ok = False
    assert launch.deliver(cfg, project, "alpha", "First", wait_s=0) == 1
    fake.sent.clear()
    fake.field = f"{SEP}\n\u276f Read follow-up 1 in {sf}.\n{SEP}\n"
    fake.arrived = True
    assert launch.resend(cfg, project, "alpha", 1, wait_s=0) == 0
    assert fake.sent == [] and fake.enters == ["demo-alpha"]


def test_resend_sends_only_pointer_of_existing_followup(cfg, project, worktree, fake):
    sf = start_file(cfg)
    live(fake, worktree)
    assert launch.deliver(cfg, project, "alpha", "First", wait_s=0) == 0
    fake.sent.clear()
    assert launch.resend(cfg, project, "alpha", 1, wait_s=0) == 0
    assert fake.sent == [("demo-alpha", f"Read follow-up 1 in {sf}.")]
    assert sf.read_text(encoding="utf-8").count("## Follow-up") == 1
    assert launch.resend(cfg, project, "alpha", 2, wait_s=0) == 1


def test_resend_not_arriving_is_not_delivered_by_old_pointer(cfg, project, worktree, fake, monkeypatch, capsys):
    sf = start_file(cfg)
    live(fake, worktree)
    assert launch.deliver(cfg, project, "alpha", "First", wait_s=0) == 0
    fake.deliver_ok = False  # the new send does not show up; the old pointer stays in history
    clock = Clock()
    monkeypatch.setattr(launch.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(launch.time, "sleep", clock.sleep)
    assert launch.resend(cfg, project, "alpha", 1, wait_s=5) == 1
    assert f"Read follow-up 1 in {sf}." in fake.pane
    evs, _ = events.read(Path(cfg.state_dir), "demo")
    assert [e["kind"] for e in evs] == ["delivered", "undelivered"]


def test_resend_pointer_stuck_in_field_sends_only_enter(cfg, project, worktree, fake, monkeypatch):
    sf = start_file(cfg)
    live(fake, worktree)
    assert launch.deliver(cfg, project, "alpha", "First", wait_s=0) == 0
    fake.sent.clear()
    fake.field = f"{SEP}\n\u276f Read follow-up 1 in {sf}.\n{SEP}\n"
    monkeypatch.setattr(effects, "send_enter", lambda s: fake.enters.append(s) or setattr(fake, "field", "") or True)
    assert launch.resend(cfg, project, "alpha", 1, wait_s=0) == 0
    assert fake.sent == [] and fake.enters == ["demo-alpha"]


def test_deliver_without_session(cfg, project, fake, capsys):
    start_file(cfg)
    assert launch.deliver(cfg, project, "alpha", "x", wait_s=0) == 1
    assert fake.sent == []


def test_launch_refuses_project_folder_itself(cfg, project, fake, capsys):
    start_file(cfg)
    assert launch.launch(cfg, project, "alpha", "sonnet", Path(project.folder), "t") == 1
    assert fake.started == [] and "main checkout" in capsys.readouterr().err


def test_launch_command_drops_supervisor_environment(cfg, project, worktree, fake):
    import os
    import subprocess
    start_file(cfg)
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 0
    command = fake.started[0][2]
    for name in effects.SESSION_ENV_NAMES:
        assert name in command.split(" claude ")[0]
    # run only the cleaning prefix in a real shell with a polluted environment
    prefix = command.split("CLAUDE_CODE_AUTO_COMPACT_WINDOW", 1)[0]
    kept = {"CLAUDE_CODE_OAUTH_TOKEN": "t", "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_FUTURE_THING": "y",
            "KEEP_ME": "z"}
    env = {**os.environ, **{n: "1" for n in effects.SESSION_ENV_NAMES}, **kept}
    out = subprocess.run(["sh", "-c", prefix + "env"], env=env, capture_output=True, text=True).stdout
    lines = out.splitlines()
    for name, value in kept.items():
        assert f"{name}={value}" in lines
    for name in effects.SESSION_ENV_NAMES:
        assert not any(line.startswith(name + "=") for line in lines)


def test_tmux_new_session_env_is_clean(monkeypatch):
    seen = {}

    def run(args, **kw):
        seen["env"] = kw.get("env")

        class R:
            returncode = 0
            stdout = ""
        return R()

    monkeypatch.setattr(effects.subprocess, "run", run)
    for name in effects.SESSION_ENV_NAMES:
        monkeypatch.setenv(name, "1")
    kept = ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_FUTURE_THING", "KEEP_ME")
    for name in kept:
        monkeypatch.setenv(name, "z")
    assert effects.tmux_new_session("n", "/tmp", "cmd")
    env = seen["env"]
    assert all(env[name] == "z" for name in kept)
    assert not [k for k in env if k in effects.SESSION_ENV_NAMES]


def _max_one(cfg, project, tmp_path, fake, last_state):
    import dataclasses
    cfg = dataclasses.replace(cfg, max_strands=1)
    start_file(cfg, "b")
    (tmp_path / "repo-b").mkdir(exist_ok=True)
    fake.sessions = [("demo-a", str(tmp_path / "repo-a"))]
    events.append(Path(cfg.state_dir), "demo", {"kind": "report", "strand": "a", "state": last_state, "text": "x"})
    return cfg, tmp_path / "repo-b"


def test_finished_strands_do_not_count_toward_max_strands(cfg, project, fake, tmp_path, capsys):
    cfg1, wt = _max_one(cfg, project, tmp_path, fake, "done")
    assert launch.launch(cfg1, project, "b", "sonnet", wt, "t") == 0
    cfg2, wt = _max_one(cfg, project, tmp_path, fake, "running")
    fake.started.clear()
    assert launch.launch(cfg2, project, "b", "sonnet", wt, "t") == 75
    assert fake.started == [] and "no free strand slot" in capsys.readouterr().err


def test_launch_refuses_main_checkout_via_symlink(cfg, project, fake, tmp_path, capsys):
    start_file(cfg)
    link = tmp_path / "link"
    link.symlink_to(project.folder)
    assert launch.launch(cfg, project, "alpha", "sonnet", link, "t") == 1
    assert fake.started == [] and "main checkout" in capsys.readouterr().err


def test_launch_accepts_old_symlinked_registration(cfg, fake, tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    old = Project(name="demo", title="Demo", folder=str(link), main_branch="main", supervisor=False,
                  approval_quote=None, wave_plan="planning/wave-plan.md", never_touch=[])
    wt = tmp_path / "real-alpha"
    wt.mkdir()
    (tmp_path / "link-alpha").symlink_to(wt)
    start_file(cfg)
    assert launch.launch(cfg, old, "alpha", "sonnet", wt, "t") == 0
    assert len(fake.started) == 1


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SF_SOURCE", raising=False)
    sdir = tmp_path / ".claude" / "software-factory" / "server"
    (sdir / "events").mkdir(parents=True)
    return sdir


def test_symlinked_project_folder_maps_sessions(home, fake, tmp_path):
    from sf_status.config import ServerConfig
    real = tmp_path / "real"
    (real / ".git" / "hooks").mkdir(parents=True)
    hook = real / ".git" / "hooks" / "pre-push"
    hook.write_text("gitleaks\n")
    hook.chmod(0o755)
    link = tmp_path / "link"
    link.symlink_to(real)
    assert cli.main(["project", "add", "demo", "--title", "Demo", "--folder", str(link)]) == 0
    items = projects.load(home)
    assert items[0].folder == __import__("os").path.realpath(link)
    events.append(home, "demo", {"kind": "report", "strand": "a", "state": "running", "text": "x"})
    fake.sessions = [("demo-a", str(real / "sub"))]
    cfg = ServerConfig(enabled=True, state_dir=home, usage_report=False)
    st = collect.collect(cfg, items, 1_800_000_000.0)
    assert "demo/a" in st.strands
    assert collect.strand_sessions(items, fake.sessions) == {"demo-a": ("demo", "a")}
    evs = events.read(home, "demo")[0]
    assert not [e for e in evs if "unknown tmux session" in str(e.get("title", ""))]


def test_launch_unregistered_project_returns_1(home, capsys):
    assert cli.main(["launch", "--project", "nope", "--short", "a", "--model", "sonnet",
                     "--worktree", "/tmp", "--topic", "t"]) == 1
    assert "not registered" in capsys.readouterr().err


def test_launch_requires_model(home):
    assert cli.main(["launch", "--project", "nope", "--short", "a", "--worktree", "/tmp", "--topic", "t"]) == 2


def test_pick_host_cli_exit_75_when_low(home, fake, capsys):
    fake.meminfo = "MemTotal: 33554432 kB\nMemAvailable: 1048576 kB\n"  # 1 GB
    assert cli.main(["pick-host", "--project", "demo", "--short", "a"]) == 75
    assert "sf-status: no host has a free strand slot and passes the memory brake" in capsys.readouterr().err


def test_pick_host_cli_prints_local_host(home, fake, capsys):
    assert cli.main(["pick-host", "--project", "demo", "--short", "a"]) == 0
    assert capsys.readouterr().out.strip() == "local"


def test_deliver_unregistered_project_returns_1(home, capsys):
    assert cli.main(["deliver", "--project", "nope", "--strand", "a", "x"]) == 1
    assert "not registered" in capsys.readouterr().err


TRAIN_PLAN = ("| short | strand | approval | starts when | branch | base | migrations | may change |\n"
              "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
              '| zug-2-0-0 | Release train 2.0.0 | yes - "ja" | immediately | release/2.0.0 | | none | x |\n')


def _train_setup(cfg, project, tmp_path, fake):
    plan = Path(project.folder) / project.wave_plan
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text(TRAIN_PLAN)
    wt = tmp_path / "repo-zug-2-1-0"
    wt.mkdir()
    start_file(cfg, "zug-2-1-0")
    fake.sessions = [("demo-zug-2-0-0", str(tmp_path / "repo-zug-2-0-0"))]
    return wt


def test_launch_refuses_second_train_strand(cfg, project, fake, tmp_path, capsys):
    wt = _train_setup(cfg, project, tmp_path, fake)
    assert launch.launch(cfg, project, "zug-2-1-0", "sonnet", wt, "t") == 1
    assert fake.started == [] and "a train strand is already running" in capsys.readouterr().err


def test_launch_allows_train_strand_after_done(cfg, project, fake, tmp_path):
    wt = _train_setup(cfg, project, tmp_path, fake)
    events.append(Path(cfg.state_dir), "demo", {"kind": "report", "strand": "zug-2-0-0", "state": "done", "text": "x"})
    assert launch.launch(cfg, project, "zug-2-1-0", "sonnet", wt, "t") == 0
    assert fake.started[0][0] == "demo-zug-2-1-0"


def test_launch_of_other_strands_ignores_train_strand(cfg, project, worktree, fake, tmp_path):
    _train_setup(cfg, project, tmp_path, fake)
    start_file(cfg)
    assert launch.launch(cfg, project, "alpha", "sonnet", worktree, "t") == 0
