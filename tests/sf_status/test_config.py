import json
import os
import subprocess
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from sf_status.cli import main
from sf_status.config import ServerConfig, Workbench, find_workbench, host_names, load_server_config

ROOT = Path(__file__).resolve().parent.parent.parent


def write_cfg(home: Path, content) -> None:
    d = home / ".claude"
    d.mkdir(parents=True, exist_ok=True)
    (d / "software-factory.json").write_text(json.dumps(content))


def test_defaults_without_file(tmp_path):
    c = load_server_config(tmp_path)
    assert c.enabled is False
    assert c.supervisor is False
    assert (c.stall_minutes, c.supervisor_busy_minutes, c.supervisor_timeout_minutes) == (45, 75, 30)
    assert c.supervisor_model == "sonnet"
    assert (c.heavy_slots, c.max_strands, c.safety_pass_hours, c.retry_limit) == (2, 4, 3, 3)
    assert c.usage_report is True
    assert c.auto_compact_window == 200000
    assert c.state_dir == tmp_path / ".claude" / "software-factory" / "server"
    assert not (tmp_path / ".claude").exists()


def test_server_section_overrides(tmp_path):
    write_cfg(tmp_path, {"server": {"enabled": True, "heavy_slots": 3, "state_dir": "~/x"}})
    c = load_server_config(tmp_path)
    assert c.enabled is True and c.heavy_slots == 3
    assert c.state_dir == tmp_path / "x"
    with pytest.raises(FrozenInstanceError):
        c.enabled = False


def test_invalid_values_fall_back_per_field(tmp_path):
    write_cfg(tmp_path, {"server": {"heavy_slots": 0, "stall_minutes": "x", "enabled": 1,
                                    "supervisor_model": "gpt", "max_strands": True, "retry_limit": 5}})
    c = load_server_config(tmp_path)
    assert (c.heavy_slots, c.stall_minutes, c.enabled, c.supervisor_model, c.max_strands) == (2, 45, False, "sonnet", 4)
    assert c.retry_limit == 5
    write_cfg(tmp_path, {"server": []})
    assert load_server_config(tmp_path).heavy_slots == 2


def test_unreadable_file_gives_defaults(tmp_path):
    d = tmp_path / ".claude"
    d.mkdir()
    (d / "software-factory.json").write_text("{not json")
    assert load_server_config(tmp_path).heavy_slots == 2


def test_stage1_keys_ignored(tmp_path):
    write_cfg(tmp_path, {"mode": "warn", "context_thresholds": [1, 2], "server": {"max_strands": 6}})
    c = load_server_config(tmp_path)
    assert c.max_strands == 6 and c.enabled is False


def test_cli_config_prints_value(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert main(["config", "heavy_slots"]) == 0
    assert capsys.readouterr().out.strip() == "2"


def test_cli_bad_args_return_code():
    assert main(["config", "nope"]) == 2


def test_fixtures(cfg, state):
    assert isinstance(cfg, ServerConfig) and cfg.enabled and cfg.state_dir == state


def test_wrapper_runs(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path)}
    r = subprocess.run([str(ROOT / "scripts" / "bin" / "sf-status"), "config", "stall_minutes"],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0 and r.stdout.strip() == "45"


def test_config_without_home_raises_value_error(monkeypatch):
    def boom():
        raise RuntimeError("no home")
    monkeypatch.setattr(Path, "home", staticmethod(boom))
    with pytest.raises(ValueError):
        load_server_config()


def test_local_notice_hours_default_and_validation(monkeypatch, tmp_path, capsys):
    assert load_server_config(tmp_path).local_notice_hours == 8
    write_cfg(tmp_path, {"server": {"local_notice_hours": 2}})
    assert load_server_config(tmp_path).local_notice_hours == 2
    for bad in (0, "x", True):
        write_cfg(tmp_path, {"server": {"local_notice_hours": bad}})
        assert load_server_config(tmp_path).local_notice_hours == 8
    (tmp_path / ".claude" / "software-factory.json").unlink()
    monkeypatch.setenv("HOME", str(tmp_path))
    assert main(["config", "local_notice_hours"]) == 0
    assert capsys.readouterr().out.strip() == "8"


def test_ticket_critical_hours_default_and_validation(monkeypatch, tmp_path, capsys):
    assert load_server_config(tmp_path).ticket_critical_hours == 24
    write_cfg(tmp_path, {"server": {"ticket_critical_hours": 2}})
    assert load_server_config(tmp_path).ticket_critical_hours == 2
    for bad in (0, "x", True):
        write_cfg(tmp_path, {"server": {"ticket_critical_hours": bad}})
        assert load_server_config(tmp_path).ticket_critical_hours == 24
    (tmp_path / ".claude" / "software-factory.json").unlink()
    monkeypatch.setenv("HOME", str(tmp_path))
    assert main(["config", "ticket_critical_hours"]) == 0
    assert capsys.readouterr().out.strip() == "24"


def test_nudge_default_false(tmp_path):
    assert load_server_config(tmp_path).nudge is False


def test_nudge_can_be_enabled_and_bad_value_ignored(tmp_path):
    write_cfg(tmp_path, {"server": {"nudge": True}})
    assert load_server_config(tmp_path).nudge is True
    write_cfg(tmp_path, {"server": {"nudge": "yes"}})
    assert load_server_config(tmp_path).nudge is False


WB = {"name": "server-b", "ssh": "user@server-b", "project": "proj-a", "clone": "/home/user/proj-a"}


def test_workbench_defaults(tmp_path):
    c = load_server_config(tmp_path)
    assert c.name == "local" and c.min_free_gb == 8 and c.workbenches == ()


def test_workbenches_parsed(tmp_path):
    write_cfg(tmp_path, {"server": {"workbenches": [WB]}})
    c = load_server_config(tmp_path)
    assert c.workbenches == (Workbench("server-b", "user@server-b", "proj-a", Path("/home/user/proj-a"), "sf-status"),)
    assert find_workbench(c, "server-b") is c.workbenches[0]
    assert find_workbench(c, "server-x") is None


def test_invalid_workbench_entries_dropped(tmp_path):
    good = dict(WB, name="server-c")
    bad = [
        dict(WB, name="server-a"),  # equals cfg.name
        dict(WB, ssh="user@server b"),
        dict(WB, ssh="-oProxyCommand=x"),
        dict(WB, clone="proj-a"),
        dict(WB, clone="~/proj-a"),
        dict(WB, remote="bad remote"),
        dict(WB, remote="-oProxyCommand=x"),  # a remote never starts with "-"
        dict(WB, project="Proj_A"),
        "x",
    ]
    write_cfg(tmp_path, {"server": {"name": "server-a", "workbenches": [WB, WB, *bad, good]}})
    c = load_server_config(tmp_path)
    assert [w.name for w in c.workbenches] == ["server-b", "server-c"]
    write_cfg(tmp_path, {"server": {"workbenches": "x"}})
    assert load_server_config(tmp_path).workbenches == ()


@pytest.mark.parametrize("bad", [0, "x", True])
def test_min_free_gb_invalid_falls_back(tmp_path, bad):
    write_cfg(tmp_path, {"server": {"min_free_gb": bad}})
    assert load_server_config(tmp_path).min_free_gb == 8


def test_host_names_order(tmp_path):
    write_cfg(tmp_path, {"server": {"name": "server-a", "workbenches": [WB]}})
    assert host_names(load_server_config(tmp_path)) == ("server-a", "server-b")


def test_invalid_name_falls_back(tmp_path):
    write_cfg(tmp_path, {"server": {"name": "Bad Name"}})
    assert load_server_config(tmp_path).name == "local"


def test_role_defaults_to_local(tmp_path):
    assert load_server_config(tmp_path).role == "local"


def test_role_main_accepted_invalid_falls_back(tmp_path):
    write_cfg(tmp_path, {"server": {"role": "main"}})
    assert load_server_config(tmp_path).role == "main"
    write_cfg(tmp_path, {"server": {"role": "workbench"}})
    assert load_server_config(tmp_path).role == "workbench"
    write_cfg(tmp_path, {"server": {"role": "Main"}})
    assert load_server_config(tmp_path).role == "local"
    write_cfg(tmp_path, {"server": {"role": 1}})
    assert load_server_config(tmp_path).role == "local"


def test_workbench_max_strands_default_and_invalid(tmp_path):
    values = [None, 2, 0, -1, "3", True]
    entries = []
    for i, v in enumerate(values):
        e = {**WB, "name": f"server-{i}"}
        if v is not None:
            e["max_strands"] = v
        entries.append(e)
    write_cfg(tmp_path, {"server": {"workbenches": entries}})
    c = load_server_config(tmp_path)
    assert [w.name for w in c.workbenches] == [f"server-{i}" for i in range(len(values))]
    assert [w.max_strands for w in c.workbenches] == [4, 2, 4, 4, 4, 4]
