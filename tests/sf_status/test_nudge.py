from datetime import datetime, timedelta, timezone

import pytest

from sf_status import effects, events, launch, nudge
from sf_status.config import ServerConfig
from sf_status.projects import Project

T0 = datetime(2026, 11, 29, 9, 0, 0, tzinfo=timezone.utc)
HUNG_SCREEN = "work\nshell still running\n"
BUSY_SCREEN = "work\nshell still running\nesc to interrupt\n"


def at(minutes):
    return T0 + timedelta(minutes=minutes)


@pytest.fixture
def cfg_nudge(tmp_path) -> ServerConfig:
    return ServerConfig(enabled=True, state_dir=tmp_path, usage_report=False, nudge=True)


@pytest.fixture
def proj(tmp_path) -> Project:
    folder = tmp_path / "work" / "proj-a"
    folder.mkdir(parents=True)
    return Project(name="proj-a", title="A", folder=str(folder))


@pytest.fixture
def fx(tmp_path, proj, monkeypatch):
    """All effects faked; fx.screen / fx.children / fx.history can be changed per test."""
    class Fx:
        screen = HUNG_SCREEN
        children: list = []
        sent: list = []
        resent: list = []
        history_has_nudge = True
        arrived = False
        asked: list = []
        sessions = [("proj-a-s1", str(proj.folder))]
    f = Fx()
    f.sent, f.resent, f.asked = [], [], []
    monkeypatch.setattr(nudge, "SEND_WAIT_S", 0)
    monkeypatch.setattr(effects, "tmux_sessions", lambda: f.sessions)
    monkeypatch.setattr(effects, "capture_pane", lambda s: f.screen)
    monkeypatch.setattr(effects, "child_process_names", lambda s: f.children)
    monkeypatch.setattr(effects, "tmux_send", lambda s, t: f.sent.append((s, t)) or True)
    monkeypatch.setattr(effects, "capture_history", lambda s: nudge.NUDGE_TEXT if f.history_has_nudge else "")
    monkeypatch.setattr(effects, "message_arrived", lambda *a: f.asked.append(a) or f.arrived)
    monkeypatch.setattr(launch, "resend", lambda cfg, project, strand, seq, wait_s=20: f.resent.append((strand, seq)) or 0)
    return f


def evs(state):
    return events.read(state, "proj-a")[0]


def kinds(state, kind):
    return [e for e in evs(state) if e["kind"] == kind]


def test_hung_strand_nudged_once_per_hour(cfg_nudge, proj, state, fx):
    for m in (0, 10):
        nudge.run(cfg_nudge, [proj], state, at(m))
    assert fx.sent == [("proj-a-s1", nudge.NUDGE_TEXT)]
    ev = kinds(state, "nudge")
    assert len(ev) == 1 and ev[0]["case"] == "hung" and ev[0]["delivered"] is True and ev[0]["strand"] == "s1"
    nudge.run(cfg_nudge, [proj], state, at(71))
    assert len(fx.sent) == 2 and len(kinds(state, "nudge")) == 2


def test_hung_delivered_false_when_text_missing(cfg_nudge, proj, state, fx):
    fx.history_has_nudge = False
    nudge.run(cfg_nudge, [proj], state, at(0))
    assert kinds(state, "nudge")[0]["delivered"] is False


def test_hung_not_nudged_while_pytest_runs(cfg_nudge, proj, state, fx):
    fx.children = ["bash", "pytest"]
    nudge.run(cfg_nudge, [proj], state, at(0))
    assert fx.sent == [] and kinds(state, "nudge") == []
    fx.children = ["node"]  # node alone does not count as a child run
    nudge.run(cfg_nudge, [proj], state, at(1))
    assert len(fx.sent) == 1


def test_hung_not_nudged_when_busy_finished_or_no_pattern(cfg_nudge, proj, state, fx):
    fx.screen = BUSY_SCREEN
    nudge.run(cfg_nudge, [proj], state, at(0))
    fx.screen = "idle and fine\n"
    nudge.run(cfg_nudge, [proj], state, at(1))
    fx.screen = HUNG_SCREEN
    events.append(state, "proj-a", {"kind": "report", "strand": "s1", "state": "done", "text": "x"}, at(-5))
    nudge.run(cfg_nudge, [proj], state, at(2))
    assert fx.sent == []


def test_hung_notice_after_40_minutes_once_per_hang(cfg_nudge, proj, state, fx):
    nudge.run(cfg_nudge, [proj], state, at(0))
    nudge.run(cfg_nudge, [proj], state, at(39))
    assert kinds(state, "notice") == []
    nudge.run(cfg_nudge, [proj], state, at(41))
    nudge.run(cfg_nudge, [proj], state, at(50))
    notices = kinds(state, "notice")
    assert [n["title"] for n in notices] == ["s1: idle for 40 minutes without done"]
    assert notices[0]["level"] == "warning"
    fx.screen = BUSY_SCREEN  # hang ends, next one gets its own notice
    nudge.run(cfg_nudge, [proj], state, at(60))
    fx.screen = HUNG_SCREEN
    nudge.run(cfg_nudge, [proj], state, at(70))
    nudge.run(cfg_nudge, [proj], state, at(111))
    assert len(kinds(state, "notice")) == 2


def test_follow_up_supervisor_due_once(cfg_nudge, proj, state, fx):
    events.append(state, "proj-a", {"kind": "follow_up", "strand": "s1", "id": "f1", "on": "done",
                                    "step": "release", "who": "supervisor"}, at(-10))
    nudge.run(cfg_nudge, [proj], state, at(0))
    assert kinds(state, "follow_up_due") == []  # strand not done yet
    events.append(state, "proj-a", {"kind": "report", "strand": "s1", "state": "done", "text": "x"}, at(1))
    nudge.run(cfg_nudge, [proj], state, at(2))
    nudge.run(cfg_nudge, [proj], state, at(3))
    due = kinds(state, "follow_up_due")
    assert len(due) == 1 and due[0]["follow_up_id"] == "f1"


def test_follow_up_blocked_condition_not_met_by_done(cfg_nudge, proj, state, fx):
    events.append(state, "proj-a", {"kind": "follow_up", "strand": "s1", "id": "f1", "on": "blocked",
                                    "step": "release", "who": "supervisor"}, at(-10))
    events.append(state, "proj-a", {"kind": "report", "strand": "s1", "state": "done", "text": "x"}, at(1))
    nudge.run(cfg_nudge, [proj], state, at(2))
    assert kinds(state, "follow_up_due") == []


def test_follow_up_human_becomes_task(cfg_nudge, proj, state, fx):
    events.append(state, "proj-a", {"kind": "follow_up", "strand": "s1", "id": "f1", "on": "done",
                                    "step": "deploy-check", "who": "human"}, at(-10))
    events.append(state, "proj-a", {"kind": "follow_up", "strand": "s2", "id": "f2", "on": "done",
                                    "step": "deploy-check", "who": "human"}, at(-10))
    for s in ("s1", "s2"):
        events.append(state, "proj-a", {"kind": "report", "strand": s, "state": "done", "text": "x"}, at(1))
    nudge.run(cfg_nudge, [proj], state, at(2))
    nudge.run(cfg_nudge, [proj], state, at(3))
    tasks = kinds(state, "task")
    assert len(tasks) == 1  # same title: no second task
    assert tasks[0]["id"] == "fu-f1" and tasks[0]["title"] == "deploy-check"
    assert tasks[0]["why"] == "Follow-up after s1 (done)"


def undelivered(state, seq, minutes):
    events.append(state, "proj-a", {"kind": "undelivered", "strand": "s1", "seq": seq}, at(minutes))


def test_undelivered_resent_then_notice(cfg_nudge, proj, state, fx):
    fx.screen = "idle\n"  # no hang, only delivery is under test
    nudge.run(cfg_nudge, [proj], state, at(0))  # first run: empty marker records only
    undelivered(state, 2, 1)
    nudge.run(cfg_nudge, [proj], state, at(3))
    assert fx.resent == []
    nudge.run(cfg_nudge, [proj], state, at(7))
    assert fx.resent == [("s1", 2)]
    undelivered(state, 2, 7)  # resend wrote its own event: no second resend, timers stay
    nudge.run(cfg_nudge, [proj], state, at(12))
    assert fx.resent == [("s1", 2)] and kinds(state, "notice") == []
    nudge.run(cfg_nudge, [proj], state, at(17))
    nudge.run(cfg_nudge, [proj], state, at(30))
    notices = kinds(state, "notice")
    assert [n["title"] for n in notices] == ["follow-up 2 to s1 not delivered"]
    n = kinds(state, "nudge")
    assert len(n) == 1 and n[0]["case"] == "undelivered" and fx.resent == [("s1", 2)]


def test_undelivered_but_arrived_is_never_resent(cfg_nudge, proj, state, fx):
    fx.screen = "idle\n"
    nudge.run(cfg_nudge, [proj], state, at(0))
    undelivered(state, 2, 1)
    fx.arrived = True
    for m in (7, 17, 30):
        nudge.run(cfg_nudge, [proj], state, at(m))
    assert fx.resent == [] and kinds(state, "notice") == []
    assert [(e["strand"], e["seq"]) for e in kinds(state, "delivered")] == [("s1", 2)]
    session, text, since = fx.asked[0]
    assert session == "proj-a-s1"
    assert text == f"Read follow-up 2 in {state / 'start' / 'proj-a' / 's1.md'}."
    assert at(-5) < since < at(1) - timedelta(seconds=20)  # covers the wait of the first delivery


def test_resent_and_arrived_late_gives_no_notice(cfg_nudge, proj, state, fx):
    fx.screen = "idle\n"
    nudge.run(cfg_nudge, [proj], state, at(0))
    undelivered(state, 2, 1)
    nudge.run(cfg_nudge, [proj], state, at(7))
    assert fx.resent == [("s1", 2)]
    fx.arrived = True
    nudge.run(cfg_nudge, [proj], state, at(17))
    assert kinds(state, "notice") == [] and len(kinds(state, "delivered")) == 1


def test_undelivered_first_run_only_records(cfg_nudge, proj, state, fx):
    undelivered(state, 1, -1)
    nudge.run(cfg_nudge, [proj], state, at(10))
    nudge.run(cfg_nudge, [proj], state, at(30))
    assert fx.resent == [] and kinds(state, "notice") == []


def test_undelivered_delivered_or_old_is_left_alone(cfg_nudge, proj, state, fx):
    nudge.run(cfg_nudge, [proj], state, at(0))
    undelivered(state, 1, 1)
    events.append(state, "proj-a", {"kind": "delivered", "strand": "s1", "seq": 1}, at(2))
    undelivered(state, 2, 1 - 7 * 60)  # older than the window
    nudge.run(cfg_nudge, [proj], state, at(20))
    assert fx.resent == [] and kinds(state, "notice") == []


def test_one_failing_check_does_not_stop_the_others(cfg_nudge, proj, state, fx, monkeypatch):
    monkeypatch.setattr(nudge, "check_hung", lambda *a: 1 / 0)
    events.append(state, "proj-a", {"kind": "follow_up", "strand": "s1", "id": "f1", "on": "done",
                                    "step": "release", "who": "supervisor"}, at(-10))
    events.append(state, "proj-a", {"kind": "report", "strand": "s1", "state": "done", "text": "x"}, at(1))
    nudge.run(cfg_nudge, [proj], state, at(2))
    assert len(kinds(state, "follow_up_due")) == 1


def test_nudge_off_does_nothing(cfg, proj, state, fx, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("effect called")
    for name in ("tmux_sessions", "capture_pane", "tmux_send", "capture_history", "child_process_names"):
        monkeypatch.setattr(effects, name, boom)
    monkeypatch.setattr(launch, "resend", boom)
    nudge.run(cfg, [proj], state, at(0))
    assert not (state / "markers" / "nudge.json").exists()
    assert not (state / "events").exists()


def test_arrival_check_of_a_workbench_strand_asks_its_own_host(cfg_nudge, proj, state, fx, monkeypatch):
    from pathlib import Path
    asked = []

    class Ops:
        def start_file(self, strand):
            return Path("/home/user/.sf/server/start/proj-a") / f"{strand}.md"

        def arrived(self, session, text, since):
            asked.append((session, text))
            return True
    monkeypatch.setattr(launch, "ops_for", lambda cfg, project, host: asked.append(host) or Ops())
    events.append(state, "proj-a", {"kind": "start", "strand": "s1", "topic": "t", "text": "go", "host": "server-b"}, at(-60))
    fx.screen = "idle\n"
    nudge.run(cfg_nudge, [proj], state, at(0))
    undelivered(state, 2, 1)
    for m in (7, 17):
        nudge.run(cfg_nudge, [proj], state, at(m))
    assert fx.asked == [] and fx.resent == []  # server-a's own pointer is never checked
    assert asked[0] == "server-b"
    assert asked[1] == ("proj-a-s1", "Read follow-up 2 in /home/user/.sf/server/start/proj-a/s1.md.")
    assert [(e["strand"], e["seq"]) for e in kinds(state, "delivered")] == [("s1", 2)]


def test_follow_up_number_of_a_restarted_strand_is_new(cfg_nudge, proj, state, fx):
    nudge.run(cfg_nudge, [proj], state, at(0))
    undelivered(state, 1, 1)
    events.append(state, "proj-a", {"kind": "delivered", "strand": "s1", "seq": 1}, at(2))
    nudge.run(cfg_nudge, [proj], state, at(3))
    events.append(state, "proj-a", {"kind": "start", "strand": "s1", "topic": "t", "text": "x"}, at(10))
    undelivered(state, 1, 12)
    for m in (13, 18, 30):
        nudge.run(cfg_nudge, [proj], state, at(m))
    assert [n["title"] for n in kinds(state, "notice")] == ["follow-up 1 to s1 not delivered"]
