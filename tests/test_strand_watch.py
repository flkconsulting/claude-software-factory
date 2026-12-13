import json
import os
import subprocess
import sys
from datetime import datetime, timezone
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
