import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "hooks" / "strand_watch.py"
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT / "scripts"))
import strand_watch  # noqa: E402
from sf_status import strand_files  # noqa: E402

NOW = datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc)
EVENT = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Edit",
                    "tool_input": {"file_path": "/home/user/a.py"}})


def setup(tmp_path, config=None):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    if config is not None:
        (home / ".claude" / "software-factory.json").write_text(json.dumps(config), encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()
    env = {"SF_PROJECT": "proj-a", "SF_STRAND": "strang-a", "SF_STATE_DIR": str(state)}
    return home, state, env


ON = {"strand_view": {"enabled": True}}


def test_writes_file_when_enabled(tmp_path):
    home, state, env = setup(tmp_path, ON)
    assert strand_watch.main(EVENT, env, home, NOW) == (0, "")
    assert (state / "strands" / "proj-a" / "strang-a.json").is_file()


@pytest.mark.parametrize("change", [
    {"SF_PROJECT": None}, {"SF_STRAND": None}, {"SF_STATE_DIR": None},
    {"SF_STRAND": "../x"}, {"SF_PROJECT": "Proj_A"}, {"SF_STATE_DIR": "rel/pfad"},
    {"SF_STATE_DIR": "MISSING"},
])
def test_no_env_writes_nothing(tmp_path, change):
    home, state, env = setup(tmp_path, ON)
    for k, v in change.items():
        if v is None:
            env.pop(k)
        elif v == "MISSING":
            env[k] = str(tmp_path / "nope")
        else:
            env[k] = v
    assert strand_watch.main(EVENT, env, home, NOW) == (0, "")
    assert not (state / "strands").exists()
    assert not (tmp_path / "nope").exists()
    assert not (tmp_path / "rel").exists()


@pytest.mark.parametrize("config", [None, {}, {"strand_view": {"enabled": False}}])
def test_switch_off_writes_nothing(tmp_path, config):
    home, state, env = setup(tmp_path, config)
    assert strand_watch.main(EVENT, env, home, NOW) == (0, "")
    assert not (state / "strands").exists()


def test_broken_input_exit_0(tmp_path, monkeypatch):
    home, state, env = setup(tmp_path, ON)
    assert strand_watch.main("{kaputt", env, home, NOW) == (0, "")

    def boom(*a, **k):
        raise RuntimeError("secret prompt text")

    monkeypatch.setattr(strand_files, "update", boom)
    assert strand_watch.main(EVENT, env, home, NOW) == (0, "")
    lines = (state / "strands" / "errors.log").read_text(encoding="utf-8").splitlines()
    assert any("PreToolUse" in line and "RuntimeError" in line for line in lines)
    assert "secret" not in "\n".join(lines)


def test_script_subprocess_exit_0(tmp_path):
    home, state, env = setup(tmp_path, ON)
    full = dict(os.environ, HOME=str(home), **env)
    r = subprocess.run([sys.executable, str(HOOK)], input="{kaputt", env=full,
                       capture_output=True, text=True)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")


from datetime import timedelta  # noqa: E402


def _fail(error):
    return json.dumps({"hook_event_name": "StopFailure", "error": error})


def _notices(state):
    path = state / "events" / "proj-a.jsonl"
    if not path.is_file():
        return []
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    return [e for e in lines if e["kind"] == "notice"]


def test_stop_failure_writes_one_notice(tmp_path):
    home, state, env = setup(tmp_path, ON)
    assert strand_watch.main(_fail("rate_limit"), env, home, NOW) == (0, "")
    notices = _notices(state)
    assert len(notices) == 1
    assert notices[0]["strand"] == "strang-a"
    assert notices[0]["level"] == "warning"
    assert notices[0]["title"] == "strang-a: stopped (rate_limit)"
    strand_watch.main(_fail("rate_limit"), env, home, NOW + timedelta(minutes=10))
    assert len(_notices(state)) == 1
    strand_watch.main(_fail("rate_limit"), env, home, NOW + timedelta(minutes=31))
    assert len(_notices(state)) == 2
    strand_watch.main(_fail("billing_error"), env, home, NOW + timedelta(minutes=31))
    assert len(_notices(state)) == 3


def test_stop_failure_other_error_no_notice(tmp_path):
    home, state, env = setup(tmp_path, ON)
    strand_watch.main(_fail("max_output_tokens"), env, home, NOW)
    assert _notices(state) == []
    rec = json.loads((state / "strands" / "proj-a" / "strang-a.json").read_text(encoding="utf-8"))
    assert rec["state"] == "failed"


def test_stop_failure_notice_error_exit_0(tmp_path, monkeypatch):
    from sf_status import events
    home, state, env = setup(tmp_path, ON)

    def boom(*a, **k):
        raise OSError("disk")
    monkeypatch.setattr(events, "append", boom)
    assert strand_watch.main(_fail("rate_limit"), env, home, NOW) == (0, "")
    assert "OSError" in (state / "strands" / "errors.log").read_text(encoding="utf-8")
    monkeypatch.undo()
    strand_watch.main(_fail("rate_limit"), env, home, NOW + timedelta(minutes=1))
    assert len(_notices(state)) == 1  # failed attempt was not recorded as notified


# --- Stop gate (done without report or push) ---------------------------------

def _stop(cwd, active=False):
    return json.dumps({"hook_event_name": "Stop", "cwd": str(cwd), "stop_hook_active": active})


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
                        "PATH": os.environ["PATH"], "HOME": str(cwd)})


def _repo(tmp_path):
    bare, work = tmp_path / "remote.git", tmp_path / "work"
    bare.mkdir()
    work.mkdir()
    _git(bare, "init", "--bare", "-b", "main")
    _git(work, "init", "-b", "main")
    _git(work, "commit", "--allow-empty", "-m", "one")
    _git(work, "remote", "add", "origin", str(bare))
    _git(work, "push", "-u", "origin", "main")
    return work


def _report(state, st="done"):
    from sf_status import events
    events.append(state, "proj-a", {"kind": "report", "strand": "strang-a", "state": st, "text": "x"},
                  NOW - timedelta(minutes=1))


def test_stop_blocks_once_then_notice(tmp_path):
    home, state, env = setup(tmp_path, ON)
    repo = _repo(tmp_path)
    _report(state)  # no report file yet
    code, out = strand_watch.main(_stop(repo), env, home, NOW)
    assert code == 0
    block = json.loads(out)
    assert block["decision"] == "block"
    assert block["reason"].startswith("Done is reported, but: report file missing")
    assert block["reason"].endswith("Write the report / push the branch if your rules allow it, "
                                    "otherwise say why in the report, then stop again.")
    assert _notices(state) == []
    assert strand_watch.main(_stop(repo, True), env, home, NOW) == (0, "")
    notices = _notices(state)
    assert len(notices) == 1
    assert notices[0]["level"] == "warning"
    assert notices[0]["title"] == "strang-a: done without report or push"
    assert "report file missing" in notices[0]["text"]
    # same report again: neither block nor second notice
    assert strand_watch.main(_stop(repo), env, home, NOW) == (0, "")
    assert len(_notices(state)) == 1


def test_stop_complete_work_passes(tmp_path):
    home, state, env = setup(tmp_path, ON)
    repo = _repo(tmp_path)
    _report(state)
    (state / "reports" / "proj-a").mkdir(parents=True)
    (state / "reports" / "proj-a" / "strang-a.md").write_text("T DONE\n", encoding="utf-8")
    assert strand_watch.main(_stop(repo), env, home, NOW) == (0, "")
    assert _notices(state) == []


def test_stop_not_done_no_check(tmp_path, monkeypatch):
    from sf_status import done_gate
    home, state, env = setup(tmp_path, ON)
    _report(state, "running")

    def boom(*a, **k):
        raise AssertionError("git called")
    monkeypatch.setattr(done_gate.subprocess, "run", boom)
    assert strand_watch.main(_stop(tmp_path), env, home, NOW) == (0, "")
    assert _notices(state) == []


def test_stop_gate_error_fails_open(tmp_path, monkeypatch):
    from sf_status import done_gate
    home, state, env = setup(tmp_path, ON)
    _report(state)

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("git", 3)
    monkeypatch.setattr(done_gate.subprocess, "run", boom)
    assert strand_watch.main(_stop(tmp_path), env, home, NOW) == (0, "")
    notices = _notices(state)
    assert [n["title"] for n in notices] == ["strang-a: done check failed"]


def _stop_s(cwd, sid):
    return json.dumps({"hook_event_name": "Stop", "cwd": str(cwd), "session_id": sid})


def _pre_s(sid):
    return json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Edit", "session_id": sid,
                       "tool_input": {"file_path": "/home/user/a.py"}})


def test_follow_up_after_done_is_not_gated_again(tmp_path):
    home, state, env = setup(tmp_path, ON)
    repo = _repo(tmp_path)
    strand_watch.main(_pre_s("s1"), env, home, NOW - timedelta(minutes=5))
    _report(state)  # done, report file missing: first Stop blocks
    code, out = strand_watch.main(_stop_s(repo, "s1"), env, home, NOW)
    assert json.loads(out)["decision"] == "block"
    # the strand fixes the report, then does follow-up work with "IN PROGRESS" and no new report event
    (state / "reports" / "proj-a").mkdir(parents=True)
    (state / "reports" / "proj-a" / "strang-a.md").write_text("T IN PROGRESS\n", encoding="utf-8")
    for i in range(3):
        assert strand_watch.main(_stop_s(repo, "s1"), env, home, NOW + timedelta(minutes=i + 1)) == (0, "")
    assert [n["title"] for n in _notices(state)] == []


def test_done_report_in_session_first_second_is_checked(tmp_path):
    # report times have whole seconds, the session start keeps microseconds: same second must still be gated
    home, state, env = setup(tmp_path, ON)
    repo = _repo(tmp_path)
    start = datetime(2026, 12, 13, 12, 0, 0, 500000, tzinfo=timezone.utc)
    strand_watch.main(_pre_s("s1"), env, home, start)
    from sf_status import events
    events.append(state, "proj-a", {"kind": "report", "strand": "strang-a", "state": "done", "text": "x"},
                  datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc))
    code, out = strand_watch.main(_stop_s(repo, "s1"), env, home, start + timedelta(minutes=1))
    assert json.loads(out)["decision"] == "block"


def test_passed_done_report_is_checked_once(tmp_path):
    home, state, env = setup(tmp_path, ON)
    repo = _repo(tmp_path)
    strand_watch.main(_pre_s("s1"), env, home, NOW - timedelta(minutes=5))
    _report(state)
    (state / "reports" / "proj-a").mkdir(parents=True)
    report = state / "reports" / "proj-a" / "strang-a.md"
    report.write_text("T DONE\n", encoding="utf-8")
    assert strand_watch.main(_stop_s(repo, "s1"), env, home, NOW) == (0, "")
    report.write_text("T IN PROGRESS\n", encoding="utf-8")  # follow-up work
    assert strand_watch.main(_stop_s(repo, "s1"), env, home, NOW + timedelta(minutes=1)) == (0, "")
    assert _notices(state) == []


def test_done_check_failed_notice_only_once(tmp_path, monkeypatch):
    from sf_status import done_gate
    home, state, env = setup(tmp_path, ON)
    _report(state)

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("git", 3)
    monkeypatch.setattr(done_gate.subprocess, "run", boom)
    for i in range(3):
        assert strand_watch.main(_stop(tmp_path), env, home, NOW + timedelta(minutes=i)) == (0, "")
    assert [n["title"] for n in _notices(state)] == ["strang-a: done check failed"]


def test_new_session_ignores_old_done_report(tmp_path):
    home, state, env = setup(tmp_path, ON)
    repo = _repo(tmp_path)
    _report(state)  # done, from an earlier launch of the same strand name
    strand_watch.main(_pre_s("s2"), env, home, NOW)  # relaunch: new session, starts after the report
    assert strand_watch.main(_stop_s(repo, "s2"), env, home, NOW + timedelta(minutes=1)) == (0, "")
    assert _notices(state) == []


def test_chat_state_never_blocks(tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    done = subprocess.run(
        [sys.executable, str(ROOT / "hooks" / "chat_state.py")],
        input=json.dumps({"hook_event_name": "Stop", "session_id": "s1", "cwd": str(tmp_path)}),
        capture_output=True, text=True, env={**os.environ, "HOME": str(home)}, timeout=30)
    assert done.stdout == ""
