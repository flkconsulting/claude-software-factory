"""Desktop notifications for the chat overview (macOS, Linux, Windows).

Only a title and a short text (project and tool name) are passed. Arguments go to
the program as a list, never through a shell. send() never raises and never waits.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from typing import Callable
from xml.sax.saxutils import escape

from reminders import applescript

TOAST = (
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
    "ContentType = WindowsRuntime] > $null\n"
    "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, "
    "ContentType = WindowsRuntime] > $null\n"
    "$x = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
    "$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{t}</text>"
    "<text>{b}</text></binding></visual></toast>')\n"
    "$id = '{{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}}\\WindowsPowerShell\\v1.0\\powershell.exe'\n"
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($id)"
    ".Show([Windows.UI.Notifications.ToastNotification]::new($x))"
)


_PS_QUOTES = re.compile("['\u2018\u2019\u201a\u201b]")


def _ps(text: str) -> str:
    # PowerShell treats the curly single quotes like ASCII ' - double all of them.
    return _PS_QUOTES.sub(lambda m: m.group() * 2, escape(text))


def notify_command(platform: str, title: str, body: str,
                   which: Callable[[str], str | None] = shutil.which) -> list[str] | None:
    if platform == "darwin":
        return ["osascript", "-e", applescript(title, body)]
    if platform == "linux":
        return ["notify-send", "--", title, body] if which("notify-send") else None
    if platform == "win32":
        if not which("powershell"):
            return None
        script = TOAST.format(t=_ps(title), b=_ps(body))
        return ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                "-Command", script]
    return None


def send(platform: str, title: str, body: str) -> None:
    try:
        cmd = notify_command(platform, title, body, which=shutil.which)
        if cmd is None:
            return
        extra = ({"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
                 if platform == "win32" else {"start_new_session": True})
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **extra)
    except (OSError, ValueError):
        pass
