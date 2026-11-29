import json
import sys

import pytest

from sf_status import cli
from sf_status.watch import text

WATCH = {"format": 1, "generated": "2026-11-28T11:59:00Z", "strands": [], "local": [],
         "attention": {"questions": [{"project": "p", "id": "q1", "question": "Welcher Weg?"}],
                       "tasks": [], "notices": [], "strands": []}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SF_WATCH_NOW", "2026-11-28T12:00:00+00:00")
    return tmp_path


def _settings(home, ssh="ssh"):
    d = home / ".claude"
    d.mkdir(parents=True, exist_ok=True)
    (d / "software-factory.json").write_text(json.dumps({"watcher": {
        "ssh": str(ssh), "servers": [{"name": "vm", "target": "u@vm"}],
        "projects": [{"name": "p", "server": "vm"}]}}), encoding="utf-8")


def _fake_ssh(home):
    ssh = home / "fakessh"
    ssh.write_text("#!/usr/bin/env bash\ncat <<'EOF2'\n" + json.dumps(WATCH) + "\nEOF2\n", encoding="utf-8")
    ssh.chmod(0o755)
    return ssh


def _snap(capsys, *extra):
    assert cli.main(["watch", "snapshot", *extra]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.skipif(sys.platform == "win32", reason="needs a shell script as fake ssh")
def test_snapshot_end_to_end_with_fake_ssh(env, capsys):
    _settings(env, _fake_ssh(env))
    first = _snap(capsys)
    assert first["projects"][0]["name"] == "p"
    assert first["projects"][0]["yours"]
    assert first["new"]
    assert _snap(capsys)["new"] == []


@pytest.mark.skipif(sys.platform == "win32", reason="needs a shell script as fake ssh")
def test_snapshot_no_mark(env, capsys):
    _settings(env, _fake_ssh(env))
    assert _snap(capsys, "--no-mark")["new"]
    assert _snap(capsys, "--no-mark")["new"]
    assert not (env / ".claude" / "software-factory" / "watcher" / "seen.json").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="needs a shell script as fake ssh")
def test_show_renders_and_never_writes_seen(env, capsys):
    _settings(env, _fake_ssh(env))
    assert cli.main(["watch", "show"]) == 0
    out = capsys.readouterr().out
    assert "p" in out and "bei dir" in out and "Welcher Weg?" in out
    assert "vm: Stand vor 0 min" in out
    assert not (env / ".claude" / "software-factory" / "watcher" / "seen.json").exists()


def test_snapshot_without_watcher_section(env, capsys):
    snap = _snap(capsys)
    assert snap["servers"] == [] and snap["projects"] == []


def test_snapshot_home_unknown(monkeypatch, capsys):
    def boom():
        raise RuntimeError("no home")
    monkeypatch.setattr(cli.Path, "home", staticmethod(boom))
    assert cli.main(["watch", "snapshot"]) == 1
    assert capsys.readouterr().err.strip()


def _item(title, detail=""):
    return {"key": "k", "title": title, "detail": detail}


def test_render_groups_servers_and_notes():
    snap = {"projects": [{"name": "p", "running": [_item("Strang a")], "yours": [_item("Frage", "d")],
                          "done": [_item("Strang b fertig")]}],
            "reminders": [_item("Anruf", "heute 10:00 \u00b7 p")],
            "servers": [
                {"name": "a", "ok": True, "format": "watch", "age_seconds": 180, "stale": False, "error": None},
                {"name": "b", "ok": True, "format": "attention", "age_seconds": 600, "stale": True, "error": None},
                {"name": "c", "ok": False, "format": "watch", "age_seconds": None, "stale": True, "error": "Timeout"},
                {"name": "d", "ok": False, "format": None, "age_seconds": None, "stale": True, "error": None}],
            "problems": ["Problem eins"], "notes": ["Hinweis eins"]}
    out = text.render(snap).splitlines()
    joined = "\n".join(out)
    for part in ("p", "l\u00e4uft", "bei dir", "fertig", "- Strang a", "- Frage (d)", "Termine",
                 "- Anruf (heute 10:00 \u00b7 p)", "a: Stand vor 3 min", "Problem eins", "Hinweis eins"):
        assert part in joined
    assert "b: Stand vor 10 min veraltet \u2013 ohne laufende Str\u00e4nge (sf-status zu alt)" in joined
    assert "c: nicht erreichbar: Timeout" in out
    assert "d: nicht erreichbar" in out


def test_render_failed_server_with_cached_state_shows_age():
    base = {"projects": [], "reminders": [], "problems": [], "notes": []}
    snap = dict(base, servers=[
        {"name": "c", "ok": False, "format": "watch", "age_seconds": 420, "stale": True, "error": "Timeout"},
        {"name": "d", "ok": False, "format": "watch", "age_seconds": 420, "stale": True, "error": None}])
    out = text.render(snap).splitlines()
    assert "c: nicht erreichbar: Timeout – Stand vor 7 min veraltet" in out
    assert "d: nicht erreichbar – Stand vor 7 min veraltet" in out


@pytest.mark.skipif(sys.platform == "win32", reason="needs a shell script as fake ssh")
def test_show_after_ssh_failure_keeps_cached_age(env, capsys, monkeypatch):
    ssh = _fake_ssh(env)
    _settings(env, ssh)
    assert cli.main(["watch", "snapshot", "--no-mark"]) == 0
    capsys.readouterr()
    ssh.write_text("#!/usr/bin/env bash\necho 'Verbindung weg' >&2\nexit 255\n", encoding="utf-8")
    monkeypatch.setenv("SF_WATCH_NOW", "2026-11-28T12:07:00+00:00")
    assert cli.main(["watch", "show"]) == 0
    out = capsys.readouterr().out
    assert "vm: nicht erreichbar: Verbindung weg – Stand vor 7 min veraltet" in out


@pytest.mark.skipif(sys.platform == "win32", reason="needs a shell script as fake ssh")
def test_act_cli_value_stdin(env, capsys, monkeypatch):
    import io

    _settings(env, _fake_ssh(env))
    first = _snap(capsys)
    key = first["projects"][0]["yours"][0]["key"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("ja, Gr\u00fc\u00dfe"))
    assert cli.main(["watch", "act", "--key", key, "--action", "answer", "--value-stdin"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["ok"] is True
    item = _snap(capsys)["projects"][0]["yours"][0]
    assert item["pending"] is True


def test_act_cli_unknown_key_exits_zero(env, capsys):
    assert cli.main(["watch", "act", "--key", "x", "--action", "done"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_watch_image_unknown_key(env, capsys):
    _settings(env)
    assert cli.main(["watch", "image", "--key", "vm/p/review/s1/1", "--name", "01.png"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and out["message"]


def test_cli_imports_without_fcntl():
    # Windows has no fcntl; the Watcher runs sf_status there, the supervisor (which locks) only on the server.
    import os
    import subprocess
    from pathlib import Path
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    code = "import sys; sys.modules['fcntl'] = None; import sf_status.cli; import sf_status.supervisor as s; print(s.fcntl)"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(scripts)})
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "None"
