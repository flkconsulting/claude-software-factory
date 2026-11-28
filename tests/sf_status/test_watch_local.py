import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sf_status.watch import local

TZ = timezone(timedelta(hours=1))
NOW = datetime(2026, 11, 28, 10, 0, 0, tzinfo=TZ)
TODAY = date(2026, 11, 28)


def write_chat(home: Path, sid: str, cwd: str, state="working", last="2026-11-28T09:59:00+01:00"):
    d = home / ".claude" / "software-factory" / "chats"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sid}.json").write_text(json.dumps({
        "session_id": sid, "cwd": cwd, "project": Path(cwd).name, "state": state,
        "since": "2026-11-28T09:00:00+01:00", "last_event": last, "tool": None,
        "open_tool": None, "open_since": None, "entry": "cli", "editor": "cursor",
        "notified_at": None}), encoding="utf-8")


def write_reminders(path: Path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_chats_reads_state_files(tmp_path):
    write_chat(tmp_path, "a", "/Users/x/Alpha", "working")
    write_chat(tmp_path, "b", "/Users/x/Beta", "permission")
    got = local.chats(tmp_path, NOW)
    assert [c["session_id"] for c in got] == ["a", "b"]
    assert got[0] == {"session_id": "a", "cwd": "/Users/x/Alpha", "project": "Alpha",
                      "state": "working", "since": "2026-11-28T09:00:00+01:00",
                      "last_event": "2026-11-28T09:59:00+01:00"}
    assert got[1]["state"] == "permission"


def test_chats_empty_without_dir(tmp_path):
    assert local.chats(tmp_path, NOW) == []


def test_due_reminders_all_projects(tmp_path):
    write_reminders(tmp_path / ".claude" / "reminders.md", [
        "- [ ] 2026-11-28 14:30 | Beta | heute spaet",
        "- [ ] 2026-11-27 | Alpha | gestern",
        "- [ ] 2026-11-29 | Alpha | morgen",
        "- [x] 2026-11-28 | Alpha | erledigt",
        "- [ ] 2026-11-28 | * | heute ganztags",
    ])
    got = local.due_reminders(tmp_path, TODAY)
    assert got == [
        {"day": "2026-11-27", "time": None, "project": "Alpha", "text": "gestern",
         "when": "2026-11-27"},
        {"day": "2026-11-28", "time": None, "project": "*", "text": "heute ganztags",
         "when": "2026-11-28"},
        {"day": "2026-11-28", "time": "14:30", "project": "Beta", "text": "heute spaet",
         "when": "2026-11-28 14:30"},
    ]


def test_due_reminders_respects_reminders_file_setting(tmp_path):
    other = tmp_path / "x" / "r.md"
    write_reminders(other, ["- [ ] 2026-11-28 | Alpha | aus anderer Datei"])
    write_reminders(tmp_path / ".claude" / "reminders.md", ["- [ ] 2026-11-28 | Alpha | default"])
    (tmp_path / ".claude" / "software-factory.json").write_text(
        json.dumps({"reminders_file": "~/x/r.md"}), encoding="utf-8")
    assert [r["text"] for r in local.due_reminders(tmp_path, TODAY)] == ["aus anderer Datei"]


def test_due_reminders_unreadable_gives_empty(tmp_path):
    assert local.due_reminders(tmp_path, TODAY) == []


def test_reminders_agent_installed(tmp_path):
    assert local.reminders_agent_installed(tmp_path) is False
    plist = tmp_path / "Library" / "LaunchAgents" / "software-factory.reminders.plist"
    plist.parent.mkdir(parents=True)
    plist.write_text("<plist/>", encoding="utf-8")
    assert local.reminders_agent_installed(tmp_path) is True
