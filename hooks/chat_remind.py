#!/usr/bin/env python3
"""Reminds of open questions of the chats on the Mac and on the phone.

launchd starts `--tick` every 30 seconds (see alerts_launcher). One run reads the state
files of the chats, lets remind_rules decide, carries the result out and ends. It does
nothing unless `chats.questions` and one of `alerts.mac_repeat` / `alerts.phone` are on.

    --tick               one run
    --list               what is open now
    --dismiss <project>  no more reminders of what is open in this project
    --test-phone         sends "Test" and prints ok or the reason

What was reported is kept in state/chat-remind.json (keys and times, no project name,
no text). chats/heartbeat.js tells the overview page that the runs still happen.
Failures go to chats/errors.log (action and error class only); the exit code is 0
except for --test-phone. SF_CHATS_NOW and SF_CHATS_NO_NOTIFY work as in chat_state.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import phone_push
from chat_state import _log_error, _now, _parse_time, chats_dir, load_all
from phone_push import PushError
from remind_rules import (KIND_TEXT, Issue, MacNotify, PhoneCancel, PhoneSend, Presence, issues,
                          phone_ended, phone_sent, plan)
from sf_config import Config, load_config

REJECTED_WAIT = timedelta(minutes=60)
UNCLEAR_WAIT = timedelta(minutes=15)  # the message may ring already, unknown to us
RECEIPT_WAIT = timedelta(minutes=10)  # after a rejected question about, or end of, a message
UNKNOWN = "http 404"                  # Pushover does not know the receipt: nothing rings
CANCEL_FOR = timedelta(hours=3)  # no message rings longer than this
IOREG_TIMEOUT = 5
PHONE_TEXT = {"none": "noch nicht am Handy", "sent": "am Handy gemeldet",
              "acked": "am Handy best\u00e4tigt", "expired": "am Handy abgelaufen"}


class Phone:
    """Pushover with the keys from the keychain, read when first needed."""

    def __init__(self):
        self._keys = None

    def _load(self):
        if self._keys is None:
            self._keys = phone_push.load_keys()
        return self._keys

    def send(self, text: str, retry: int, expire: int) -> str | None:
        return phone_push.send(self._load(), "Claude", text, retry, expire)

    def receipt_state(self, receipt: str) -> str:
        return phone_push.receipt_state(self._load(), receipt)

    def cancel(self, receipt: str) -> None:
        phone_push.cancel(self._load(), receipt)


@dataclass(frozen=True)
class Deps:
    presence: Callable[[], Presence]
    notify: Callable[[str], None]
    phone: Phone


def presence(run=subprocess.run) -> Presence:
    def ioreg(*args: str) -> str:
        try:
            return run(["/usr/sbin/ioreg", *args], capture_output=True, text=True,
                       errors="replace", timeout=IOREG_TIMEOUT).stdout
        except (OSError, subprocess.SubprocessError):
            return ""
    idle = re.search(r'"HIDIdleTime" = (\d+)', ioreg("-c", "IOHIDSystem", "-r", "-d", "1"))
    return Presence('"IOConsoleLocked" = Yes' in ioreg("-n", "Root", "-d1"),
                    int(idle.group(1)) / 1e9 if idle else 0)


def _active(cfg: Config) -> bool:
    return cfg.chats.enabled and cfg.chats.questions and (cfg.alerts.mac_repeat or cfg.alerts.phone)


def _memory_file(home: Path) -> Path:
    return home / ".claude" / "software-factory" / "state" / "chat-remind.json"


@contextmanager
def locked(home: Path, wait: bool):
    """Yields False when another run holds the lock and `wait` is off."""
    import fcntl

    path = _memory_file(home).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True


def _load_memory(home: Path) -> dict:
    """rules: see remind_rules · cancel: [[receipt, since, not before]] still to end ·
    dismissed: keys · phone_error: last reason · phone_wait, receipt_wait: no phone message,
    no question about the receipt before this time."""
    try:
        raw = json.loads(_memory_file(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    raw = raw if isinstance(raw, dict) else {}
    empty = {"rules": {}, "cancel": [], "dismissed": [], "phone_error": "", "phone_wait": "",
             "receipt_wait": ""}
    return {k: raw[k] if isinstance(raw.get(k), type(v)) else v for k, v in empty.items()}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _save_memory(home: Path, memory: dict) -> None:
    _write(_memory_file(home), json.dumps(memory))


def tick(home: Path, now: datetime, deps: Deps) -> None:
    cfg = load_config(home)
    active = _active(cfg)
    if not active and not _memory_file(home).exists():
        return
    try:
        with locked(home, wait=False) as mine:
            if not mine:
                return
            if active:
                _run(home, now, deps, cfg)
                _write(chats_dir(home) / "heartbeat.js",
                       f"window.SF_BEAT = {int(now.timestamp() * 1000)};\n")
            else:
                _wind_down(home, now, deps)
    except Exception as exc:
        # No heartbeat: the page then says that nobody reminds.
        _log_error(chats_dir(home), "remind", "tick", exc)


def _wind_down(home: Path, now: datetime, deps: Deps) -> None:
    """Switched off: a message that still rings is ended, then the memory goes."""
    memory = _load_memory(home)
    ringing = memory["rules"].get("phone")
    if isinstance(ringing, dict) and isinstance(ringing.get("receipt"), str):
        memory["cancel"].append([ringing["receipt"], now.isoformat(), now.isoformat()])
        memory["rules"] = {}
    _cancel_pending(home, memory, now, deps)
    if memory["cancel"]:
        _save_memory(home, memory)
    else:
        _memory_file(home).unlink()


def _run(home: Path, now: datetime, deps: Deps, cfg: Config) -> None:
    memory = _load_memory(home)
    memory["rules"] = _read_receipt(home, memory, now, deps)

    open_, paused = issues(load_all(chats_dir(home), now, keep_questions=True))
    known = paused | {i.key for i in open_}
    memory["dismissed"] = [k for k in memory["dismissed"] if k in known]
    open_ = [i for i in open_ if i.key not in memory["dismissed"]]
    paused -= set(memory["dismissed"])

    seen = deps.presence() if open_ else Presence(False, 0)
    try:
        rules, actions = plan(memory["rules"], open_, paused, seen, now, cfg.alerts)
    except (KeyError, TypeError, ValueError, AttributeError):  # damaged memory: start over
        memory["rules"] = {}
        rules, actions = plan({}, open_, paused, seen, now, cfg.alerts)

    # The message that rings now stays known until it is really ended. Saved before anything
    # is shown: if this fails, the same reminder must not come again every 30 seconds.
    ringing = memory["rules"].get("phone")
    memory["rules"] = {**rules, "phone": ringing}
    _save_memory(home, memory)

    for action in actions:
        if isinstance(action, MacNotify) and cfg.chats.notify:
            deps.notify(action.text)
    send = next((a for a in actions if isinstance(a, PhoneSend)), None)
    drop = any(isinstance(a, PhoneCancel) for a in actions)
    # The new message first, then the old one is ended: an outage must not silence both.
    if send and not _send(home, memory, send, now, deps, cfg) and ringing:
        needed = paused | {i.key for i in open_ if i.kind != "permission"}
        drop = not needed & set(ringing["keys"])
    if drop and ringing:
        memory["cancel"].append([ringing["receipt"], now.isoformat(), now.isoformat()])
        if memory["rules"]["phone"] == ringing:
            memory["rules"]["phone"] = None
    _cancel_pending(home, memory, now, deps)
    _save_memory(home, memory)


def _read_receipt(home: Path, memory: dict, now: datetime, deps: Deps) -> dict:
    """The rules' state after asking whether the ringing message was confirmed or ran out.
    After an error the receipt stays known, or the message could not be ended any more."""
    rules, wait = memory["rules"], _parse_time(memory["receipt_wait"])
    try:
        receipt = (rules.get("phone") or {}).get("receipt")
        if not receipt or (wait is not None and now < wait):
            return rules
        how = deps.phone.receipt_state(receipt)
        memory["receipt_wait"] = ""
    except PushError as exc:
        if exc.permanent:
            _log_error(chats_dir(home), "remind", "receipt", exc)
        if str(exc) != UNKNOWN:
            memory["receipt_wait"] = (now + RECEIPT_WAIT).isoformat() if exc.permanent else ""
            return rules
        how = "expired"
    except AttributeError:
        return {}
    try:
        return rules if how == "active" else phone_ended(rules, how)
    except (KeyError, TypeError, AttributeError):
        return {}


def _send(home: Path, memory: dict, send: PhoneSend, now: datetime, deps: Deps,
          cfg: Config) -> bool:
    wait = _parse_time(memory["phone_wait"])
    if wait is not None and now < wait:
        return False
    try:
        receipt = deps.phone.send(send.text, send.retry, send.expire)
    except PushError as exc:
        if str(exc) != memory["phone_error"]:  # told once per cause, not every run
            _log_error(chats_dir(home), "remind", "phone", exc)
            if exc.permanent and cfg.chats.notify:
                deps.notify(f"Handy-Meldung geht nicht ({exc})")
        memory["phone_error"] = str(exc)
        pause = REJECTED_WAIT if exc.permanent else UNCLEAR_WAIT if exc.unclear else None
        memory["phone_wait"] = (now + pause).isoformat() if pause else ""
        return False
    memory["rules"] = phone_sent(memory["rules"], send, receipt, now)
    memory["phone_error"] = memory["phone_wait"] = memory["receipt_wait"] = ""
    return True


def _cancel_pending(home: Path, memory: dict, now: datetime, deps: Deps) -> None:
    left = []
    for entry in memory["cancel"]:
        try:
            receipt, since, not_before = entry
            if now - datetime.fromisoformat(since) >= CANCEL_FOR:
                continue
            if now < datetime.fromisoformat(not_before):
                left.append(entry)
                continue
            deps.phone.cancel(receipt)
        except PushError as exc:
            if exc.permanent:
                _log_error(chats_dir(home), "remind", "cancel", exc)
            if str(exc) != UNKNOWN:
                again = now + RECEIPT_WAIT if exc.permanent else now
                left.append([receipt, since, again.isoformat()])
        except (TypeError, ValueError):
            pass
    memory["cancel"] = left


def _open_now(home: Path, now: datetime) -> tuple[list[Issue], dict]:
    memory = _load_memory(home)
    open_, _ = issues(load_all(chats_dir(home), now, keep_questions=True))
    return [i for i in open_ if i.key not in memory["dismissed"]], memory


def dismiss(home: Path, now: datetime, project: str) -> int:
    """Returns how many open things were dismissed; the next run ends the phone message."""
    with locked(home, wait=True):
        open_, memory = _open_now(home, now)
        keys = [i.key for i in open_ if i.project == project]
        if keys:
            memory["dismissed"] += keys
            _save_memory(home, memory)
    return len(keys)


def show(home: Path, now: datetime) -> None:
    cfg = load_config(home)
    open_, memory = _open_now(home, now)
    if not _active(cfg):
        print("Erinnerungen sind ausgeschaltet.")
    if memory["phone_error"]:
        print(f"Handy-Meldung geht nicht ({memory['phone_error']})")
    items = memory["rules"].get("items")
    for i in sorted(open_, key=lambda i: i.since):
        item = items.get(i.key) if isinstance(items, dict) else None
        phone = PHONE_TEXT.get(item.get("phone")) if isinstance(item, dict) else None
        print(f"{i.since.strftime('%d.%m. %H:%M')}  {i.project}: {KIND_TEXT[i.kind]}"
              + (f" ({phone})" if phone and cfg.alerts.phone else ""))
    if not open_:
        print("Nichts offen.")


def test_phone(phone: Phone, home: Path | None = None) -> int:
    try:
        phone.send("Test", 0, 0)
    except PushError as exc:
        print(f"Handy-Meldung geht nicht ({exc})")
        return 1
    if home is not None and _memory_file(home).exists():
        with locked(home, wait=True):  # it works again: do not wait out the hour
            memory = _load_memory(home)
            memory["phone_error"] = memory["phone_wait"] = ""
            _save_memory(home, memory)
    print("ok")
    return 0


def _notify(text: str) -> None:
    from chat_notify import send

    if not os.environ.get("SF_CHATS_NO_NOTIFY"):
        send(os.environ.get("SF_CHATS_PLATFORM") or sys.platform, "Claude-Chats", text)


def main(argv: list[str]) -> int:
    home = Path.home()
    try:
        if argv == ["--tick"]:
            tick(home, _now(), Deps(presence, _notify, Phone()))
        elif argv == ["--list"]:
            show(home, _now())
        elif len(argv) == 2 and argv[0] == "--dismiss":
            count = dismiss(home, _now(), argv[1])
            print(f"{argv[1]}: {count} abgewiesen" if count else f"{argv[1]}: nichts offen")
        elif argv == ["--test-phone"]:
            return test_phone(Phone(), home)
        else:
            print("usage: chat_remind.py --tick | --list | --dismiss <project> | --test-phone",
                  file=sys.stderr)
            return 2
    except Exception as exc:
        _log_error(chats_dir(home), "remind", argv[0], exc)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
