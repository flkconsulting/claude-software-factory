import json
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
sys.path.insert(0, str(HOOKS))
import chat_page  # noqa: E402
from chat_state import Record  # noqa: E402

TZ = timezone(timedelta(hours=1))
NOW = datetime(2026, 11, 28, 10, 0, 0, tzinfo=TZ)


def iso(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()


def rec(state="idle", project="proj", since=0, last=0, open_tool=None, open_ago=None,
        tool=None, entry="claude-vscode", cwd="/Users/x/proj", editor="cursor",
        cause=None, background_since=None):
    return Record(session_id=project, cwd=cwd, project=project, state=state,
                  since=iso(since), last_event=iso(last), tool=tool, open_tool=open_tool,
                  open_since=iso(open_ago) if open_ago is not None else None,
                  entry=entry, editor=editor, notified_at=None, cause=cause,
                  background_since=background_since)


@pytest.mark.parametrize("r,expected", [
    (rec("permission"), (0, "permission", "wartet auf Freigabe")),
    (rec("question"), (1, "question", "wartet auf dich (Frage)")),
    (rec("idle"), (3, "idle", "wartet auf dich")),
    (rec("working", last=1), (4, "working", "arbeitet")),
    (rec("working", last=9), (4, "working", "arbeitet")),
    (rec("working", last=10), (2, "still", "still seit 10 Min")),
    (rec("working", last=12), (2, "still", "still seit 12 Min")),
    (rec("working", last=12, open_tool="Bash", open_ago=12),
     (4, "working", "arbeitet: Bash seit 12 Min")),
    (rec("working", last=0, open_tool="Bash", open_ago=3), (4, "working", "arbeitet")),
])
def test_display_states(r, expected):
    assert chat_page.display(r, NOW, 10) == expected


def test_sort_order():
    records = [rec("idle", "idle1", since=5), rec("permission", "perm", since=1),
               rec("working", "work", last=1), rec("question", "quest", since=1),
               rec("working", "still", last=20), rec("idle", "idle0", since=9)]
    page = chat_page.render_html(records, NOW, 10)
    order = [page.index(f">{n}<") for n in ("perm", "quest", "still", "idle0", "idle1", "work")]
    assert order == sorted(order)


def test_title_counts_waiting():
    page = chat_page.render_html([rec("permission", "a"), rec("idle", "b"),
                                  rec("working", "c")], NOW, 10)
    assert "<title>(2) Claude-Chats</title>" in page
    page = chat_page.render_html([rec("working", "c")], NOW, 10)
    assert "<title>Claude-Chats</title>" in page


def test_empty_page():
    page = chat_page.render_html([], NOW, 10)
    assert "Keine laufenden Chats." in page
    assert "Stand 10:00:00" in page


def test_escaping():
    name = 'a<b>&"c\u00e4'
    page = chat_page.render_html([rec("idle", name, cwd="/Users/x/" + name)], NOW, 10)
    assert "a&lt;b&gt;&amp;&quot;c\u00e4" in page
    assert "<b>" not in page
    assert "%3C" in page and "%22" in page and "%C3%A4" in page
    assert 'href="cursor://file/Users/x/a%3Cb%3E%26%22c%C3%A4?windowId=_blank"' in page


def test_window_link():
    assert chat_page.window_link("/Users/me/p q", "cursor", "claude-vscode") == \
        "cursor://file/Users/me/p%20q?windowId=_blank"
    assert chat_page.window_link("C:\\Users\\me\\p", "vscode", None) == \
        "vscode://file/C:/Users/me/p?windowId=_blank"
    assert chat_page.window_link("/Users/me/p", "cursor", "cli") is None


def test_no_link_for_cli_chat():
    page = chat_page.render_html([rec("idle", "p", entry="cli")], NOW, 10)
    assert "<a " not in page


def test_refresh_and_no_external_refs():
    page = chat_page.render_html([rec("idle")], NOW, 10)
    assert 'http-equiv="refresh" content="5"' in page
    assert "http://" not in page and "https://" not in page and "src=" not in page


def test_tool_column_only_for_permission():
    page = chat_page.render_html([rec("permission", "a", tool="Bash"),
                                  rec("idle", "b", tool="Edit")], NOW, 10)
    assert "<td>Bash</td>" in page and "<td>Edit</td>" not in page


def test_write_page_is_atomic(tmp_path):
    path = chat_page.write_page(tmp_path / "chats", [rec()], NOW, 10)
    assert path.name == "index.html" and path.exists()
    assert [p.name for p in path.parent.iterdir()] == ["index.html"]


def env_for(home, **extra):
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "SF_CHATS_NOW": "2026-11-28T10:00:00+01:00",
           "SF_CHATS_NO_NOTIFY": "1", "SF_CHATS_NO_OPEN": "1"}
    env.update(extra)
    return env


def test_html_command_writes_and_prints_path(tmp_path):
    r = subprocess.run([sys.executable, str(HOOKS / "chat_state.py"), "--html"],
                       capture_output=True, text=True, env=env_for(tmp_path), timeout=30)
    page = tmp_path / ".claude" / "software-factory" / "chats" / "index.html"
    assert r.returncode == 0 and r.stdout.strip() == str(page)
    assert "Keine laufenden Chats." in page.read_text(encoding="utf-8")


def test_html_command_write_error_exit_1(tmp_path):
    (tmp_path / ".claude").write_text("not a directory", encoding="utf-8")
    r = subprocess.run([sys.executable, str(HOOKS / "chat_state.py"), "--html"],
                       capture_output=True, text=True, env=env_for(tmp_path), timeout=30)
    assert r.returncode == 1 and r.stderr and r.stdout == ""


def test_hook_rebuilds_page_on_state_change(tmp_path):
    claude = tmp_path / ".claude"
    claude.mkdir()
    (claude / "software-factory.json").write_text(
        json.dumps({"chats": {"enabled": True}}), encoding="utf-8")
    page = claude / "software-factory" / "chats" / "index.html"
    event = {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": "/Users/x/MyProj"}

    def run():
        return subprocess.run([sys.executable, str(HOOKS / "chat_state.py")],
                              input=json.dumps(event), capture_output=True, text=True,
                              env=env_for(tmp_path), timeout=30)

    assert run().returncode == 0
    assert "MyProj" in page.read_text(encoding="utf-8")
    page.write_text("sentinel", encoding="utf-8")
    run()
    assert page.read_text(encoding="utf-8") == "sentinel"


def test_window_link_unknown_editor_gives_no_link():
    assert chat_page.window_link("/Users/me/p", "evil:", None) is None
    assert chat_page.window_link("/Users/me/p", "", None) is None


@pytest.mark.parametrize("r,expected", [
    (rec("idle"), (5, "done", "fertig")),
    (rec("failed", cause="Anmeldung"), (1, "failed", "abgebrochen (Anmeldung)")),
    (rec("working", last=30, background_since=iso(30)), (4, "working", "arbeitet (Hintergrund)")),
    (rec("working", last=30), (2, "still", "still seit 30 Min")),
])
def test_display_with_questions(r, expected):
    assert chat_page.display(r, NOW, 10, True) == expected


def test_title_does_not_count_finished_chats():
    page = chat_page.render_html([rec("idle"), rec("question"), rec("failed", cause="Limit")], NOW, 10, True)
    assert "<title>(2) Claude-Chats</title>" in page


def test_script_leaves_background_rows_alone():
    page = chat_page.render_html([rec("working", last=30, background_since=iso(30))], NOW, 10, True)
    assert 'data-background="1"' in page and "row.dataset.background !== '1'" in page


def test_finished_row_keeps_its_look_when_the_script_runs():
    page = chat_page.render_html([rec("idle")], NOW, 10, True)
    assert 'data-state="done"' in page and '<td class="state done">fertig</td>' in page
    page = chat_page.render_html([rec("idle")], NOW, 10)
    assert 'data-state="idle"' in page and "wartet auf dich" in page


def test_hook_passes_the_setting_to_the_page(tmp_path):
    claude = tmp_path / ".claude"
    claude.mkdir()
    page = claude / "software-factory" / "chats" / "index.html"
    event = {"hook_event_name": "Stop", "session_id": "s1", "cwd": "/Users/x/proj-a",
             "last_assistant_message": "**NICHTS OFFEN:** x"}
    for questions, text in ((True, "fertig"), (False, "wartet auf dich")):
        (claude / "software-factory.json").write_text(
            json.dumps({"chats": {"enabled": True, "questions": questions}}), encoding="utf-8")
        for args in ([], ["--html"]):
            subprocess.run([sys.executable, str(HOOKS / "chat_state.py"), *args],
                           input=json.dumps(event), capture_output=True, text=True,
                           env=env_for(tmp_path), timeout=30, check=True)
        assert f">{text}</td>" in page.read_text(encoding="utf-8")


def test_page_without_repeat_is_unchanged():
    page = chat_page.render_html([rec("question")], NOW, 10, True)
    assert chat_page.render_html([rec("question")], NOW, 10, True, repeat=False) == page
    assert "heartbeat" not in page and "beat" not in page


def test_page_with_repeat_loads_the_heartbeat():
    page = chat_page.render_html([rec("question")], NOW, 10, True, repeat=True)
    assert '<script src="heartbeat.js"></script>' in page
    assert '<p id="beat" class="failed" hidden></p>' in page
    assert page.index('src="heartbeat.js"') < page.index("beatText(")


@pytest.mark.skipif(shutil.which("node") is None, reason="node")
def test_beat_text():
    page = chat_page.render_html([], NOW, 10, True, repeat=True)
    script = page.rsplit("<script>", 1)[1].split("</script>")[0]
    minute = 60000
    calls = f"[[10*{minute}, 8*{minute}], [10*{minute}, 7*{minute}], [10*{minute}, 6*{minute}], [5, undefined]]"
    code = ("var el = {hidden: true}, window = {};\n"
            "var document = {querySelectorAll: function () { return []; },"
            " getElementById: function () { return el; }};\n" + script +
            f"\nconsole.log(JSON.stringify({calls}.map(function (c) {{ return beatText(c[0], c[1]); }})"
            ".concat([el.hidden, el.textContent])));")
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True, timeout=30)
    off = "Es wird nicht erinnert (Dienst l\u00e4uft nicht)"
    assert json.loads(out.stdout) == [
        "", "Es wird nicht mehr erinnert (Dienst still seit 3 Min)",
        "Es wird nicht mehr erinnert (Dienst still seit 4 Min)", off, False, off]


@pytest.mark.parametrize("questions,alerts,shown", [
    (True, {"mac_repeat": True}, True), (True, {"phone": True}, True), (True, {}, False),
    (False, {"mac_repeat": True, "phone": True}, False)])
def test_hook_passes_repeat_to_the_page(tmp_path, questions, alerts, shown):
    claude = tmp_path / ".claude"
    claude.mkdir()
    (claude / "software-factory.json").write_text(json.dumps(
        {"chats": {"enabled": True, "questions": questions}, "alerts": alerts}), encoding="utf-8")
    subprocess.run([sys.executable, str(HOOKS / "chat_state.py"), "--html"], capture_output=True,
                   env=env_for(tmp_path), timeout=30, check=True)
    page = claude / "software-factory" / "chats" / "index.html"
    assert ("heartbeat.js" in page.read_text(encoding="utf-8")) is shown


def test_turn_row_is_shown_but_not_counted():
    turn = replace(rec("idle", "acceptance"), turn_since=NOW.isoformat())
    assert chat_page.display(turn, NOW, 10, True) == (2, "turn", "du bist dran")
    assert chat_page.display(turn, NOW, 10) == (3, "idle", "wartet auf dich")
    page = chat_page.render_html([rec("idle", "finished"), turn, rec("question", "quest")], NOW, 10, True)
    assert "<title>(1) Claude-Chats</title>" in page and 'data-state="turn"' in page
    order = [page.index(f">{n}<") for n in ("quest", "acceptance", "finished")]
    assert order == sorted(order)
