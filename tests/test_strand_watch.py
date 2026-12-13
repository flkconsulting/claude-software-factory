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
