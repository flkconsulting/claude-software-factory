import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "context_load.py"


def run(payload, home: Path):
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    return subprocess.run(
        [sys.executable, str(HOOK)], input=json.dumps(payload),
        capture_output=True, text=True, env=env, timeout=30,
    )


def state_dir(home: Path) -> Path:
    return home / ".claude" / "software-factory" / "state"


def set_config(home: Path, **cfg) -> None:
    d = home / ".claude"
    d.mkdir(parents=True, exist_ok=True)
    (d / "software-factory.json").write_text(json.dumps(cfg))


def transcript(tmp_path: Path, load: int, name="t.jsonl") -> Path:
    usage = {"input_tokens": 10, "cache_read_input_tokens": load - 30,
             "cache_creation_input_tokens": 20, "output_tokens": 5}
    lines = [
        {"type": "user", "message": {"content": "hi"}},
        {"type": "assistant", "message": {"usage": {"input_tokens": 1}}},
        {"type": "assistant", "message": {"usage": usage}},
        {"type": "user", "message": {"content": "later"}},
    ]
    p = tmp_path / name
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    return p


def call(path, session="s1"):
    return {"session_id": session, "transcript_path": str(path)}


def test_below_threshold_silent(tmp_path):
    r = run(call(transcript(tmp_path, 100000)), tmp_path)
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""
    assert not state_dir(tmp_path).exists()


def test_stage1_once_per_session(tmp_path):
    t = transcript(tmp_path, 160000)
    r = run(call(t), tmp_path)
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "UserPromptSubmit"
    assert "threshold 1" in out["additionalContext"]
    assert "160000" in out["additionalContext"] or "160,000" in out["additionalContext"]
    r2 = run(call(t), tmp_path)
    assert r2.returncode == 0 and r2.stdout == ""


def test_stage2_warn_mode_context(tmp_path):
    set_config(tmp_path, mode="warn")
    r = run(call(transcript(tmp_path, 310000)), tmp_path)
    data = json.loads(r.stdout)
    assert "decision" not in data
    assert "threshold 2" in data["hookSpecificOutput"]["additionalContext"]


def test_stage2_block_mode_blocks_once(tmp_path):
    t = transcript(tmp_path, 310000)
    r = run(call(t), tmp_path)
    assert r.returncode == 0
    data = json.loads(r.stdout)
    assert data["decision"] == "block"
    reason = data["reason"].lower()
    assert "handover" in reason and "new session" in reason
    assert reason.index("handover") < reason.index("/compact")
    assert "/compact" in reason and "in the middle of" in reason
    assert "send" in reason and "again" in reason
    r2 = run(call(t), tmp_path)
    assert r2.returncode == 0 and r2.stdout == ""


def test_stage2_skips_stage1_notice(tmp_path):
    set_config(tmp_path, mode="warn")
    t = transcript(tmp_path, 310000)
    run(call(t), tmp_path)
    r = run(call(transcript(tmp_path, 160000, "u.jsonl")), tmp_path)
    assert r.stdout == ""


def test_stage1_in_block_mode_is_notice_only(tmp_path):
    r = run(call(transcript(tmp_path, 160000)), tmp_path)
    data = json.loads(r.stdout)
    assert "decision" not in data and "hookSpecificOutput" in data


def test_missing_or_empty_transcript_silent(tmp_path):
    r = run(call(tmp_path / "nope.jsonl"), tmp_path)
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""
    empty = tmp_path / "e.jsonl"
    empty.write_text("")
    r = run(call(empty), tmp_path)
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""
    r = run({"session_id": "s"}, tmp_path)
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""


def test_transcript_without_usage_silent(tmp_path):
    p = tmp_path / "n.jsonl"
    p.write_text(json.dumps({"type": "user", "message": {"content": "x"}}) + "\nnot json\n")
    r = run(call(p), tmp_path)
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""


def test_session_id_cannot_escape_state_dir(tmp_path):
    t = transcript(tmp_path, 160000)
    before = {p for p in tmp_path.rglob("*")}
    run(call(t, session="../../x"), tmp_path)
    new = [p for p in tmp_path.rglob("*") if p not in before and p.is_file()]
    assert len(new) == 1
    assert new[0].parent == state_dir(tmp_path)


def test_custom_thresholds_from_config(tmp_path):
    set_config(tmp_path, context_thresholds=[1000, 2000])
    r = run(call(transcript(tmp_path, 1500)), tmp_path)
    assert "threshold 1" in json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]


def test_unwritable_marker_never_blocks(tmp_path):
    sd = state_dir(tmp_path)
    sd.parent.mkdir(parents=True)
    sd.write_text("a file, not a directory")
    r = run(call(transcript(tmp_path, 310000)), tmp_path)
    assert r.returncode == 0
    data = json.loads(r.stdout)
    assert "decision" not in data
    assert "threshold 2" in data["hookSpecificOutput"]["additionalContext"]


def test_reports_again_after_compact(tmp_path):
    set_config(tmp_path, mode="warn")
    assert "threshold 2" in run(call(transcript(tmp_path, 310000)), tmp_path).stdout
    # /compact keeps the session id; the load drops below threshold 1
    r = run(call(transcript(tmp_path, 40000, "c.jsonl")), tmp_path)
    assert r.returncode == 0 and r.stdout == ""
    r = run(call(transcript(tmp_path, 160000, "d.jsonl")), tmp_path)
    assert "threshold 1" in json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
    assert run(call(transcript(tmp_path, 170000, "e.jsonl")), tmp_path).stdout == ""


def test_drop_to_stage1_rearms_stage2(tmp_path):
    set_config(tmp_path, mode="warn")
    run(call(transcript(tmp_path, 310000)), tmp_path)
    assert run(call(transcript(tmp_path, 200000, "c.jsonl")), tmp_path).stdout == ""
    r = run(call(transcript(tmp_path, 305000, "d.jsonl")), tmp_path)
    assert "threshold 2" in r.stdout


def stamp(minutes_ago: float) -> str:
    t = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return t.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def started(agent="a1", name="Build the draft", minutes_ago=1.0):
    return {"type": "user", "timestamp": stamp(minutes_ago), "message": {"content": []},
            "toolUseResult": {"isAsync": True, "status": "async_launched",
                              "agentId": agent, "description": name}}


def resumed(agent="a1", minutes_ago=1.0):
    return {"type": "user", "timestamp": stamp(minutes_ago), "message": {"content": []},
            "toolUseResult": {"success": True, "resumedAgentId": agent}}


def note(agent="a1", status="completed"):
    return (f"<task-notification>\n<task-id>{agent}</task-id>\n"
            f"<status>{status}</status>\n</task-notification>")


def ended(agent="a1", status="completed"):
    return {"type": "queue-operation", "operation": "enqueue", "content": note(agent, status)}


def with_lines(tmp_path, load, *lines, name="h.jsonl"):
    p = transcript(tmp_path, load, name)
    with p.open("a") as f:
        f.writelines(json.dumps(x) + "\n" for x in lines)
    return p


def test_stage1_waits_for_running_helper(tmp_path):
    r = run(call(with_lines(tmp_path, 160000, started())), tmp_path)
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""
    # Nothing was reported, so the notice comes as soon as the helper is done.
    r = run(call(with_lines(tmp_path, 160000, started(), ended())), tmp_path)
    assert "threshold 1" in r.stdout
    assert "Build the draft" not in r.stdout


@pytest.mark.parametrize("status", ["completed", "failed", "killed", "stopped"])
def test_every_kind_of_end_counts(tmp_path, status):
    r = run(call(with_lines(tmp_path, 160000, started(), ended(status=status))), tmp_path)
    assert "threshold 1" in r.stdout


def test_end_in_the_prompt_itself_counts(tmp_path):
    t = with_lines(tmp_path, 160000, started())
    r = run({**call(t), "prompt": note()}, tmp_path)
    assert "threshold 1" in r.stdout


def test_end_as_attachment_user_message_or_task_stop(tmp_path):
    ends = [
        {"type": "attachment", "attachment": {"type": "queued_command", "prompt": note()}},
        {"type": "user", "origin": {"kind": "task-notification"}, "message": {"content": note()}},
        {"type": "user", "origin": {"kind": "task-notification"},
         "message": {"content": [{"type": "text", "text": note()}]}},
        {"type": "user", "message": {"content": []},
         "toolUseResult": {"task_id": "a1", "task_type": "local_agent", "message": "stopped"}},
    ]
    for i, end in enumerate(ends):
        t = with_lines(tmp_path, 160000, started(), end, name=f"e{i}.jsonl")
        assert "threshold 1" in run(call(t, session=f"e{i}"), tmp_path).stdout, end


def test_one_of_two_helpers_still_running(tmp_path):
    t = with_lines(tmp_path, 160000, started("a1"), started("a2", "Review"), ended("a1"))
    assert run(call(t), tmp_path).stdout == ""


def test_quoted_notification_is_no_end(tmp_path):
    quote = {"type": "user", "message": {"content": [{"type": "tool_result", "content": note()}]}}
    t = with_lines(tmp_path, 160000, started(), quote)
    assert run(call(t), tmp_path).stdout == ""


def test_resumed_helper_runs_again(tmp_path):
    t = with_lines(tmp_path, 160000, started(), ended(), resumed())
    assert run(call(t), tmp_path).stdout == ""


def test_helper_without_sign_of_life_does_not_hold_back(tmp_path):
    t = with_lines(tmp_path, 160000, started(minutes_ago=45))
    log = t.with_suffix("") / "subagents" / "agent-a1.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text("{}\n")
    assert run(call(t), tmp_path).stdout == ""  # its history was written just now
    old = time.time() - 45 * 60
    os.utime(log, (old, old))
    assert "threshold 1" in run(call(t), tmp_path).stdout


def test_stage2_names_running_helpers_and_does_not_block(tmp_path):
    t = with_lines(tmp_path, 310000, started(), started("a2", "Review"))
    data = json.loads(run(call(t), tmp_path).stdout)
    assert "decision" not in data
    text = data["hookSpecificOutput"]["additionalContext"]
    assert "threshold 2" in text and "2 helper agents" in text
    assert "Build the draft" in text and "Review" in text
    assert "no handover" in text and "start sentence" in text
    assert run(call(t), tmp_path).stdout == ""


def test_damaged_lines_never_break_the_hook(tmp_path):
    t = with_lines(tmp_path, 160000, {"toolUseResult": {"isAsync": True, "agentId": 7}},
                   {"toolUseResult": {"isAsync": True, "agentId": "a1"}, "timestamp": "x"},
                   {"type": "queue-operation", "operation": "enqueue", "content": ["<task-notification>"]})
    with t.open("a") as f:
        f.write('{"isAsync": broken\n[1, "isAsync"]\n')
    r = run(call(t), tmp_path)
    assert r.returncode == 0 and r.stderr == "" and "threshold 1" in r.stdout
