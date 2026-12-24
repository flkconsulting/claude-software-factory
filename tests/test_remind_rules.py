import copy
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))
import remind_rules as rr  # noqa: E402
from chat_state import Record  # noqa: E402
from remind_rules import Issue, MacNotify, PhoneCancel, PhoneSend, Presence  # noqa: E402
from sf_config import AlertsConfig  # noqa: E402

TZ = timezone(timedelta(hours=1))
T0 = datetime(2026, 11, 28, 10, 0, 0, tzinfo=TZ)
AWAY, HERE = Presence(True, 0), Presence(False, 0)
MAC = AlertsConfig(mac_repeat=True)
PHONE = AlertsConfig(phone=True)
BOTH = AlertsConfig(mac_repeat=True, phone=True)


def at(clock: str, day: int = 0) -> datetime:
    h, m = clock.split(":")
    return T0.replace(hour=int(h), minute=int(m)) + timedelta(days=day)


def issue(name, minutes_ago=0, kind="question", since=None):
    since = since or T0 - timedelta(minutes=minutes_ago)
    return Issue(f"id-{name}|{kind}|{since.isoformat()}", name, kind, since)


def run(state, open_, now, cfg, presence=HERE, paused=()):
    before = copy.deepcopy(state)
    new, actions = rr.plan(state, open_, set(paused), presence, now, cfg)
    assert state == before
    for action in actions:
        if isinstance(action, PhoneSend):
            new = rr.phone_sent(new, action, "r1" if action.expire else None, now)
    json.dumps(new)
    return new, actions


def loop(state, open_, start, end, cfg, presence=HERE):
    """Runs every 30 s, both ends included; returns the state and [(HH:MM, action)]."""
    log, now = [], start
    while now <= end:
        state, actions = run(state, [i for i in open_ if i.since <= now], now, cfg, presence)
        log += [(now.strftime("%H:%M"), a) for a in actions]
        now += timedelta(seconds=30)
    return state, log


def times(log, kind):
    return [t for t, a in log if isinstance(a, kind)]


def test_mac_stages():
    _, log = loop({}, [issue("proj-a")], T0, at("13:30"), MAC)
    assert log == [(t, MacNotify("proj-a: Frage an dich"))
                   for t in ("10:05", "10:15", "10:30", "11:00", "12:00", "13:00")]


def test_one_reminder_after_sleep():
    a = [issue("proj-a")]
    state, _ = run({}, a, T0, MAC)
    _, log = loop(state, a, at("14:20"), at("15:10"), MAC)
    assert times(log, MacNotify) == ["14:20", "15:00"]


def test_open_questions_are_combined():
    _, log = loop({}, [issue("a"), issue("b", -2)], T0, at("10:14"), MAC)
    assert log == [("10:05", MacNotify("2 Chats warten auf dich: a, b"))]


def test_long_list_is_cut():
    _, actions = run({}, [issue(n, 10) for n in "abcdefg"], T0, MAC)
    assert actions == [MacNotify("7 Chats warten auf dich: a, b, c, d, e und 2 weitere")]


def test_one_chat_with_question_and_permission_counts_once():
    q = issue("a", 10)
    p = Issue(q.key.replace("question", "permission"), "a", "permission", q.since)
    assert run({}, [q, p], T0, MAC)[1] == [MacNotify("a: Frage an dich")]


@pytest.mark.parametrize("kind,text", [
    ("failed", "a: abgebrochen"), ("permission", "a: wartet auf Freigabe")])
def test_texts(kind, text):
    assert run({}, [issue("a", 10, kind)], T0, MAC)[1] == [MacNotify(text)]


def test_permission_once():
    _, log = loop({}, [issue("a", kind="permission")], T0, at("13:30"), BOTH)
    assert times(log, MacNotify) == ["10:05"]
    sends = [a for _, a in log if isinstance(a, PhoneSend)]
    assert len(sends) == 1 and sends[0].expire == 0


def test_permission_named_early_is_not_repeated_again():
    cfg = AlertsConfig(mac_repeat=True, repeat_minutes=(20, 40))
    _, log = loop({}, [issue("a"), issue("p", -10, "permission")], T0, at("10:39"), cfg)
    assert times(log, MacNotify) == ["10:20"]


@pytest.mark.parametrize("presence", [AWAY, Presence(False, 120)])
def test_phone_at_once_when_away(presence):
    a = issue("a")
    _, actions = run({}, [a], T0, BOTH, presence)
    assert actions == [PhoneSend((a.key,), "a: Frage an dich", 900, 10800)]


def test_phone_after_five_minutes_when_here():
    _, log = loop({}, [issue("a")], T0, at("10:40"), PHONE, Presence(False, 119))
    assert times(log, PhoneSend) == ["10:05"]


def test_answer_cancels_phone():
    a = issue("a")
    state, _ = run({}, [a], T0, BOTH, AWAY)
    state, actions = run(state, [], at("10:01"), BOTH, AWAY)
    assert actions == [PhoneCancel("r1")] and state["items"] == {}
    assert run(state, [], at("10:02"), BOTH, AWAY)[1] == []


def test_second_question_replaces_phone_message():
    a, b = issue("a"), issue("b", -2)
    state, _ = run({}, [a], T0, BOTH, AWAY)
    _, actions = run(state, [a, b], at("10:02"), BOTH, AWAY)
    assert actions == [PhoneCancel("r1"),
                       PhoneSend((a.key, b.key), "2 Chats warten auf dich: a, b", 900, 10800)]


def test_one_of_two_answered_keeps_phone():
    a, b = issue("a"), issue("b")
    state, _ = run({}, [a, b], T0, BOTH, AWAY)
    assert run(state, [b], at("10:01"), BOTH, AWAY)[1] == []


def test_phone_does_not_ring_on_for_a_permission_alone():
    a, p = issue("a"), issue("p", kind="permission")
    state, actions = run({}, [a, p], T0, BOTH, AWAY)
    assert actions[0].expire == 10800
    state, actions = run(state, [p], at("10:01"), BOTH, AWAY)
    assert actions == [PhoneCancel("r1")]
    assert run(state, [p], at("10:02"), BOTH, AWAY)[1] == []


def test_ack_silences_phone_not_mac():
    a = [issue("a")]
    state, _ = run({}, a, T0, BOTH, AWAY)
    state = rr.phone_ended(state, "acked")
    _, log = loop(state, a, at("10:01"), at("07:30", 1), BOTH, AWAY)
    assert times(log, PhoneSend) == [] and times(log, PhoneCancel) == []
    assert times(log, MacNotify)[:3] == ["10:05", "10:15", "10:30"]
    assert times(log, MacNotify)[-1] == "07:00"


@pytest.mark.parametrize("clock,expire", [("20:00", 3600), ("20:45", 900), ("20:50", 0)])
def test_expire_ends_at_quiet_time(clock, expire):
    _, actions = run({}, [issue("a", since=at(clock))], at(clock), PHONE, AWAY)
    assert [a.expire for a in actions] == [expire]


@pytest.mark.parametrize("presence", [HERE, AWAY])
def test_quiet_hours(presence):
    a = [issue("a", since=at("20:58"))]
    state, _ = loop({}, a, at("20:58"), at("20:59"), BOTH, presence)
    state, log = loop(state, a, at("21:00"), at("07:00", 1) - timedelta(seconds=30), BOTH, presence)
    assert log == []
    _, log = loop(state, a, at("07:00", 1), at("07:30", 1), BOTH, presence)
    assert times(log, MacNotify) == ["07:00"] and times(log, PhoneSend) == ["07:00"]


def test_quiet_bounds():
    assert [rr.quiet(at(c), BOTH) for c in ("20:59", "21:00", "00:00", "06:59", "07:00")] == \
        [False, True, True, True, False]
    noon = AlertsConfig(quiet_from="12:00", quiet_to="13:00")
    assert [rr.quiet(at(c), noon) for c in ("11:59", "12:00", "13:00")] == [False, True, False]
    assert not rr.quiet(at("12:00"), AlertsConfig(quiet_from="12:00", quiet_to="12:00"))


def test_expired_comes_back_in_the_morning():
    a = [issue("a")]
    state, _ = run({}, a, T0, PHONE, AWAY)
    state = rr.phone_ended(state, "expired")
    state, log = loop(state, a, at("13:00"), at("06:59", 1), PHONE, AWAY)
    assert log == []
    _, log = loop(state, a, at("07:00", 1), at("09:00", 1), PHONE, AWAY)
    assert times(log, PhoneSend) == ["07:00"]


def test_permission_does_not_come_back_in_the_morning():
    p = [issue("p", kind="permission")]
    state, _ = run({}, p, T0, PHONE, AWAY)
    assert loop(state, p, at("07:00", 1), at("08:00", 1), PHONE, AWAY)[1] == []


def test_background_pauses():
    a = issue("a")
    state, _ = run({}, [a], T0, BOTH, AWAY)
    for clock in ("10:01", "10:06", "10:16"):
        state, actions = run(state, [], at(clock), BOTH, AWAY, paused=[a.key])
        assert actions == [] and a.key in state["items"]
    _, log = loop(state, [a], at("10:17"), at("11:10"), BOTH, AWAY)
    assert times(log, MacNotify) == ["10:17", "10:30", "11:00"] and times(log, PhoneSend) == []


def test_paused_question_left_out_of_a_new_message_rings_again():
    a, b = issue("a"), issue("b", -1)
    state, _ = run({}, [a], T0, BOTH, AWAY)
    state, actions = run(state, [b], at("10:01"), BOTH, AWAY, paused=[a.key])
    assert actions == [PhoneCancel("r1"), PhoneSend((b.key,), "b: Frage an dich", 900, 10800)]
    _, actions = run(state, [a, b], at("10:02"), BOTH, AWAY)
    assert actions[-1].keys == (a.key, b.key)


def test_new_input_starts_anew():
    a, later = issue("a"), issue("a", -20)
    state, _ = loop({}, [a], T0, at("10:16"), MAC)
    state, log = loop(state, [later], at("10:20"), at("10:36"), MAC)
    assert times(log, MacNotify) == ["10:25", "10:35"] and set(state["items"]) == {later.key}


def test_switches():
    a = [issue("a")]
    assert times(loop({}, a, T0, at("11:00"), PHONE)[1], MacNotify) == []
    assert times(loop({}, a, T0, at("11:00"), MAC, AWAY)[1], PhoneSend) == []
    state, _ = run({}, a, T0, BOTH, AWAY)
    state, actions = run(state, a, at("10:01"), MAC, AWAY)
    assert actions == [PhoneCancel("r1")]
    assert run(state, a, at("10:02"), MAC, AWAY)[1] == []


def rec(state, **kw):
    base = dict(session_id="s1", cwd="/x/proj-a", project="proj-a", state=state, since=T0.isoformat(),
                last_event=T0.isoformat(), tool=None, open_tool=None, open_since=None,
                entry="claude-vscode", editor="cursor", notified_at=None)
    return Record(**{**base, **kw})


def test_issues_from_records():
    asked, failed = at("09:00"), at("09:30")
    q, f = f"s1|question|{asked.isoformat()}", f"s1|failed|{failed.isoformat()}"
    p = f"s1|permission|{T0.isoformat()}"
    times_ = dict(asked_at=asked.isoformat())
    assert rr.issues([rec("question", **times_)]) == ([Issue(q, "proj-a", "question", asked)], set())
    assert rr.issues([rec("failed", failed_at=failed.isoformat())]) == \
        ([Issue(f, "proj-a", "failed", failed)], set())
    assert rr.issues([rec("permission")]) == ([Issue(p, "proj-a", "permission", T0)], set())
    assert rr.issues([rec("permission", covered="question", **times_)]) == \
        ([Issue(q, "proj-a", "question", asked), Issue(p, "proj-a", "permission", T0)], set())
    assert rr.issues([rec("working", **times_)]) == ([], {q})
    assert rr.issues([rec("permission", **times_)]) == ([Issue(p, "proj-a", "permission", T0)], {q})
    assert rr.issues([rec("idle", **times_), rec("question", entry="sdk-py", **times_)]) == ([], set())


def test_question_without_asked_at_counts_from_since():
    assert rr.issues([rec("question")])[0][0].since == T0
