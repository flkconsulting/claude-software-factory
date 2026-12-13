"""effects.message_arrived: proof of delivery from the session transcript."""
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from sf_status import effects

TEXT = "Read follow-up 2 in /home/user/start/proj-a/s1.md."
SID = "11111111-2222-3333-4444-555555555555"
SINCE = datetime(2026, 12, 1, 9, 20, 50, tzinfo=timezone.utc)
AFTER, BEFORE = "2026-12-01T09:20:57.576Z", "2026-12-01T09:20:49.999Z"

USER = {"type": "user", "isSidechain": False, "timestamp": AFTER, "message": {"role": "user", "content": TEXT}}
QUEUED = {"type": "queue-operation", "operation": "enqueue", "timestamp": AFTER, "content": TEXT}
ABSORBED = {"type": "attachment", "isSidechain": False, "timestamp": AFTER,
            "attachment": {"type": "queued_command", "prompt": TEXT}}


@pytest.fixture
def strand(tmp_path, monkeypatch):
    """A live strand: pane 100 (shell) -> 200 (claude); returns a writer for its transcript."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    sessions = tmp_path / ".claude" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "200.json").write_text(json.dumps({"pid": 200, "sessionId": SID}), encoding="utf-8")
    folder = tmp_path / ".claude" / "projects" / "-home-user-proj-a-s1"
    folder.mkdir(parents=True)
    out = {"tmux": "100\n", "ps": "  1 0 100 0.0 init\n100 1 100 0.0 bash\n200 100 100 0.0 claude\n300 1 100 0.0 claude\n"}
    monkeypatch.setattr(effects, "_run", lambda args, **kw: subprocess.CompletedProcess(args, 0, out[args[0]], ""))

    def write(*records, sid=SID):
        lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
        (folder / f"{sid}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    write.out, write.sessions = out, sessions
    return write


@pytest.mark.parametrize("record", [USER, QUEUED, ABSORBED,
                                    {**USER, "message": {"content": [{"type": "text", "text": TEXT + "\n"}]}}])
def test_message_in_transcript_has_arrived(strand, record):
    strand({"type": "mode"}, "{broken " + TEXT, record)
    assert effects.message_arrived("proj-a-s1", TEXT, SINCE) is True


@pytest.mark.parametrize("record", [
    {**USER, "timestamp": BEFORE},  # an earlier send of the same pointer
    {**USER, "timestamp": None},
    {**USER, "isSidechain": True},
    {**USER, "message": {"content": f"Someone wrote: {TEXT}"}},  # quoted, not sent
    {**USER, "message": {"content": [{"type": "tool_result", "content": TEXT}]}},
    {**USER, "type": "assistant"},
    {**QUEUED, "operation": "remove"},
    {"type": "last-prompt", "lastPrompt": TEXT, "timestamp": AFTER},
    [TEXT],
])
def test_other_records_are_no_proof(strand, record):
    strand(record)
    assert effects.message_arrived("proj-a-s1", TEXT, SINCE) is False


def test_claude_as_the_pane_process_itself(strand):
    strand.out["tmux"] = "200\n"
    strand(USER)
    assert effects.message_arrived("proj-a-s1", TEXT, SINCE) is True


def test_transcript_of_another_session_is_no_proof(strand):
    other = SID.replace("1", "9")
    (strand.sessions / "300.json").write_text(json.dumps({"sessionId": other}), encoding="utf-8")
    strand(USER, sid=other)
    assert effects.message_arrived("proj-a-s1", TEXT, SINCE) is False


@pytest.mark.parametrize("content", ["{broken", "[]", "{}", '{"sessionId": "*"}', '{"sessionId": "../x"}'])
def test_unusable_session_file_is_no_proof(strand, content):
    strand(USER)
    (strand.sessions / "200.json").write_text(content, encoding="utf-8")
    assert effects.message_arrived("proj-a-s1", TEXT, SINCE) is False


def test_no_tmux_is_no_proof(strand, monkeypatch):
    strand(USER)
    monkeypatch.setattr(effects, "_run", lambda args, **kw: None)
    assert effects.message_arrived("proj-a-s1", TEXT, SINCE) is False
