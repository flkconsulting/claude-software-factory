import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
sys.path.insert(0, str(HOOKS))
import chat_remind  # noqa: E402
import chat_state  # noqa: E402
from chat_state import Record  # noqa: E402
from phone_push import PushError  # noqa: E402
from remind_rules import Presence  # noqa: E402

TZ = timezone(timedelta(hours=1))
T0 = datetime(2026, 11, 28, 10, 0, 0, tzinfo=TZ)
AWAY, HERE = Presence(True, 0), Presence(False, 0)


def at(clock):
    h, m = clock.split(":")
    return T0.replace(hour=int(h), minute=int(m))


class Phone:
    def __init__(self):
        self.sent, self.cancelled, self.asked = [], [], 0
        self.state, self.send_error, self.cancel_error = "active", None, None

    def send(self, text, retry, expire):
        if self.send_error:
            raise self.send_error
        self.sent.append(text)
        return f"r{len(self.sent)}" if expire else None

    def receipt_state(self, receipt):
        self.asked += 1
        if isinstance(self.state, Exception):
            raise self.state
        return self.state

    def cancel(self, receipt):
        if self.cancel_error:
            raise self.cancel_error
        self.cancelled.append(receipt)


class World:
    """A home folder with chats, a fake phone and a fake screen."""

    def __init__(self, home):
        self.home, self.phone, self.notes, self.presence = home, Phone(), [], HERE
        self.looked = 0
        self.chats = chat_state.chats_dir(home)
        self.memory = home / ".claude" / "software-factory" / "state" / "chat-remind.json"
        self.beat = self.chats / "heartbeat.js"
        self.config()

    def config(self, chats=None, **alerts):
        (self.home / ".claude").mkdir(exist_ok=True)
        (self.home / ".claude" / "software-factory.json").write_text(json.dumps({
            "chats": {"enabled": True, "questions": True, **(chats or {})},
            "alerts": {"mac_repeat": True, "phone": True, **alerts}}), encoding="utf-8")

    def chat(self, project="proj-a", state="question", asked=T0, session=None):
        stamp = (asked or T0).isoformat()
        chat_state.save(self.chats, Record(
            session_id=session or f"id-{len(project)}-{ord(project[-1])}", cwd=f"/x/{project}",
            project=project, state=state, since=stamp, last_event=stamp, tool=None, open_tool=None,
            open_since=None, entry="claude-vscode", editor="cursor", notified_at=None,
            asked_at=asked.isoformat() if asked else None))

    def look(self):
        self.looked += 1
        return self.presence

    def tick(self, now=T0):
        chat_remind.tick(self.home, now, chat_remind.Deps(self.look, self.notes.append, self.phone))

    def ticks(self, start, end):
        now = at(start)
        while now <= at(end):
            self.tick(now)
            now += timedelta(seconds=30)

    def saved(self):
        return json.loads(self.memory.read_text(encoding="utf-8"))


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


NET = PushError("network", False)
REJECTED = PushError("http 400", True)


@pytest.mark.parametrize("chats,alerts", [
    ({}, {"mac_repeat": False, "phone": False}), ({"questions": False}, {}), ({"enabled": False}, {})])
def test_off_does_nothing(w, chats, alerts):
    w.config(chats, **alerts)
    w.chat()
    before = sorted(w.home.rglob("*"))
    w.ticks("10:00", "10:20")
    assert (w.notes, w.phone.sent, w.looked) == ([], [], 0) and sorted(w.home.rglob("*")) == before


def test_switched_off_while_ringing_ends_the_message(w):
    w.presence = AWAY
    w.chat()
    w.tick()
    w.config(mac_repeat=False, phone=False)
    w.phone.cancel_error = NET
    w.tick(at("10:01"))
    w.phone.cancel_error = None
    w.tick(at("10:02"))
    assert w.phone.cancelled == ["r1"] and not w.memory.exists()


def test_question_reminds_and_stops(w):
    w.chat()
    w.ticks("10:00", "10:05")
    assert w.notes == ["proj-a: Frage an dich"] and w.phone.sent == ["proj-a: Frage an dich"]
    w.chat(state="working", asked=None)
    w.ticks("10:06", "11:10")
    assert w.phone.cancelled == ["r1"] and len(w.notes) == 1 and len(w.phone.sent) == 1


def test_ack_is_read(w):
    w.presence = AWAY
    w.chat()
    w.tick()
    w.phone.state = "acked"
    w.ticks("10:01", "10:15")
    assert len(w.phone.sent) == 1 and len(w.notes) == 2 and w.phone.asked == 1
    assert w.phone.cancelled == []


@pytest.mark.parametrize("error,sent", [(NET, 1), (REJECTED, 1)])
def test_receipt_cannot_be_read(w, error, sent):
    w.presence = AWAY
    w.chat()
    w.tick()
    w.phone.state = error
    w.ticks("10:01", "10:03")
    assert len(w.phone.sent) == sent
    assert w.phone.asked == (5 if error is NET else 1)


def test_no_network_is_retried(w):
    w.chat()
    w.phone.send_error = NET
    w.ticks("10:00", "10:06")
    assert w.notes == ["proj-a: Frage an dich"] and w.phone.sent == []
    w.phone.send_error = None
    w.tick(at("10:07"))
    assert len(w.phone.sent) == 1
    log = (w.chats / "errors.log").read_text(encoding="utf-8").splitlines()
    assert len(log) == 1 and log[0].endswith("PushError") and "proj-a" not in log[0]


def test_rejected_phone(w):
    w.presence = AWAY
    w.chat()
    tries = []

    def send(text, retry, expire):
        tries.append(text)
        raise REJECTED
    w.phone.send = send
    w.ticks("10:00", "11:30")
    assert len(tries) == 2
    assert w.notes.count("Handy-Meldung geht nicht (http 400)") == 1
    assert w.notes.count("proj-a: Frage an dich") == 4


def test_cancel_failure_is_retried(w):
    w.presence = AWAY
    w.chat()
    w.tick()
    w.chat(state="idle", asked=None)
    w.phone.cancel_error = NET
    w.ticks("10:01", "10:03")
    w.phone.cancel_error = None
    w.ticks("10:04", "10:06")
    assert w.phone.cancelled == ["r1"]


def test_cancel_is_given_up(w):
    w.presence = AWAY
    w.chat()
    w.tick()
    w.chat(state="idle", asked=None)
    w.phone.cancel_error = REJECTED
    w.tick(at("10:01"))
    w.phone.cancel_error = None
    w.tick(at("10:02"))
    assert w.phone.cancelled == []
    w.chat(asked=at("10:03"))
    w.tick(at("10:03"))
    w.chat(state="idle", asked=None)
    w.phone.cancel_error = NET
    w.tick(at("10:04"))
    w.phone.cancel_error = None
    w.tick(at("13:05"))  # it has run out by itself
    assert w.phone.cancelled == []


def test_old_message_rings_on_until_the_new_one_is_out(w):
    w.presence = AWAY
    w.chat("proj-a")
    w.tick()
    w.chat("proj-b", asked=at("10:01"))
    w.phone.send_error = NET
    w.tick(at("10:01"))
    assert w.phone.cancelled == []
    w.phone.send_error = None
    w.tick(at("10:02"))
    assert w.phone.cancelled == ["r1"] and w.phone.sent[-1] == "2 Chats warten auf dich: proj-a, proj-b"
    w.chat("proj-a", state="idle", asked=None)
    w.chat("proj-b", state="idle", asked=None)
    w.tick(at("10:03"))
    assert w.phone.cancelled == ["r1", "r2"]


def test_answered_question_stops_ringing_even_if_the_next_cannot_be_sent(w):
    w.presence = AWAY
    w.chat("proj-a")
    w.tick()
    w.chat("proj-a", state="idle", asked=None)
    w.chat("proj-b", asked=at("10:01"))
    w.phone.send_error = NET
    w.tick(at("10:01"))
    assert w.phone.cancelled == ["r1"]


def test_notify_false_silences_mac(w):
    w.config({"notify": False})
    w.chat()
    w.ticks("10:00", "10:20")
    assert w.notes == [] and len(w.phone.sent) == 1


@pytest.mark.parametrize("text", [
    "{", "[]", '{"rules": 5}', '{"rules": {"items": [1], "phone": 3}, "cancel": 7, "dismissed": {}}',
    '{"rules": {"items": {"%s": {}}}}'])
def test_broken_state_file(w, text):
    w.chat()
    w.memory.parent.mkdir(parents=True)
    key = f"id-6-97|question|{T0.isoformat()}"
    w.memory.write_text(text.replace("%s", key), encoding="utf-8")
    w.tick(at("10:05"))
    assert w.notes == ["proj-a: Frage an dich"] and key in w.saved()["rules"]["items"]


def test_heartbeat_every_tick(w):
    w.tick()
    assert w.beat.read_text(encoding="utf-8") == f"window.SF_BEAT = {int(T0.timestamp() * 1000)};\n"
    assert w.looked == 0
    w.chat()
    w.presence = AWAY
    for minute, error in ((1, NET), (2, REJECTED)):
        w.phone.send_error = error
        now = T0 + timedelta(minutes=minute)
        w.tick(now)
        assert str(int(now.timestamp() * 1000)) in w.beat.read_text(encoding="utf-8")


def test_unwritable_memory_shows_nothing_and_no_heartbeat(w):
    w.chat()
    w.memory.parent.parent.mkdir(parents=True, exist_ok=True)
    w.memory.parent.write_text("not a folder", encoding="utf-8")
    w.tick(at("10:05"))
    assert w.notes == [] and w.phone.sent == [] and not w.beat.exists()


def test_dismiss(w, capsys):
    w.presence = AWAY
    w.chat()
    w.tick()
    assert chat_remind.dismiss(w.home, at("10:01"), "proj-x") == 0
    assert chat_remind.dismiss(w.home, at("10:01"), "proj-a") == 1
    w.ticks("10:02", "11:10")
    assert w.phone.cancelled == ["r1"] and w.notes == [] and len(w.phone.sent) == 1
    w.chat(asked=at("11:20"))
    w.ticks("11:20", "11:26")
    assert len(w.notes) == 1 and len(w.phone.sent) == 2


def test_state_has_no_plain_project(w):
    w.presence = AWAY
    w.chat()
    w.ticks("10:00", "10:06")
    text = w.memory.read_text(encoding="utf-8")
    assert "proj-a" not in text and "Frage" not in text


def test_presence_parses_ioreg():
    def run(argv, **kw):
        assert argv[0] == "/usr/sbin/ioreg" and kw["timeout"] == 5
        out = '  "IOConsoleLocked" = Yes\n' if "Root" in argv else '    "HIDIdleTime" = 81958024708\n'
        return SimpleNamespace(returncode=0, stdout=out)
    p = chat_remind.presence(run)
    assert p.locked is True and p.idle_seconds == pytest.approx(81.958, abs=0.01)

    def broken(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 5)
    assert chat_remind.presence(broken) == Presence(False, 0)


def cli(home, *args, now="2026-11-28T10:05:00+01:00"):
    # An empty PATH and a home without keychain entries: nothing real can be reached.
    env = {"HOME": str(home), "PATH": str(home), "SF_CHATS_NOW": now, "SF_CHATS_NO_NOTIFY": "1"}
    return subprocess.run([sys.executable, str(HOOKS / "chat_remind.py"), *args],
                          capture_output=True, text=True, env=env, timeout=30)


def test_command_line(w):
    w.config(phone=False)
    w.chat()
    r = cli(w.home, "--tick")
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "") and w.beat.exists()
    r = cli(w.home, "--list")
    assert r.returncode == 0 and "proj-a: Frage an dich" in r.stdout and "10:00" in r.stdout
    assert cli(w.home, "--dismiss", "proj-a").returncode == 0
    assert "nichts offen" in cli(w.home, "--list").stdout.lower()
    assert cli(w.home, "--nonsense").returncode == 2


def test_test_phone_reports_the_reason(monkeypatch, capsys):
    phone = Phone()
    assert chat_remind.test_phone(phone) == 0 and capsys.readouterr().out == "ok\n"
    assert phone.sent == ["Test"]
    phone.send_error = PushError("keys", True)
    assert chat_remind.test_phone(phone) == 1 and "keys" in capsys.readouterr().out


def test_second_run_waits_for_nobody(w):
    """A run that is still busy (slow network) keeps the next one out."""
    w.chat()
    with chat_remind.locked(w.home, wait=False) as first:
        assert first
        w.tick(at("10:05"))
    assert w.notes == []
    w.tick(at("10:06"))
    assert w.notes == ["proj-a: Frage an dich"]


@pytest.mark.parametrize("error", [PushError("keys", False), PushError("keys", True),
                                   PushError("http 429", True)])
@pytest.mark.parametrize("where", ["receipt", "cancel"])
def test_passing_error_does_not_leave_the_phone_ringing(w, error, where):
    w.presence = AWAY
    w.chat()
    w.tick()
    if where == "receipt":
        w.phone.state = error
        w.tick(at("10:01"))
        w.phone.state = "active"
        w.chat(state="working", asked=None)
    else:
        w.chat(state="working", asked=None)
        w.phone.cancel_error = error
        w.tick(at("10:01"))
        w.phone.cancel_error = None
    w.ticks("10:02", "10:14")
    assert w.phone.cancelled == ["r1"]


def test_rejected_requests_are_not_repeated_every_run(w):
    w.presence = AWAY
    w.chat()
    w.tick()
    w.phone.state = PushError("http 429", True)
    w.ticks("10:01", "10:30")
    assert w.phone.asked == 3


def test_unknown_receipt_is_gone(w):
    w.presence = AWAY
    w.chat()
    w.tick()
    w.phone.state = PushError("http 404", True)
    w.ticks("10:01", "10:30")
    assert w.phone.asked == 1 and w.saved()["rules"]["phone"] is None


def test_lost_answer_does_not_flood_the_phone(w):
    w.presence = AWAY
    w.chat()
    tries = []

    def send(text, retry, expire):
        tries.append(text)
        raise PushError("no answer", False, unclear=True)
    w.phone.send = send
    w.ticks("10:00", "10:29")
    assert len(tries) == 2
