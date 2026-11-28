import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
sys.path.insert(0, str(HOOKS))
import chat_notify  # noqa: E402
import chat_state  # noqa: E402
from reminders import applescript  # noqa: E402


def have(*names):
    return lambda name: f"/bin/{name}" if name in names else None


def test_darwin_command():
    cmd = chat_notify.notify_command("darwin", 'T "x"', 'a\\b "c"')
    assert cmd[0] == "osascript" and cmd[1] == "-e"
    assert cmd[2] == applescript('T "x"', 'a\\b "c"')
    assert '\\"c\\"' in cmd[2] and "a\\\\b" in cmd[2]


def test_linux_with_and_without_notify_send():
    assert chat_notify.notify_command("linux", "T", "B", which=have("notify-send")) \
        == ["notify-send", "--", "T", "B"]
    assert chat_notify.notify_command("linux", "T", "B", which=have()) is None


def test_windows_escaping():
    cmd = chat_notify.notify_command("win32", "Claude-Chats", "O'Brien <x>: wartet",
                                     which=have("powershell"))
    assert cmd[:6] == ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle",
                       "Hidden", "-Command"]
    script = cmd[6]
    assert "O''Brien &lt;x&gt;: wartet" in script
    assert "O'Brien" not in script
    assert "ToastGeneric" in script
    assert chat_notify.notify_command("win32", "T", "B", which=have()) is None


def test_unknown_platform_none():
    assert chat_notify.notify_command("plan9", "T", "B", which=have("notify-send")) is None


def test_send_never_raises(monkeypatch):
    def boom(*a, **k):
        raise OSError("nope")
    monkeypatch.setattr(chat_notify.subprocess, "Popen", boom)
    monkeypatch.setattr(chat_notify.shutil, "which", have("notify-send"))
    chat_notify.send("linux", "T", "B")


def test_send_uses_detached_popen(monkeypatch):
    calls = []
    monkeypatch.setattr(chat_notify.subprocess, "Popen",
                        lambda cmd, **kw: calls.append((cmd, kw)))
    monkeypatch.setattr(chat_notify.shutil, "which", have("notify-send"))
    chat_notify.send("linux", "T", "B")
    cmd, kw = calls[0]
    assert cmd == ["notify-send", "--", "T", "B"]
    assert kw["stdin"] == kw["stdout"] == kw["stderr"] == subprocess.DEVNULL
    assert kw["start_new_session"] is True


def test_send_without_command_does_nothing(monkeypatch):
    monkeypatch.setattr(chat_notify.subprocess, "Popen",
                        lambda *a, **k: pytest.fail("must not start"))
    chat_notify.send("plan9", "T", "B")


def hook(monkeypatch, home, event, now, notify=True):
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".claude" / "software-factory.json").write_text(
        json.dumps({"chats": {"enabled": True, "notify": notify}}), encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("SF_CHATS_NOW", now)
    monkeypatch.delenv("SF_CHATS_NO_NOTIFY", raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    return chat_state.main([])


PERM = {"hook_event_name": "PermissionRequest", "session_id": "s1",
        "cwd": "/w/proj", "tool_name": "Bash"}


def test_hook_sends_once_on_permission(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(chat_notify, "send", lambda p, t, b: sent.append((t, b)))
    assert hook(monkeypatch, tmp_path, PERM, "2026-11-28T10:00:00+01:00") == 0
    assert sent == [("Claude-Chats", "proj: wartet auf Freigabe (Bash)")]
    hook(monkeypatch, tmp_path, PERM, "2026-11-28T10:00:10+01:00")
    assert len(sent) == 1


def test_hook_notify_false_sends_nothing(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(chat_notify, "send", lambda p, t, b: sent.append(b))
    hook(monkeypatch, tmp_path, PERM, "2026-11-28T10:00:00+01:00", notify=False)
    assert sent == []


@pytest.mark.parametrize("quote", ["\u2018", "\u2019", "\u201a", "\u201b", "'"])
def test_windows_all_single_quotes_doubled(quote):
    cmd = chat_notify.notify_command("win32", "T", f"a{quote};calc;{quote}",
                                     which=have("powershell"))
    assert f"a{quote}{quote};calc;{quote}{quote}" in cmd[6]


def test_linux_dash_project_name_is_not_an_option():
    cmd = chat_notify.notify_command("linux", "T", "-h: wartet", which=have("notify-send"))
    assert cmd.index("--") < cmd.index("-h: wartet")
