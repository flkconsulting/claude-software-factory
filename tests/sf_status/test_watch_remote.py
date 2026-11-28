import json
import subprocess
from datetime import datetime, timezone
from types import SimpleNamespace

from sf_status.watch.config import Server, WatchConfig
from sf_status.watch.remote import fetch, fetch_all

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
ATT = {"questions": [{"project": "p", "id": "q1", "question": "?"}], "tasks": [],
       "notices": [], "strands": []}
WATCH = {"format": 1, "generated": "x", "strands": [], "local": [], "attention": ATT}


def _cfg(tmp_path, *names):
    servers = tuple(Server(n, f"user@{n}") for n in (names or ("a",)))
    return WatchConfig(servers=servers, state_dir=tmp_path / "state")


def _res(rc=0, out="", err=""):
    return SimpleNamespace(returncode=rc, stdout=out, stderr=err)


def test_fetch_ok_writes_cache(tmp_path):
    cfg = _cfg(tmp_path)
    s = fetch(cfg.servers[0], cfg, NOW, run=lambda *a, **k: _res(0, json.dumps(WATCH)))
    assert s.ok and s.format == "watch" and s.data == WATCH and s.error is None
    assert s.fetched == "2026-11-28T12:00:00Z"
    cached = json.loads((cfg.state_dir / "servers" / "a.json").read_text(encoding="utf-8"))
    assert cached == {"format": "watch", "data": WATCH, "fetched": s.fetched}


def test_fallback_to_attention_on_old_server(tmp_path):
    cfg = _cfg(tmp_path)
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if len(calls) == 1:
            return _res(2, "", "sf-status: error: argument command: invalid choice: 'watch'")
        return _res(0, json.dumps(ATT))

    s = fetch(cfg.servers[0], cfg, NOW, run=run)
    assert calls[1][-1].endswith("sf-status attention")
    assert s.ok and s.format == "attention"
    assert s.data == {"format": 1, "generated": None, "strands": [], "local": [],
                      "attention": ATT}


def test_failure_keeps_cache_and_age(tmp_path):
    cfg = _cfg(tmp_path)
    fetch(cfg.servers[0], cfg, NOW, run=lambda *a, **k: _res(0, json.dumps(WATCH)))
    s = fetch(cfg.servers[0], cfg, NOW, run=lambda *a, **k: _res(255, "", "boom\nConnection refused\n"))
    assert not s.ok and s.data == WATCH and s.fetched == "2026-11-28T12:00:00Z"
    assert s.format == "watch" and s.error == "Connection refused"


def test_failure_without_cache(tmp_path):
    cfg = _cfg(tmp_path)
    s = fetch(cfg.servers[0], cfg, NOW, run=lambda *a, **k: _res(1, "", "nope"))
    assert not s.ok and s.data is None and s.fetched is None and s.format is None
    assert s.error == "nope"


def test_timeout_message(tmp_path):
    cfg = _cfg(tmp_path)

    def run(*a, **k):
        raise subprocess.TimeoutExpired("ssh", 90)

    s = fetch(cfg.servers[0], cfg, NOW, run=run)
    assert not s.ok and s.error == "Zeit\u00fcberschreitung nach 90 s"


def test_bad_json_is_failure(tmp_path):
    cfg = _cfg(tmp_path)
    s = fetch(cfg.servers[0], cfg, NOW, run=lambda *a, **k: _res(0, "not json"))
    assert not s.ok and s.error


def test_attention_list_payload_is_failure(tmp_path):
    cfg = _cfg(tmp_path)
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if len(calls) == 1:
            return _res(2, "", "invalid choice: 'watch'")
        return _res(0, json.dumps([{"id": "x"}]))

    s = fetch(cfg.servers[0], cfg, NOW, run=run)
    assert not s.ok and s.data is None and s.error


def test_oserror_is_failure(tmp_path):
    cfg = _cfg(tmp_path)

    def run(*a, **k):
        raise OSError("no ssh")

    s = fetch(cfg.servers[0], cfg, NOW, run=run)
    assert not s.ok and "no ssh" in s.error


def test_argv_uses_double_dash_and_batch_mode(tmp_path):
    cfg = _cfg(tmp_path)
    seen = {}

    def run(argv, **kw):
        seen["argv"], seen["kw"] = argv, kw
        return _res(0, json.dumps(WATCH))

    fetch(cfg.servers[0], cfg, NOW, run=run)
    assert seen["argv"] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                            "-o", "ServerAliveInterval=15", "--", "user@a",
                            "sf-status watch data"]
    assert seen["kw"]["timeout"] == 90 and seen["kw"]["stdin"] == subprocess.DEVNULL
    assert seen["kw"]["capture_output"] is True and seen["kw"]["encoding"] == "utf-8"
    assert seen["kw"]["errors"] == "replace"


def test_fetch_all_keeps_order(tmp_path):
    cfg = _cfg(tmp_path, "a", "b", "c")

    def run(argv, **kw):
        return _res(0, json.dumps({**WATCH, "generated": argv[-2]}))

    states = fetch_all(cfg, NOW, run=run)
    assert [s.name for s in states] == ["a", "b", "c"]
    assert [s.data["generated"] for s in states] == ["user@a", "user@b", "user@c"]


def test_fetch_all_isolates_unexpected_exception(tmp_path):
    cfg = _cfg(tmp_path, "a", "b")

    def run(argv, **kw):
        if argv[-2] == "user@a":
            raise RuntimeError("boom")
        return _res(0, json.dumps(WATCH))

    states = fetch_all(cfg, NOW, run=run)
    assert [s.name for s in states] == ["a", "b"]
    assert not states[0].ok and states[0].error == "boom" and states[0].data is None
    assert states[1].ok


def test_version_guard_text_is_german_and_exits():
    import pathlib
    src = (pathlib.Path(__file__).parents[2] / "scripts/sf_status/__main__.py").read_text()
    assert src.index("sys.version_info < (3, 10)") < src.index("from .cli import main")
    assert "oder neuer" in src
