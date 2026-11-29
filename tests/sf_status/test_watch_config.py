import json
from pathlib import Path

from sf_status.watch.config import load_watch_config


def _write(home: Path, data) -> None:
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".claude" / "software-factory.json").write_text(json.dumps(data), encoding="utf-8")


def test_defaults_without_file(tmp_path):
    c = load_watch_config(tmp_path)
    assert c.interval_seconds == 120 and c.ssh == "ssh" and c.ssh_timeout_seconds == 90
    assert c.servers == () and c.projects == () and c.problems == ()
    assert c.state_dir == tmp_path / ".claude" / "software-factory" / "watcher"


def test_full_section(tmp_path):
    clone = tmp_path / "clone"
    _write(tmp_path, {"watcher": {
        "interval_seconds": 60, "ssh": "/usr/bin/ssh", "ssh_timeout_seconds": 30,
        "servers": [{"name": "server-a", "target": "user@server-a", "remote": "~/bin/sf-status"}],
        "projects": [{"name": "proj-a", "server": "server-a", "clone": str(clone)}]}})
    c = load_watch_config(tmp_path)
    assert (c.interval_seconds, c.ssh, c.ssh_timeout_seconds) == (60, "/usr/bin/ssh", 30)
    assert c.servers[0].name == "server-a" and c.servers[0].remote == "~/bin/sf-status"
    assert c.projects[0].clone == clone and c.projects[0].server == "server-a"
    assert c.problems == ()


def test_bad_values_fall_back_with_problems(tmp_path):
    _write(tmp_path, {"watcher": {
        "interval_seconds": "120", "ssh_timeout_seconds": True,
        "servers": [
            {"name": "a", "target": "-oProxyCommand=x"},
            {"name": "b", "target": "host-b", "remote": "sf-status; rm"},
            {"name": "c", "target": "host-c"},
            {"name": "c", "target": "other"},
        ],
        "projects": [
            {"name": "p1", "server": "x", "clone": "/tmp/x"},
            {"name": "p2", "server": "c", "clone": "rel/path"},
        ]}})
    c = load_watch_config(tmp_path)
    assert c.interval_seconds == 120 and c.ssh_timeout_seconds == 90
    assert [s.name for s in c.servers] == ["c"] and c.servers[0].target == "host-c"
    assert [p.name for p in c.projects] == ["p2"] and c.projects[0].clone is None
    text = "\n".join(c.problems)
    assert "watcher.interval_seconds" in text and "watcher.ssh_timeout_seconds" in text
    assert "watcher.servers[0]" in text and "watcher.servers[1]" in text
    assert "watcher.servers[3]" in text
    assert "\u00fc" in text
    assert "watcher.projects[0]: unbekannter Server 'x'" in c.problems
    assert "watcher.projects[1].clone" in text


def test_tilde_clone_expands_against_home(tmp_path):
    _write(tmp_path, {"watcher": {
        "servers": [{"name": "s", "target": "s"}],
        "projects": [{"name": "p", "server": "s", "clone": "~/code/p"}]}})
    assert load_watch_config(tmp_path).projects[0].clone == tmp_path / "code" / "p"


def test_section_not_an_object_and_garbage_file(tmp_path):
    _write(tmp_path, {"watcher": 5})
    c = load_watch_config(tmp_path)
    assert c.interval_seconds == 120 and len(c.problems) == 1
    (tmp_path / ".claude" / "software-factory.json").write_text("{nope", encoding="utf-8")
    assert load_watch_config(tmp_path).problems == ()


def test_person_default_valid_and_invalid(tmp_path):
    assert load_watch_config(tmp_path).person == "human"
    _write(tmp_path, {"watcher": {"person": "Person A."}})
    assert load_watch_config(tmp_path).person == "Person A."
    for bad in ("-x", "a\nb", 5, "x" * 41, ""):
        _write(tmp_path, {"watcher": {"person": bad}})
        c = load_watch_config(tmp_path)
        assert c.person == "human" and any("watcher.person" in p for p in c.problems)
