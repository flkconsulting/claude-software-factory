"""Rules for repeating open questions on the Mac and sending them to the phone.

Pure functions: no files, no clock, no network. `plan` gets the remembered state and
what is open now and returns the new state and what to do; chat_remind carries it out.
Texts name project and kind only, never content.

The state is plain JSON:
{"items": {key: {"mac_next": iso|None, "phone": "none"|"sent"|"acked"|"expired",
                 "phone_at": iso|None}},
 "phone": {"receipt": str, "keys": [...]} | None}
"phone" is the message that is ringing now. Keys carry the session id, no project name.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from chat_state import Record, _parse_time
from sf_config import AlertsConfig

HOURLY = timedelta(hours=1)
MERGE = timedelta(minutes=5)         # a stage this close counts as told with the current one
SHORTEST_REPEAT = 15 * 60            # less time than this until the quiet hours: no repeats
NAMES_SHOWN = 5
KIND_TEXT = {"question": "Frage an dich", "failed": "abgebrochen",
             "permission": "wartet auf Freigabe"}


@dataclass(frozen=True)
class Issue:
    key: str
    project: str
    kind: str        # question | failed | permission
    since: datetime


@dataclass(frozen=True)
class Presence:
    locked: bool
    idle_seconds: float


@dataclass(frozen=True)
class MacNotify:
    text: str


@dataclass(frozen=True)
class PhoneSend:
    keys: tuple[str, ...]
    text: str
    retry: int
    expire: int      # 0 = simple message, no repeats


@dataclass(frozen=True)
class PhoneCancel:
    receipt: str


def issues(records: list[Record]) -> tuple[list[Issue], set[str]]:
    """(open issues, keys of questions that only pause while background work runs)."""
    open_: list[Issue] = []
    paused: set[str] = set()
    for rec in records:
        if rec.state == "idle" or (rec.entry or "").startswith("sdk-"):
            continue
        # asked_at and failed_at survive background work, so the rhythm goes on afterwards.
        stamps = {"question": rec.asked_at, "failed": rec.failed_at}
        current = rec.covered if rec.state == "permission" else rec.state
        for kind, stamp in stamps.items():
            if kind == current:
                open_.append(_issue(rec, kind, stamp or rec.since))
            elif stamp:
                paused.add(_key(rec, kind, stamp))
        if rec.state == "permission":
            open_.append(_issue(rec, "permission", rec.since))
    return open_, paused


def _key(rec: Record, kind: str, stamp: str) -> str:
    return f"{rec.session_id}|{kind}|{stamp}"


def _issue(rec: Record, kind: str, stamp: str) -> Issue:
    since = _parse_time(stamp) or _parse_time(rec.since)
    return Issue(_key(rec, kind, stamp), rec.project, kind, since)


def _clock(text: str) -> time:
    return time(int(text[:2]), int(text[3:]))


def quiet(now: datetime, cfg: AlertsConfig) -> bool:
    """In the quiet hours, in the time zone of `now`; equal bounds mean none."""
    start, end, t = _clock(cfg.quiet_from), _clock(cfg.quiet_to), now.time()
    return start <= t < end if start <= end else t >= start or t < end


def _seconds_to_quiet(now: datetime, cfg: AlertsConfig) -> float:
    if cfg.quiet_from == cfg.quiet_to:
        return float("inf")
    start = datetime.combine(now.date(), _clock(cfg.quiet_from), now.tzinfo)
    if start <= now:
        start += timedelta(days=1)
    return (start - now).total_seconds()


def _last_morning(now: datetime, cfg: AlertsConfig) -> datetime:
    morning = datetime.combine(now.date(), _clock(cfg.quiet_to), now.tzinfo)
    return morning if morning <= now else morning - timedelta(days=1)


def _next_stage(since: datetime, after: datetime, cfg: AlertsConfig) -> datetime:
    """The first reminder strictly after `after`: the stages, then every hour."""
    for minutes in cfg.repeat_minutes:
        stage = since + timedelta(minutes=minutes)
        if stage > after:
            return stage
    last = since + timedelta(minutes=cfg.repeat_minutes[-1])
    return last + ((after - last) // HOURLY + 1) * HOURLY


def _text(named: list[Issue]) -> str:
    chats = {i.key.rsplit("|", 2)[0] for i in named}
    if len(chats) == 1:
        return f"{named[0].project}: {KIND_TEXT[named[0].kind]}"
    projects = list(dict.fromkeys(i.project for i in named))
    text = f"{len(chats)} Chats warten auf dich: " + ", ".join(projects[:NAMES_SHOWN])
    more = len(projects) - NAMES_SHOWN
    return f"{text} und {more} weitere" if more > 0 else text


def plan(state: dict, open_: list[Issue], paused: set[str], presence: Presence,
         now: datetime, cfg: AlertsConfig) -> tuple[dict, list]:
    """(new state, actions). The caller applies phone_sent once a message is out."""
    open_ = sorted(open_, key=lambda i: i.since)
    old = state.get("items", {})
    items = {k: dict(v) for k, v in old.items() if k in paused}
    for i in open_:
        first = i.since + timedelta(minutes=cfg.repeat_minutes[0])
        items[i.key] = dict(old.get(i.key) or {"mac_next": first.isoformat(), "phone": "none",
                                               "phone_at": None})
    new = {"items": items, "phone": copy.deepcopy(state.get("phone"))}
    silent = quiet(now, cfg)
    actions: list = []
    if cfg.mac_repeat and not silent:
        actions += _mac(items, open_, now, cfg)
    actions += _phone(new, open_, paused, presence, now, cfg, silent)
    return new, actions


def _mac(items: dict, open_: list[Issue], now: datetime, cfg: AlertsConfig) -> list:
    named = [i for i in open_ if items[i.key]["mac_next"]]
    stages = {i.key: datetime.fromisoformat(items[i.key]["mac_next"]) for i in named}
    if not any(stage <= now for stage in stages.values()):
        return []
    for i in named:
        stage = stages[i.key]
        if i.kind == "permission":  # nobody tells us that it was granted: only one reminder
            items[i.key]["mac_next"] = None
        elif stage - now <= MERGE:
            items[i.key]["mac_next"] = _next_stage(i.since, max(stage, now), cfg).isoformat()
    return [MacNotify(_text(named))]


def _phone(new: dict, open_: list[Issue], paused: set[str], presence: Presence,
           now: datetime, cfg: AlertsConfig, silent: bool) -> list:
    items = new["items"]
    morning = _last_morning(now, cfg)
    for i in open_:
        item = items[i.key]
        if i.kind != "permission" and item["phone"] in ("sent", "expired") and item["phone_at"] \
                and datetime.fromisoformat(item["phone_at"]) < morning:
            item["phone"] = "none"

    away = presence.locked or presence.idle_seconds >= cfg.phone_idle_minutes * 60
    wait = timedelta(minutes=cfg.phone_after_minutes)
    send: list[Issue] = []
    if cfg.phone and not silent and any(
            items[i.key]["phone"] == "none" and (away or now - i.since >= wait) for i in open_):
        send = [i for i in open_ if items[i.key]["phone"] == "none"
                or (i.kind != "permission" and items[i.key]["phone"] != "acked")]

    actions: list = []
    ringing = new["phone"]
    if ringing:
        # A permission alone does not justify that the phone goes on ringing.
        repeating = paused | {i.key for i in open_ if i.kind != "permission"}
        if send or not cfg.phone or not repeating & set(ringing["keys"]):
            actions.append(PhoneCancel(ringing["receipt"]))
            new["phone"] = None
            # A paused question that the next message leaves out has to ring again later.
            for key in set(ringing["keys"]) & paused & items.keys():
                items[key]["phone"] = "none"
    if send:
        expire = min(cfg.phone_hours * 3600, int(_seconds_to_quiet(now, cfg)))
        if expire < SHORTEST_REPEAT or all(i.kind == "permission" for i in send):
            expire = 0
        actions.append(PhoneSend(tuple(i.key for i in send), _text(send),
                                 cfg.phone_retry_minutes * 60, expire))
    return actions


def phone_sent(state: dict, send: PhoneSend, receipt: str | None, now: datetime) -> dict:
    new = copy.deepcopy(state)
    for key in send.keys:
        if key in new["items"]:
            new["items"][key].update(phone="sent", phone_at=now.isoformat())
    new["phone"] = {"receipt": receipt, "keys": list(send.keys)} if receipt else None
    return new


def phone_ended(state: dict, how: str) -> dict:
    """The ringing message was confirmed ("acked") or ran out ("expired")."""
    new = copy.deepcopy(state)
    for key in (new.get("phone") or {}).get("keys", []):
        if key in new["items"]:
            new["items"][key]["phone"] = how
    new["phone"] = None
    return new
