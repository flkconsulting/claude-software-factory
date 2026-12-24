import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "chat_state.py"
sys.path.insert(0, str(HOOK.parent))
import chat_state  # noqa: E402

TZ = timezone(timedelta(hours=1))
T0 = datetime(2026, 11, 28, 10, 0, 0, tzinfo=TZ)


def sf_dir(home: Path) -> Path:
    return home / ".claude" / "software-factory"


def chats(home: Path) -> Path:
    return sf_dir(home) / "chats"


def enable(home: Path, enabled=True):
    d = home / ".claude"
    d.mkdir(parents=True, exist_ok=True)
    (d / "software-factory.json").write_text(
        json.dumps({"chats": {"enabled": enabled}}), encoding="utf-8")


def run(payload, home: Path, env_extra=None, raw=None, now="2026-11-28T10:00:00+01:00"):
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin",
           "SF_CHATS_NOW": now, "SF_CHATS_NO_NOTIFY": "1"}
    env.update(env_extra or {})
    data = raw if raw is not None else json.dumps(payload)
    return subprocess.run([sys.executable, str(HOOK)], input=data,
                          capture_output=True, text=True, env=env, timeout=30)


def ev(name, **kw):
    d = {"hook_event_name": name, "session_id": "s1", "cwd": "/Users/x/Proj"}
    d.update(kw)
    return d


def apply(rec, name, secs=0, **kw):
    return chat_state.apply_event(rec, ev(name, **kw), T0 + timedelta(seconds=secs),
                                  "cli", "cursor")


def test_disabled_writes_nothing(tmp_path):
    r = run(ev("SessionStart"), tmp_path)
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""
    assert not sf_dir(tmp_path).exists()
    enable(tmp_path, False)
    r = run(ev("SessionStart"), tmp_path)
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""
    assert not sf_dir(tmp_path).exists()


@pytest.mark.parametrize("name,kw,state,open_tool,changed", [
    ("SessionStart", {}, "idle", None, True),
    ("UserPromptSubmit", {}, "working", None, True),
    ("PreToolUse", {"tool_name": "Bash"}, "working", "Bash", True),
    ("PermissionRequest", {"tool_name": "Bash"}, "permission", None, True),
    ("PostToolUse", {"tool_name": "Bash"}, "working", None, True),
    ("PostToolUseFailure", {"tool_name": "Bash"}, "working", None, True),
    ("Stop", {}, "idle", None, True),
])
def test_transitions_from_none(name, kw, state, open_tool, changed):
    rec, ch, _ = apply(None, name, **kw)
    assert rec.state == state and rec.open_tool == open_tool and ch is changed
    assert rec.session_id == "s1" and rec.cwd == "/Users/x/Proj" and rec.project == "Proj"
    assert rec.entry == "cli" and rec.editor == "cursor"


def test_ask_user_question_is_question():
    rec, ch, notify = apply(None, "PreToolUse", tool_name="AskUserQuestion")
    assert rec.state == "question" and rec.open_tool is None and ch and not notify


def test_failure_closes_open_tool():
    rec, _, _ = apply(None, "PreToolUse", tool_name="Bash")
    assert rec.open_tool == "Bash" and rec.open_since == T0.isoformat()
    rec, _, _ = apply(rec, "PostToolUseFailure", 5, tool_name="Bash")
    assert rec.open_tool is None and rec.open_since is None and rec.state == "working"


def test_denied_permission_then_stop_is_idle():
    rec, _, _ = apply(None, "PermissionRequest", tool_name="Bash")
    assert rec.state == "permission"
    rec, ch, _ = apply(rec, "Stop", 5)
    assert rec.state == "idle" and ch


def test_open_tool_change_reports_changed():
    rec, _, _ = apply(None, "UserPromptSubmit")
    rec, ch, _ = apply(rec, "PreToolUse", 1, tool_name="Bash")
    assert ch  # state same (working), open_tool changed
    rec, ch, _ = apply(rec, "PostToolUse", 2, tool_name="Bash")
    assert ch
    rec, ch, _ = apply(rec, "UserPromptSubmit", 3)
    assert not ch  # identical state and open_tool
    assert rec.last_event == (T0 + timedelta(seconds=3)).isoformat()


def test_notify_throttle_30s():
    rec, _, n1 = apply(None, "PermissionRequest", tool_name="Bash")
    rec, _, n2 = apply(rec, "PermissionRequest", 10, tool_name="Bash")
    rec, _, n3 = apply(rec, "PermissionRequest", 31, tool_name="Bash")
    assert (n1, n2, n3) == (True, False, True)
    assert rec.notified_at == (T0 + timedelta(seconds=31)).isoformat()


def test_since_kept_without_state_change():
    rec, _, _ = apply(None, "UserPromptSubmit")
    rec, _, _ = apply(rec, "PreToolUse", 3, tool_name="Bash")
    rec, _, _ = apply(rec, "PostToolUse", 6, tool_name="Bash")
    assert rec.since == T0.isoformat()
    assert rec.last_event == (T0 + timedelta(seconds=6)).isoformat()
    rec, _, _ = apply(rec, "Stop", 9)
    assert rec.since == (T0 + timedelta(seconds=9)).isoformat()


def test_session_end_removes_record_and_file(tmp_path):
    rec, ch, _ = apply(None, "UserPromptSubmit")
    assert chat_state.apply_event(rec, ev("SessionEnd"), T0, None, "cursor")[0] is None
    assert chat_state.apply_event(None, ev("SessionEnd"), T0, None, "cursor")[0] is None
    enable(tmp_path)
    assert run(ev("UserPromptSubmit"), tmp_path).returncode == 0
    assert (chats(tmp_path) / "s1.json").exists()
    r = run(ev("SessionEnd"), tmp_path)
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""
    assert not (chats(tmp_path) / "s1.json").exists()


def test_orphans_dropped_after_24h(tmp_path):
    d = tmp_path / "c"
    old, _, _ = chat_state.apply_event(None, ev("Stop", session_id="old"), T0 - timedelta(hours=25), None, "cursor")
    new, _, _ = chat_state.apply_event(None, ev("Stop", session_id="new"), T0 - timedelta(hours=23), None, "cursor")
    chat_state.save(d, old)
    chat_state.save(d, new)
    got = chat_state.load_all(d, T0)
    assert [r.session_id for r in got] == ["new"]
    assert not (d / "old.json").exists() and (d / "new.json").exists()


def test_corrupt_file_skipped(tmp_path):
    d = tmp_path / "c"
    d.mkdir()
    (d / "x.json").write_text("{", encoding="utf-8")
    (d / "y.json").write_text('{"session_id": 1}', encoding="utf-8")
    rec, _, _ = apply(None, "Stop")
    chat_state.save(d, rec)
    assert [r.session_id for r in chat_state.load_all(d, T0)] == ["s1"]
    assert chat_state.load_all(tmp_path / "missing", T0) == []


def test_record_roundtrip_and_invalid():
    rec, _, _ = apply(None, "PermissionRequest", tool_name="Bash")
    assert chat_state.Record.from_dict(rec.to_dict()) == rec
    bad = rec.to_dict()
    del bad["state"]
    assert chat_state.Record.from_dict(bad) is None
    bad = rec.to_dict()
    bad["state"] = "nonsense"
    assert chat_state.Record.from_dict(bad) is None
    assert chat_state.Record.from_dict("x") is None


@pytest.mark.parametrize("raw", ["not json", "[]", "{}", None])
def test_bad_input_silent_exit_0(tmp_path, raw):
    enable(tmp_path)
    payload = ev("Foo")
    r = run(payload, tmp_path, raw=raw)
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""
    assert not list(chats(tmp_path).glob("*.json")) if chats(tmp_path).exists() else True


def test_missing_cwd_or_session_writes_nothing(tmp_path):
    enable(tmp_path)
    for payload in ({"hook_event_name": "Stop", "session_id": "s"},
                    {"hook_event_name": "Stop", "cwd": "/p"}):
        r = run(payload, tmp_path)
        assert r.returncode == 0 and r.stdout == "" and r.stderr == ""
    assert not list(chats(tmp_path).glob("*.json")) if chats(tmp_path).exists() else True


def test_unwritable_dir_silent_exit_0(tmp_path):
    enable(tmp_path)
    sf_dir(tmp_path).write_text("i am a file", encoding="utf-8")
    r = run(ev("UserPromptSubmit"), tmp_path)
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""


def test_error_logged_in_errors_log(tmp_path, monkeypatch):
    d = tmp_path / "chats"
    d.mkdir()
    chat_state._log_error(d, "PreToolUse", "Bash", ValueError("x"))
    line = (d / "errors.log").read_text(encoding="utf-8")
    assert line.count("\n") == 1 and "PreToolUse" in line and "Bash" in line and "ValueError" in line
    for _ in range(250):
        chat_state._log_error(d, "E", None, KeyError("k"))
    assert len((d / "errors.log").read_text(encoding="utf-8").splitlines()) <= 200


def test_session_id_sanitized(tmp_path):
    enable(tmp_path)
    r = run(ev("UserPromptSubmit", session_id="../x"), tmp_path)
    assert r.returncode == 0
    assert (chats(tmp_path) / "___x.json").exists()
    assert [p.name for p in sf_dir(tmp_path).iterdir()] == ["chats"]
    assert not (chats(tmp_path).parent / "x.json").exists()


@pytest.mark.parametrize("env,setting,want", [
    ({"CURSOR_WORKSPACE_LABEL": "x"}, "auto", "cursor"),
    ({"CURSOR_SPAWNED_BY_EXTENSION_ID": "x"}, "auto", "cursor"),
    ({}, "auto", "vscode"),
    ({"CURSOR_WORKSPACE_LABEL": "x"}, "vscode", "vscode"),
    ({}, "cursor", "cursor"),
])
def test_detect_editor(env, setting, want):
    assert chat_state.detect_editor(env, setting) == want


def test_nothing_stored_but_allowed_fields(tmp_path):
    enable(tmp_path)
    run(ev("PreToolUse", tool_name="Bash", prompt="SECRET-PROMPT",
           tool_input={"command": "SECRET-CMD"}, message="SECRET-MSG"), tmp_path)
    text = (chats(tmp_path) / "s1.json").read_text(encoding="utf-8")
    assert "SECRET" not in text
    assert set(json.loads(text)) == set(chat_state.Record.__dataclass_fields__)


def test_entrypoint_and_editor_stored(tmp_path):
    enable(tmp_path)
    run(ev("UserPromptSubmit"), tmp_path,
        env_extra={"CLAUDE_CODE_ENTRYPOINT": "claude-vscode", "CURSOR_WORKSPACE_LABEL": "x"})
    d = json.loads((chats(tmp_path) / "s1.json").read_text(encoding="utf-8"))
    assert d["entry"] == "claude-vscode" and d["editor"] == "cursor"


def stored(home: Path) -> dict:
    return json.loads((chats(home) / "s1.json").read_text(encoding="utf-8"))


def test_project_stays_when_the_chat_changes_folder(tmp_path):
    enable(tmp_path)
    env = {"CLAUDE_PROJECT_DIR": "/Users/x/Proj"}
    run(ev("SessionStart"), tmp_path, env)
    run(ev("Stop", cwd="/Users/x/Proj/docs/plans"), tmp_path, env)
    assert (stored(tmp_path)["project"], stored(tmp_path)["cwd"]) == ("Proj", "/Users/x/Proj")


def test_project_is_right_when_the_first_event_comes_from_a_subfolder(tmp_path):
    enable(tmp_path)
    run(ev("Stop", cwd="/Users/x/Proj/docs/plans"), tmp_path, {"CLAUDE_PROJECT_DIR": "/Users/x/Proj"})
    assert (stored(tmp_path)["project"], stored(tmp_path)["cwd"]) == ("Proj", "/Users/x/Proj")


@pytest.mark.parametrize("env", [{}, {"CLAUDE_PROJECT_DIR": ""}])
def test_without_project_dir_the_working_folder_counts(tmp_path, env):
    enable(tmp_path)
    run(ev("Stop", cwd="/Users/x/Other"), tmp_path, env)
    assert stored(tmp_path)["project"] == "Other"


def test_windows_cwd_project():
    rec, _, _ = chat_state.apply_event(None, ev("Stop", cwd="C:\\Users\\me\\Proj"), T0, None, "vscode")
    assert rec.project == "Proj"


def test_hook_roundtrip_states(tmp_path):
    enable(tmp_path)
    run(ev("UserPromptSubmit"), tmp_path)
    run(ev("PermissionRequest", tool_name="Bash"), tmp_path, now="2026-11-28T10:00:05+01:00")
    d = json.loads((chats(tmp_path) / "s1.json").read_text(encoding="utf-8"))
    assert d["state"] == "permission" and d["tool"] == "Bash" and d["notified_at"]
    assert sorted(p.name for p in chats(tmp_path).iterdir()) == ["index.html", "s1.json"]


CFG = type("C", (), {"chats": type("K", (), {"silent_minutes": 10, "questions": False})()})()


def test_non_string_event_name_is_not_logged(tmp_path, monkeypatch):
    import io

    enable(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(chat_state.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(chat_state.sys, "stdin", io.StringIO(json.dumps(
        ev("x", hook_event_name={"secret": "payload"}))))

    def boom(*a, **k):
        raise ValueError("boom")
    monkeypatch.setattr(chat_state, "apply_event", boom)
    assert chat_state.main([]) == 0
    log = (chats(tmp_path) / "errors.log").read_text(encoding="utf-8")
    assert "secret" not in log and "ValueError" in log


def test_rebuild_repeats_once_when_a_record_changed_meanwhile(tmp_path, monkeypatch):
    import chat_page

    d = chats(tmp_path)
    old, _, _ = chat_state.apply_event(None, ev("UserPromptSubmit"), T0, "cli", "cursor")
    chat_state.save(d, old)
    real, calls = chat_page.write_page, []

    def racing(directory, records, now, silent, questions):
        calls.append(1)
        if len(calls) == 1:  # another chat saves "permission" while we render
            new, _, _ = chat_state.apply_event(
                old, ev("PermissionRequest", tool_name="Bash"), T0, "cli", "cursor")
            chat_state.save(directory, new)
        return real(directory, records, now, silent, questions)

    monkeypatch.setattr(chat_page, "write_page", racing)
    chat_state._rebuild_page(d, T0, CFG)
    assert len(calls) == 2
    assert "wartet auf Freigabe" in (d / "index.html").read_text(encoding="utf-8")


def test_rebuild_no_extra_pass_when_nothing_changed(tmp_path, monkeypatch):
    import chat_page

    d = chats(tmp_path)
    old, _, _ = chat_state.apply_event(None, ev("UserPromptSubmit"), T0, "cli", "cursor")
    chat_state.save(d, old)
    os.utime(d / "s1.json", (1, 1))
    calls = []
    real = chat_page.write_page
    monkeypatch.setattr(chat_page, "write_page",
                        lambda *a: (calls.append(1), real(*a))[1])
    chat_state._rebuild_page(d, T0, CFG)
    assert len(calls) == 1


ASK = "**WARTET AUF DICH:** x?"
DONE = "**NICHTS OFFEN:** x"
BG = [{"type": "shell"}]


def applyq(rec, name, secs=0, entry="claude-vscode", **kw):
    return chat_state.apply_event(rec, ev(name, **kw), T0 + timedelta(seconds=secs),
                                  entry, "cursor", questions=True)


def test_stop_question_notifies_once_per_input():
    rec, _, n1 = applyq(None, "Stop", last_assistant_message=ASK)
    assert rec.state == "question" and n1
    rec, _, _ = applyq(rec, "UserPromptSubmit", 5, prompt="<task-notification>\nx")
    rec, _, n2 = applyq(rec, "Stop", 9, last_assistant_message=ASK)
    assert rec.state == "question" and not n2            # woken by background work
    rec, _, _ = applyq(rec, "UserPromptSubmit", 20, prompt="ja")
    rec, _, n3 = applyq(rec, "Stop", 30, last_assistant_message=ASK)
    assert n3


TURN = "**DU BIST DRAN:** C-14 pr\u00fcfen"


def test_stop_turn_is_silent_and_ends_with_the_next_input():
    rec, page, n = applyq(None, "Stop", last_assistant_message=TURN, background_tasks=BG)
    assert (rec.state, n, page) == ("idle", False, True) and rec.turn_since
    assert chat_state.Record.from_dict(rec.to_dict()) == rec
    done, page, _ = applyq(rec, "Stop", 5, last_assistant_message=DONE)
    assert done.turn_since is None and page                # the page tells the two apart
    rec, _, _ = applyq(rec, "UserPromptSubmit", 10, prompt="okay")
    assert rec.state == "working" and rec.turn_since is None
    rec, _, n = applyq(rec, "Stop", 20, last_assistant_message=ASK)
    assert rec.state == "question" and n                   # a real question still notifies


def test_helper_agent_does_not_end_the_turn():
    rec, _, _ = applyq(None, "Stop", last_assistant_message=TURN)
    rec, _, _ = applyq(rec, "PreToolUse", 5, tool_name="Bash", agent_id="a1")
    assert rec.state == "idle" and rec.turn_since
    rec, _, n = applyq(rec, "PermissionRequest", 10, tool_name="Bash", agent_id="a1")
    assert rec.state == "permission" and n
    rec, _, _ = applyq(rec, "PostToolUse", 15, tool_name="Bash", agent_id="a1")
    assert rec.state == "idle" and rec.turn_since


def test_turn_needs_the_setting():
    rec, _, _ = chat_state.apply_event(None, ev("Stop", last_assistant_message=TURN), T0,
                                       "claude-vscode", "cursor")
    assert rec.state == "idle" and rec.turn_since is None


def test_stop_done_is_silent():
    rec, _, n = applyq(None, "Stop", last_assistant_message=DONE, background_tasks=[])
    assert (rec.state, n) == ("idle", False)


def test_stop_with_background_work():
    rec, _, n = applyq(None, "Stop", last_assistant_message=DONE, background_tasks=BG)
    assert (rec.state, rec.background_since, n) == ("working", T0.isoformat(), False)
    rec, _, n = applyq(rec, "Stop", 9, last_assistant_message=ASK, background_tasks=BG)
    assert (rec.state, rec.background_since, n) == ("question", None, True)


def test_ask_user_question_notifies_once():
    rec, _, n1 = applyq(None, "PreToolUse", tool_name="AskUserQuestion")
    rec, _, n2 = applyq(rec, "PermissionRequest", 1, tool_name="AskUserQuestion")
    assert (n1, n2, rec.state) == (True, False, "question")
    rec, _, _ = applyq(rec, "PostToolUse", 5, tool_name="AskUserQuestion")
    assert rec.state == "working"
    _, _, n3 = applyq(rec, "PreToolUse", 9, tool_name="AskUserQuestion")
    assert n3


def test_subagent_tools_keep_the_question():
    rec, _, _ = applyq(None, "Stop", last_assistant_message=ASK, background_tasks=BG)
    for name in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
        rec, changed, n = applyq(rec, name, 5, tool_name="Bash", agent_id="a1")
        assert (rec.state, changed, n) == ("question", False, False)
    rec, _, n = applyq(rec, "PermissionRequest", 6, tool_name="Bash", agent_id="a1")
    assert (rec.state, n) == ("permission", True)


@pytest.mark.parametrize("error,cause", [
    ("authentication_failed", "Anmeldung"), ("rate_limit", "Limit"), ("billing_error", "Abrechnung"),
    ("server_error", "Serverfehler"), ("max_output_tokens", "Fehler"), (None, "Fehler")])
def test_stop_failure(error, cause):
    rec, _, n = applyq(None, "StopFailure", error=error, last_assistant_message="SECRET")
    assert (rec.state, rec.cause, n) == ("failed", cause, True)
    assert chat_state.notification_text(rec) == f"Proj: abgebrochen ({cause})"
    rec, _, _ = applyq(rec, "UserPromptSubmit", 5, prompt="<task-notification>")
    assert rec.cause is None
    _, _, n = applyq(rec, "StopFailure", 9, error=error)
    assert not n


def test_sdk_runs_never_notify():
    for kw in ({"name": "Stop"}, {"name": "StopFailure", "error": "rate_limit"}):
        _, _, n = applyq(None, entry="sdk-cli", **kw)
        assert not n


def test_compact_keeps_the_chat():
    rec, _, _ = applyq(None, "PreToolUse", tool_name="Bash")
    new, changed, _ = applyq(rec, "SessionStart", 5, source="compact")
    assert (new.state, new.open_tool, changed) == ("working", "Bash", False)
    asked, _, _ = applyq(None, "Stop", last_assistant_message=ASK)
    new, _, _ = applyq(asked, "SessionStart", 5, source="compact")
    assert new.asked_at == asked.asked_at


def test_switched_off_is_as_before():
    rec, _, n = apply(None, "Stop", last_assistant_message=ASK)
    assert (rec.state, n) == ("idle", False)
    assert apply(rec, "StopFailure", error="rate_limit") == (rec, False, False)


def test_old_state_file_still_loads():
    d = apply(None, "Stop")[0].to_dict()
    for k in ("cause", "background_since", "asked_at", "failed_at"):
        del d[k]
    assert chat_state.Record.from_dict(d) is not None


def test_background_work_and_new_cause_rebuild_the_page():
    rec, _, _ = applyq(None, "UserPromptSubmit", prompt="x")
    rec, changed, _ = applyq(rec, "Stop", 5, last_assistant_message=DONE, background_tasks=BG)
    assert rec.state == "working" and changed
    rec, changed, _ = applyq(rec, "UserPromptSubmit", 9, prompt="<task-notification>")
    assert rec.background_since is None and changed
    rec, _, _ = applyq(rec, "StopFailure", 10, error="rate_limit")
    _, changed, _ = applyq(rec, "StopFailure", 11, error="server_error")
    assert changed


def test_subagent_failure_is_not_the_chats_failure():
    rec, _, _ = applyq(None, "UserPromptSubmit", prompt="x")
    new, changed, n = applyq(rec, "StopFailure", 5, error="rate_limit", agent_id="a1")
    assert (new.state, new.cause, changed, n) == ("working", None, False, False)


def test_notification_texts():
    rec, _, _ = applyq(None, "PermissionRequest", tool_name="Bash")
    assert chat_state.notification_text(rec) == "Proj: wartet auf Freigabe (Bash)"
    rec, _, _ = applyq(None, "Stop", last_assistant_message=ASK)
    assert chat_state.notification_text(rec) == "Proj: Frage an dich"


def test_no_text_stored_with_questions_on(tmp_path):
    enable(tmp_path)
    (tmp_path / ".claude" / "software-factory.json").write_text(
        json.dumps({"chats": {"enabled": True, "questions": True}}), encoding="utf-8")
    for payload, state in (
        (ev("Stop", last_assistant_message="SECRET?",
            background_tasks=[{"type": "shell", "command": "SECRET"}]), "question"),
        (ev("StopFailure", last_assistant_message="SECRET", error_details="SECRET",
            error="rate_limit"), "failed"),
    ):
        r = run(payload, tmp_path)
        assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
        d = json.loads((chats(tmp_path) / "s1.json").read_text(encoding="utf-8"))
        assert d["state"] == state
        files = [p for p in chats(tmp_path).iterdir()]
        assert files and all("SECRET" not in p.read_text(encoding="utf-8") for p in files)


@pytest.mark.parametrize("prompt", [
    "Another Claude session sent a message:\n<agent-message from=\"a1\">x", "<agent-message from=\"a1\">x"])
def test_report_of_a_helper_agent_is_no_input(prompt):
    rec, _, n = applyq(None, "Stop", last_assistant_message=ASK)
    assert n
    rec, _, _ = applyq(rec, "UserPromptSubmit", 5, prompt=prompt)
    _, _, n = applyq(rec, "Stop", 9, last_assistant_message=ASK)
    assert not n


@pytest.mark.parametrize("name,kw,state,cause", [
    ("Stop", {"last_assistant_message": ASK}, "question", None),
    ("StopFailure", {"error": "rate_limit"}, "failed", "Limit")])
def test_permission_of_a_helper_agent_only_covers_the_question(name, kw, state, cause):
    rec, _, _ = applyq(None, name, **kw)
    for secs in (5, 40):  # two permissions in a row
        rec, _, n = applyq(rec, "PermissionRequest", secs, tool_name="Bash", agent_id="a1")
        assert (rec.state, n) == ("permission", True)
    rec, changed, n = applyq(rec, "PostToolUse", 50, tool_name="Bash", agent_id="a1")
    assert (rec.state, rec.cause, changed, n) == (state, cause, True, False)
    rec, _, _ = applyq(rec, "PermissionRequest", 90, tool_name="Bash", agent_id="a1")
    rec, _, _ = applyq(rec, "UserPromptSubmit", 95, prompt="ja")
    rec, _, _ = applyq(rec, "PermissionRequest", 130, tool_name="Bash", agent_id="a1")
    rec, _, _ = applyq(rec, "PostToolUse", 135, tool_name="Bash", agent_id="a1")
    assert rec.state == "working"  # the user has answered meanwhile


def test_declined_dialog_does_not_silence_the_next_question():
    asked, _, _ = applyq(None, "PreToolUse", tool_name="AskUserQuestion")
    asked, _, n = applyq(asked, "PermissionRequest", 1, tool_name="AskUserQuestion")
    assert not n
    _, _, n = applyq(asked, "Stop", 9, last_assistant_message=ASK)
    assert n
    _, _, n = applyq(asked, "PreToolUse", 9, tool_name="AskUserQuestion")
    assert n
    rec, _, _ = applyq(asked, "PreToolUse", 9, tool_name="Bash")
    _, _, n = applyq(rec, "Stop", 12, last_assistant_message=ASK)
    assert n


def test_second_stop_without_input_stays_silent():
    rec, _, _ = applyq(None, "Stop", last_assistant_message=ASK)
    _, _, n = applyq(rec, "Stop", 5, last_assistant_message=ASK)  # a Stop hook made it go on
    assert not n


def aged(directory, name, state, **age):
    rec, _, _ = apply(None, "SessionStart")
    at = (T0 - timedelta(**age)).isoformat()
    chat_state.save(directory, chat_state.replace(rec, session_id=name, state=state,
                                                  since=at, last_event=at))


def ids(records):
    return {r.session_id for r in records}


def test_open_questions_kept_seven_days(tmp_path):
    aged(tmp_path, "q6", "question", days=6)
    aged(tmp_path, "f6", "failed", days=6)
    aged(tmp_path, "q8", "question", days=8)
    aged(tmp_path, "i25", "idle", hours=25)
    assert ids(chat_state.load_all(tmp_path, T0, keep_questions=True)) == {"q6", "f6"}


def test_without_the_switch_questions_go_after_24h(tmp_path):
    aged(tmp_path, "q6", "question", days=6)
    assert chat_state.load_all(tmp_path, T0) == []


@pytest.mark.parametrize("questions,repeat,kept", [
    (True, True, True), (True, False, False), (False, True, False)])
def test_page_rebuild_keeps_open_questions_only_with_both_switches(tmp_path, questions, repeat, kept):
    enable(tmp_path)
    (tmp_path / ".claude" / "software-factory.json").write_text(json.dumps(
        {"chats": {"enabled": True, "questions": questions}, "alerts": {"mac_repeat": repeat}}),
        encoding="utf-8")
    aged(chats(tmp_path), "q6", "question", days=6)
    run(ev("UserPromptSubmit"), tmp_path)
    assert (chats(tmp_path) / "q6.json").exists() is kept


@pytest.mark.parametrize("name", ["PostToolUse", "PostToolUseFailure"])
def test_parallel_tool_does_not_end_the_dialog(name):
    rec, _, _ = applyq(None, "PreToolUse", tool_name="Read")
    rec, _, _ = applyq(rec, "PreToolUse", 1, tool_name="AskUserQuestion")
    asked = rec.asked_at
    rec, _, notify = applyq(rec, name, 2, tool_name="Read")
    assert (rec.state, rec.asked_at, notify) == ("question", asked, False)
    rec, _, _ = applyq(rec, "PostToolUse", 3, tool_name="AskUserQuestion")
    assert (rec.state, rec.asked_at) == ("working", None)


def test_page_rebuild_keeps_open_questions_with_phone_only(tmp_path):
    enable(tmp_path)
    (tmp_path / ".claude" / "software-factory.json").write_text(json.dumps(
        {"chats": {"enabled": True, "questions": True}, "alerts": {"phone": True}}), encoding="utf-8")
    aged(chats(tmp_path), "q6", "question", days=6)
    run(ev("UserPromptSubmit"), tmp_path)
    assert (chats(tmp_path) / "q6.json").exists()


def test_question_behind_a_permission_is_kept(tmp_path):
    aged(tmp_path, "p6", "permission", days=6)
    aged(tmp_path, "c6", "permission", days=6)
    rec = chat_state._load_one(tmp_path, "c6")
    chat_state.save(tmp_path, chat_state.replace(rec, covered="question"))
    assert ids(chat_state.load_all(tmp_path, T0, keep_questions=True)) == {"c6"}
