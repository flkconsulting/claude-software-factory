import json
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOKS_JSON = ROOT / "hooks" / "hooks.json"
PLUGIN_ROOT_VAR = "${CLAUDE_PLUGIN_ROOT}"


def _command_script(command):
    # Expected form: python3 "${CLAUDE_PLUGIN_ROOT}/hooks/<name>.py"
    parts = shlex.split(command)
    assert parts[0] == "python3", command
    assert len(parts) == 2, command
    return parts[1]


def _resolve(script):
    assert script.startswith(PLUGIN_ROOT_VAR + "/"), script
    return ROOT / script[len(PLUGIN_ROOT_VAR) + 1:]


CHAT_CMD = 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/chat_state.py"'
STRAND_CMD = 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/strand_watch.py"'


def test_hooks_registered():
    config = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
    hooks = config["hooks"]

    pre = hooks["PreToolUse"]
    assert [e["matcher"] for e in pre] == ["Agent|Task", "Bash", ""]
    pre_cmds = []
    for entry, name in zip(pre, ("model_choice.py", "wait_loop.py")):
        cmds = [h for h in entry["hooks"] if h["type"] == "command"]
        assert len(cmds) == 1
        assert cmds[0]["command"] == f'python3 "${{CLAUDE_PLUGIN_ROOT}}/hooks/{name}"'
        pre_cmds += cmds
    assert [h["command"] for h in pre[2]["hooks"]] == [CHAT_CMD, STRAND_CMD]

    ups = hooks["UserPromptSubmit"]
    assert len(ups) == 1
    assert "matcher" not in ups[0]
    ups_cmds = [h for h in ups[0]["hooks"] if h["type"] == "command"]
    assert [h["command"] for h in ups_cmds] == [
        'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/context_load.py"',
        'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/reminders.py"',
        CHAT_CMD,
    ]

    commands = [h["command"] for h in pre_cmds + ups_cmds]
    commands.append(pre[2]["hooks"][0]["command"])
    for event in ("SessionStart", "PermissionRequest", "PostToolUse",
                  "PostToolUseFailure", "Stop", "StopFailure", "SessionEnd"):
        entries = hooks[event]
        assert len(entries) == 1, event
        if event in ("PermissionRequest", "PostToolUse", "PostToolUseFailure"):
            assert entries[0]["matcher"] == "", event
        if event in ("PostToolUse", "Stop", "StopFailure"):
            assert [h["command"] for h in entries[0]["hooks"]] == [CHAT_CMD, STRAND_CMD], event
        chat = [h for h in entries[0]["hooks"] if h["command"] == CHAT_CMD]
        assert len(chat) == 1, event
        assert chat[0]["type"] == "command"
        assert chat[0]["timeout"] == 5
        commands.append(chat[0]["command"])
    assert pre[2]["hooks"][0]["timeout"] == 5
    assert ups_cmds[2]["timeout"] == 5

    strand_entries = [(pre[2], "PreToolUse")] + [
        (hooks[e][0], e) for e in ("PostToolUse", "Stop", "StopFailure")]
    for event, matcher in (("SubagentStart", None), ("SubagentStop", None),
                           ("Notification", "permission_prompt")):
        entries = hooks[event]
        assert len(entries) == 1, event
        assert entries[0].get("matcher") == matcher, event
        assert [h["command"] for h in entries[0]["hooks"]] == [STRAND_CMD], event
        strand_entries.append((entries[0], event))
    for entry, event in strand_entries:
        strand = [h for h in entry["hooks"] if h["command"] == STRAND_CMD]
        assert len(strand) == 1 and strand[0]["timeout"] == 5, event
        assert strand[0]["type"] == "command"
        commands.append(STRAND_CMD)

    for command in commands:
        script = _resolve(_command_script(command))
        assert script.is_file(), script


def test_chats_command_exists():
    text = (ROOT / "commands" / "chats.md").read_text(encoding="utf-8")
    assert 'python3 "${CLAUDE_PLUGIN_ROOT}/hooks/chat_state.py" --html' in text
