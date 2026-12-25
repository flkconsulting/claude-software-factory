import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
from sf_status import statusline  # noqa: E402

NOW = datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc)
ON = {"strand_view": {"enabled": True}}


def setup(tmp_path, config=ON):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    if config is not None:
        (home / ".claude" / "software-factory.json").write_text(json.dumps(config), encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()
    env = {"SF_PROJECT": "proj-a", "SF_STRAND": "strang-a", "SF_STATE_DIR": str(state)}
    return home, state, env


def status_file(state):
    return state / "strands" / "proj-a" / "strang-a.status.json"


def test_statusline_writes_fields(tmp_path):
    home, state, env = setup(tmp_path)
    stdin = json.dumps({"context_window": {"used_percentage": 58.2}, "cost": {"total_cost_usd": 2.4},
                        "rate_limits": {"five_hour": {"used_percentage": 62, "resets_at": 1765620000},
                                        "seven_day": {"used_percentage": 41, "resets_at": 1766000000}}})
    out = statusline.run(stdin, env, home, NOW)
    data = json.loads(status_file(state).read_text())
    assert data["context_pct"] == 58.2 and data["cost_usd"] == 2.4
    assert data["five_hour_pct"] == 62 and data["seven_day_pct"] == 41
    assert data["five_hour_resets_at"] == 1765620000 and data["seven_day_resets_at"] == 1766000000
    assert data["time"] == NOW.isoformat()
    assert "58%" in out and "2.40 USD" in out


def test_statusline_missing_fields_null(tmp_path):
    home, state, env = setup(tmp_path)
    for stdin in ("{}", json.dumps({"context_window": {"used_percentage": None}}), "not json", "[]"):
        statusline.run(stdin, env, home, NOW)
        data = json.loads(status_file(state).read_text())
        assert data["context_pct"] is None and data["cost_usd"] is None
        assert data["five_hour_pct"] is None and data["seven_day_pct"] is None
        assert data["five_hour_resets_at"] is None and data["seven_day_resets_at"] is None


def test_statusline_without_env_writes_nothing(tmp_path):
    home, state, env = setup(tmp_path)
    assert statusline.run("{}", {}, home, NOW) == ""
    assert statusline.run("{}", {**env, "SF_STRAND": "bad name"}, home, NOW) == ""
    assert statusline.run("{}", {**env, "SF_STATE_DIR": "relative"}, home, NOW) == ""
    assert statusline.run("{}", {**env, "SF_STATE_DIR": str(tmp_path / "missing")}, home, NOW) == ""
    assert not (state / "strands").exists()


def test_statusline_switch_off_writes_nothing(tmp_path):
    home, state, env = setup(tmp_path, None)
    assert statusline.run("{}", env, home, NOW) == ""
    assert not (state / "strands").exists()


def test_main_statusline_does_not_import_cli(tmp_path):
    home, state, env = setup(tmp_path)
    code = ("import sys, runpy; sys.argv = ['sf_status', 'statusline']\n"
            "try:\n    runpy.run_module('sf_status', run_name='__main__')\n"
            "except SystemExit:\n    pass\n"
            "sys.stderr.write('CLI_LOADED' if 'sf_status.cli' in sys.modules else 'CLI_FREE')\n")
    r = subprocess.run([sys.executable, "-c", code], input='{"context_window": {"used_percentage": 10}}',
                       capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT / "scripts"),
                            "HOME": str(home), **env})
    assert "CLI_FREE" in r.stderr, r.stderr
    assert "10%" in r.stdout
    assert status_file(state).is_file()
