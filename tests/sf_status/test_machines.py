import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sf_status import collect, effects, machines, pickup, strand_files as sfl
from sf_status.collect import StrandView
from sf_status.config import ServerConfig, Workbench
from sf_status.projects import Project

NOW = datetime(2030, 1, 1, 12, 0, 30, tzinfo=timezone.utc)


class R:
    def __init__(self, out, rc=0):
        self.stdout, self.returncode = out, rc


def test_session_usage_sums_tree(monkeypatch):
    def run(args, **kw):
        if args[0] == "tmux":
            return R("100\n")
        return R("100 1 10240 0.5 bash\n101 100 524288 20.0 claude\n102 101 1048576 30.0 node\n"
                 "200 1 999999 90 dockerd\n")
    monkeypatch.setattr(effects, "_run", run)
    rss, cpu = effects.session_usage("s")
    assert rss == pytest.approx(1.51, abs=0.01) and cpu == pytest.approx(50.5, abs=0.01)
    monkeypatch.setattr(effects, "_run", lambda *a, **k: None)
    assert effects.session_usage("s") is None


def test_cpu_load_pct(monkeypatch):
    monkeypatch.setattr(effects.os, "getloadavg", lambda: (2.0, 1.0, 1.0))
    monkeypatch.setattr(effects.os, "cpu_count", lambda: 4)
    assert effects.cpu_load_pct() == 50
    monkeypatch.setattr(effects.os, "getloadavg", lambda: (9.0, 1.0, 1.0))
    assert effects.cpu_load_pct() == 100

    def boom():
        raise OSError

    monkeypatch.setattr(effects.os, "getloadavg", boom)
    assert effects.cpu_load_pct() is None


@pytest.fixture
def proj(tmp_path):
    return [Project(name="proj-a", title="A", folder=str(tmp_path / "proj-a"))]


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(effects, "read_meminfo",
                        lambda host=None: "MemTotal: 16777216 kB\nMemAvailable: 7340032 kB\n")
    monkeypatch.setattr(effects, "cpu_load_pct", lambda: 37.0)
    monkeypatch.setattr(effects, "session_usage", lambda s: {"proj-a-strand-a": (1.9, 20.0),
                                                              "proj-a-strand-b": (1.1, 5.0)}.get(s))


def hook(tmp_path, strand, kind="e", **extra):
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": "/x/a.py"}}
    sfl.update(tmp_path, "proj-a", strand, payload, NOW)


def status(tmp_path, strand, when, ctx=40.0, cost=1.5, five=10.0, seven=20.0):
    sfl.write_status(tmp_path, "proj-a", strand,
                     {"v": 1, "time": when.isoformat(), "context_pct": ctx, "cost_usd": cost,
                      "five_hour_pct": five, "seven_day_pct": seven, "five_hour_resets_at": None}, NOW)


def sess(tmp_path, *names):
    return [(n, str(tmp_path / "proj-a")) for n in names]


def test_local_builds_strand_rows(tmp_path, proj, fake):
    hook(tmp_path, "strand-a")
    hook(tmp_path, "strand-b")
    status(tmp_path, "strand-a", NOW - timedelta(seconds=30))
    part = machines.local(ServerConfig(state_dir=tmp_path), proj, tmp_path,
                          sess(tmp_path, "proj-a-strand-a", "proj-a-strand-b"), NOW)
    assert part["mem_total_gb"] == 16.0 and part["mem_used_gb"] == 9.0 and part["cpu_pct"] == 37.0
    rows = {r["strand"]: r for r in part["strands"]}
    assert set(rows) == {"strand-a", "strand-b"}
    a = rows["strand-a"]
    assert a["rss_gb"] == 1.9 and a["cpu_pct"] == 20.0 and a["context_pct"] == 40.0 and a["cost_usd"] == 1.5
    assert a["project"] == "proj-a" and a["state"] == "working" and len(a["lane"]) == 20
    assert a["lane"].endswith("e") and a["lane"][:-1] == "-" * 19
    assert a["helpers"] == [] and a["activity"]["tool"] == "Edit" and len(a["recent"]) == 1
    assert rows["strand-b"]["context_pct"] is None


def test_dead_session_has_no_row_and_status_only_works(tmp_path, proj, fake):
    hook(tmp_path, "strand-a")
    status(tmp_path, "strand-b", NOW)  # status file only
    part = machines.local(ServerConfig(state_dir=tmp_path), proj, tmp_path, sess(tmp_path, "proj-a-strand-b"), NOW)
    assert [r["strand"] for r in part["strands"]] == ["strand-b"]
    r = part["strands"][0]
    assert r["state"] is None and r["lane"] == "-" * 20 and r["helpers"] == [] and r["recent"] == []
    assert r["context_pct"] == 40.0


def test_status_older_than_10_min_ignored(tmp_path, proj, fake):
    hook(tmp_path, "strand-a")
    status(tmp_path, "strand-a", NOW - timedelta(minutes=11))
    r = machines.local(ServerConfig(state_dir=tmp_path), proj, tmp_path, sess(tmp_path, "proj-a-strand-a"), NOW)["strands"][0]
    assert r["context_pct"] is None and r["cost_usd"] is None


def test_helpers_listed_and_stale_dropped(tmp_path, proj, fake):
    for hid, ago in (("h1", 10), ("h2", 4000)):
        sfl.update(tmp_path, "proj-a", "strand-a",
                   {"hook_event_name": "SubagentStart", "agent_id": hid, "agent_type": "Explore"},
                   NOW - timedelta(seconds=ago))
    r = machines.local(ServerConfig(state_dir=tmp_path), proj, tmp_path, sess(tmp_path, "proj-a-strand-a"), NOW)["strands"][0]
    assert [h["type"] for h in r["helpers"]] == ["Explore"] and r["helpers"][0]["tools"] == 0
    assert machines.helper_count(sfl.load(tmp_path), "proj-a", "strand-a", NOW) == 1


def row(strand, rss, **kw):
    return {"project": "proj-a", "strand": strand, "state": "idle", "rss_gb": rss, **kw}


def test_build_other_gb_and_subscription(tmp_path, fake):
    cfg = ServerConfig(state_dir=tmp_path, name="server-a")
    status(tmp_path, "strand-a", NOW - timedelta(seconds=100), five=11.0, seven=22.0)
    status(tmp_path, "strand-b", NOW - timedelta(seconds=20), five=33.0, seven=44.0)
    local_part = {"mem_total_gb": 16.0, "mem_used_gb": 9.4, "cpu_pct": 10.0,
                  "strands": [row("strand-a", 1.9), row("strand-b", 1.1)]}
    views = {"proj-a/strand-a": StrandView("proj-a", "strand-a", "running", "t", branch="feature/x")}
    out = machines.build(cfg, [], tmp_path, local_part, {}, views, NOW)
    assert out["v"] == 1 and out["time"] == "2030-01-01T12:00:30Z"
    host = out["hosts"][0]
    assert host["name"] == "server-a" and host["role"] == "main" and host["other_gb"] == 6.4
    assert [r.get("branch") for r in host["strands"]] == ["feature/x", None]
    assert out["subscription"]["five_hour_pct"] == 33.0 and out["subscription"]["seven_day_pct"] == 44.0


def test_build_drops_subscription_older_than_one_hour(tmp_path):
    cfg = ServerConfig(state_dir=tmp_path, name="server-a")
    status(tmp_path, "strand-a", NOW - timedelta(minutes=61), five=11.0, seven=22.0)
    out = machines.build(cfg, [], tmp_path, {"mem_total_gb": None, "mem_used_gb": None, "cpu_pct": None, "strands": []},
                         {}, {}, NOW)
    assert out["subscription"] is None


def test_build_keeps_subscription_up_to_one_hour(tmp_path):
    cfg = ServerConfig(state_dir=tmp_path, name="server-a")
    status(tmp_path, "strand-a", NOW - timedelta(minutes=59), five=11.0, seven=22.0)
    out = machines.build(cfg, [], tmp_path, {"mem_total_gb": None, "mem_used_gb": None, "cpu_pct": None, "strands": []},
                         {}, {}, NOW)
    assert out["subscription"]["seven_day_pct"] == 22.0 and out["subscription"]["time"] == "2030-01-01T11:01:30Z"


def test_build_without_status_files_has_no_subscription(tmp_path):
    cfg = ServerConfig(state_dir=tmp_path, name="server-a")
    out = machines.build(cfg, [], tmp_path, {"mem_total_gb": None, "mem_used_gb": None, "cpu_pct": None, "strands": []},
                         {}, {}, NOW)
    assert out["subscription"] is None and out["hosts"][0]["other_gb"] is None


def wbcfg(tmp_path):
    return ServerConfig(enabled=True, state_dir=tmp_path, name="server-a",
                        workbenches=(Workbench("server-b", "user@server-b", "proj-a", Path("/home/user/proj-a")),))


def test_pickup_without_machine_field(tmp_path, fake_ssh, proj):
    from sf_status import export
    data = {"version": export.VERSION, "now": "2026-12-07T10:00:00Z", "project": "proj-a", "offset": 0,
            "reset": False, "events": [], "reports": {}, "sessions": [], "signals": {}, "mem": None}
    fake_ssh.routes["user@server-b"] = lambda cmd, stdin: (0, json.dumps(data), "")
    snaps = pickup.pickup(wbcfg(tmp_path), proj, tmp_path, NOW)
    assert snaps["server-b"].ok is True and snaps["server-b"].machine is None
    out = machines.build(wbcfg(tmp_path), proj, tmp_path,
                         {"mem_total_gb": 16.0, "mem_used_gb": 4.0, "cpu_pct": 1.0, "strands": []}, snaps, {}, NOW)
    b = out["hosts"][1]
    assert b["name"] == "server-b" and b["role"] == "workbench" and b["strands"] == [] and b["mem_used_gb"] is None


def test_remote_machine_part_is_used(tmp_path, proj):
    snap = pickup.Snapshot("server-b", ok=True, reachable=True,
                           machine={"mem_total_gb": 8.0, "mem_used_gb": 5.0, "cpu_pct": 3.0,
                                    "strands": [row("strand-x", 2.0), "junk"]})
    local_part = {"mem_total_gb": 16.0, "mem_used_gb": 4.0, "cpu_pct": 1.0, "strands": []}
    views = {"proj-a/strand-x": StrandView("proj-a", "strand-x", "running", "t", branch="feature/y")}
    out = machines.build(wbcfg(tmp_path), proj, tmp_path, local_part, {"server-b": snap}, views, NOW)
    b = out["hosts"][1]
    assert b["other_gb"] == 3.0 and len(b["strands"]) == 1 and b["strands"][0]["branch"] == "feature/y"


def _page_usage(tmp_path, when, seven):
    (tmp_path / "page").mkdir(exist_ok=True)
    (tmp_path / "page" / "subscription.json").write_text(
        json.dumps({"time": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "seven_day_pct": seven}))


def test_build_takes_plan_usage_from_page_run_when_newer(tmp_path):
    cfg = ServerConfig(state_dir=tmp_path, name="server-a")
    status(tmp_path, "strand-a", NOW - timedelta(minutes=30), five=11.0, seven=22.0)
    _page_usage(tmp_path, NOW - timedelta(minutes=5), 36.0)
    out = machines.build(cfg, [], tmp_path, {"mem_total_gb": None, "mem_used_gb": None, "cpu_pct": None, "strands": []},
                         {}, {}, NOW)
    assert out["subscription"] == {"five_hour_pct": None, "seven_day_pct": 36.0, "five_hour_resets_at": None,
                                   "seven_day_resets_at": None, "time": "2030-01-01T11:55:30Z"}


@pytest.mark.parametrize("end, shown", [
    ((NOW + timedelta(days=5)).timestamp(), (NOW + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")),
    ((NOW - timedelta(minutes=1)).timestamp(), None), (None, None), ("x", None), (1e30, None), (float("nan"), None)])
def test_window_end_only_when_usable_and_in_the_future(end, shown):
    assert machines._window_end(end, NOW) == shown


def test_build_keeps_newer_strand_usage_and_ignores_broken_page_file(tmp_path):
    cfg = ServerConfig(state_dir=tmp_path, name="server-a")
    status(tmp_path, "strand-a", NOW - timedelta(minutes=1), five=11.0, seven=22.0)
    _page_usage(tmp_path, NOW - timedelta(minutes=5), 36.0)
    empty = {"mem_total_gb": None, "mem_used_gb": None, "cpu_pct": None, "strands": []}
    assert machines.build(cfg, [], tmp_path, empty, {}, {}, NOW)["subscription"]["seven_day_pct"] == 22.0
    (tmp_path / "page" / "subscription.json").write_text("[")
    status(tmp_path, "strand-a", NOW - timedelta(minutes=90), five=11.0, seven=22.0)
    assert machines.build(cfg, [], tmp_path, empty, {}, {}, NOW)["subscription"] is None
