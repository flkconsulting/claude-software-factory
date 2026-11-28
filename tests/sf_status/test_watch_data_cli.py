import json

import pytest

from sf_status import cli


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SF_SOURCE", raising=False)
    sdir = tmp_path / ".claude" / "software-factory" / "server"
    sdir.mkdir(parents=True)
    return sdir


DATA = {"format": 1, "generated": "2026-11-22T12:00:00Z",
        "strands": [{"project": "p", "strand": "a"}, {"project": "q", "strand": "b"}],
        "local": [{"project": "p", "id": "l"}, {"project": "q", "id": "m"}],
        "attention": {"questions": [{"project": "p", "id": "x"}, {"project": "q", "id": "y"}],
                      "notices": [], "strands": [{"project": "q", "strand": "b", "state": "waiting"}]}}


def test_watch_data_prints_file(env, capsys):
    (env / "watch.json").write_text(json.dumps(DATA))
    assert cli.main(["watch", "data"]) == 0
    assert json.loads(capsys.readouterr().out) == DATA


def test_watch_data_project_filter(env, capsys):
    (env / "watch.json").write_text(json.dumps(DATA))
    assert cli.main(["watch", "data", "--project", "p"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["format"] == 1
    assert got["strands"] == [{"project": "p", "strand": "a"}]
    assert got["local"] == [{"project": "p", "id": "l"}]
    assert got["attention"] == {"questions": [{"project": "p", "id": "x"}], "notices": [], "strands": []}


def test_watch_data_missing_file_exit_1(env, capsys):
    assert cli.main(["watch", "data"]) == 1
    assert "watch.json" in capsys.readouterr().err
