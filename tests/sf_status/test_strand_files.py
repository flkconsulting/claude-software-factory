import json
import multiprocessing
from datetime import datetime, timedelta, timezone

from sf_status import strand_files as sfl

NOW = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
ISO = NOW.isoformat()


def ev(name, **kw):
    return {"hook_event_name": name, **kw}


def pre(tool="Edit", inp=None, **kw):
    return ev("PreToolUse", tool_name=tool,
              tool_input=inp or {"file_path": "/home/user/proj-a/src/liste.py"}, **kw)


def test_classify():
    assert sfl.classify("Edit", {"file_path": "/home/user/proj-a/src/liste.py"}) == ("Edit", "liste.py", "e")
    assert sfl.classify("Read", {"file_path": "/x/modell.py"}) == ("Read", "modell.py", "r")
    assert sfl.classify("Grep", {"pattern": "geheim"}) == ("Grep", "", "r")
    assert sfl.classify("Bash", {"command": "uvx pytest -q tests"}) == ("Bash", "Tests", "t")
    assert sfl.classify("Bash", {"command": "rm -rf build"}) == ("Bash", "", "e")
    assert sfl.classify("Agent", {"subagent_type": "Explore", "prompt": "x"}) == ("Agent", "Explore", "e")


def test_apply_pre_tool_main_agent():
    r = sfl.apply(None, pre(), NOW)
    act = {"tool": "Edit", "target": "liste.py", "time": ISO}
    assert r["v"] == 1 and r["state"] == "working"
    assert r["activity"] == act and r["recent"][0] == act
    assert r["lane"] == {ISO: "e"}
    assert r["notified"] == {} and r["gate"] is None and r["failure"] is None


def test_apply_subagent_lifecycle():
    r = sfl.apply(None, ev("SubagentStart", agent_id="a1", agent_type="Explore"), NOW)
    assert r["helpers"]["a1"] == {"type": "Explore", "since": ISO, "tools": 0, "last": ISO}
    act = r["activity"]
    t2 = NOW + timedelta(seconds=5)
    r = sfl.apply(r, pre(agent_id="a1"), t2)
    r = sfl.apply(r, pre(agent_id="a1"), t2)
    assert r["helpers"]["a1"]["tools"] == 2
    assert r["activity"] == act
    r = sfl.apply(r, ev("SubagentStop", agent_id="a1"), t2)
    assert "a1" not in r["helpers"]


def test_apply_permission_then_resume():
    r = sfl.apply(None, pre(), NOW)
    t2 = NOW + timedelta(minutes=5)
    r = sfl.apply(r, ev("Notification", notification_type="permission_prompt"), t2)
    assert r["state"] == "permission"
    assert r["lane"][sfl.block_start(t2)] == "w"
    t3 = t2 + timedelta(minutes=1)
    r = sfl.apply(r, ev("PostToolUse", tool_name="Edit", tool_input={}), t3)
    assert r["state"] == "working" and r["since"] == t3.isoformat()


def test_apply_stop_and_failure():
    r = sfl.apply(None, ev("Stop"), NOW)
    assert r["state"] == "idle"
    r = sfl.apply(r, ev("StopFailure", error="rate_limit"), NOW)
    assert r["state"] == "failed"
    assert r["failure"]["error"] == "rate_limit"
    r = sfl.apply(r, pre(), NOW)
    assert r["state"] == "working" and r["failure"] is None


def test_background_helper_outlives_the_turn():
    # a helper started in the background keeps running after the main agent's turn ends (Stop / StopFailure)
    r = sfl.apply(None, ev("SubagentStart", agent_id="a1", agent_type="general-purpose"), NOW)
    r = sfl.apply(r, ev("Stop"), NOW)
    assert r["state"] == "idle" and set(r["helpers"]) == {"a1"}
    r = sfl.apply(r, ev("StopFailure", error="rate_limit"), NOW)
    assert set(r["helpers"]) == {"a1"}
    r = sfl.apply(r, pre("Bash", {"command": "ls"}, agent_id="a1"), NOW)
    assert r["helpers"]["a1"]["tools"] == 1 and r["state"] == "failed"  # a helper's tool is not the strand's
    r = sfl.apply(r, ev("SubagentStop", agent_id="a1"), NOW)
    assert r["helpers"] == {}


def test_stale_helper_dropped():
    old = (NOW - timedelta(minutes=31)).isoformat()
    rec = sfl.apply(None, pre(), NOW)
    rec["helpers"] = {"a1": {"type": "x", "since": old, "tools": 1, "last": old}}
    r = sfl.apply(rec, ev("Notification", notification_type="idle_prompt"), NOW)
    assert r["helpers"] == {}


def test_lane_keeps_20_blocks():
    r = None
    for i in range(25):
        r = sfl.apply(r, pre(), NOW + timedelta(seconds=180 * i))
    assert len(r["lane"]) == 20
    assert min(r["lane"]) == (NOW + timedelta(seconds=180 * 5)).isoformat()


def test_lane_rank_in_block():
    r = sfl.apply(None, pre("Read", {"file_path": "/x/a.py"}), NOW)
    r = sfl.apply(r, pre("Bash", {"command": "pytest"}), NOW + timedelta(seconds=10))
    r = sfl.apply(r, pre("Edit"), NOW + timedelta(seconds=20))
    r = sfl.apply(r, ev("Notification", notification_type="permission_prompt"), NOW + timedelta(seconds=30))
    assert r["lane"] == {ISO: "t"}


def test_recent_max_5():
    r = None
    for i in range(8):
        r = sfl.apply(r, pre(inp={"file_path": f"/x/f{i}.py"}), NOW + timedelta(seconds=i))
    assert len(r["recent"]) == 5
    assert r["recent"][0]["target"] == "f7.py"


def test_no_content_stored(tmp_path):
    payload = pre("Bash", {"command": "echo GEHEIM-123", "content": "GEHEIM-789"}, prompt="GEHEIM-456")
    sfl.update(tmp_path, "proj-a", "s1", payload, NOW)
    p = sfl.files_dir(tmp_path, "proj-a") / "s1.json"
    assert "GEHEIM" not in p.read_text()
    for name in ("Write", "Edit"):
        edit = pre(name, {"file_path": "/home/user/a.py", "content": "GEHEIM-1",
                          "old_string": "GEHEIM-2", "new_string": "GEHEIM-3"})
        sfl.update(tmp_path, "proj-a", "s1", edit, NOW)
    text = p.read_text()
    assert "GEHEIM" not in text and "a.py" in text


def _worker(args):
    d, i = args
    for n in range(20):
        sfl.update(d, "proj-a", "s1", pre(inp={"file_path": f"/x/w{i}n{n}.py"}), NOW + timedelta(seconds=n))
    sfl.update(d, "proj-a", "s1", {"hook_event_name": "SubagentStart", "agent_id": f"agent-{i}",
                                   "agent_type": "Explore"}, NOW + timedelta(seconds=30))


def test_update_concurrent_writers(tmp_path):
    with multiprocessing.Pool(8) as pool:
        pool.map(_worker, [(tmp_path, i) for i in range(8)])
    data = json.loads((sfl.files_dir(tmp_path, "proj-a") / "s1.json").read_text())
    assert len(data["recent"]) == 5
    assert set(data["helpers"]) == {f"agent-{i}" for i in range(8)}  # no lost update


def test_load_merges_status_and_skips_broken(tmp_path):
    sfl.update(tmp_path, "proj-a", "s1", pre(), NOW)
    st = {"v": 1, "time": ISO, "context_pct": 12.5, "cost_usd": None,
          "five_hour_pct": None, "seven_day_pct": None, "five_hour_resets_at": None}
    sfl.write_status(tmp_path, "proj-a", "s1", st, NOW)
    sfl.write_status(tmp_path, "proj-a", "s2", st, NOW)  # status only, no hook file
    d = sfl.files_dir(tmp_path, "proj-a")
    (d / "bad.json").write_text("{nope")
    out = sfl.load(tmp_path)
    assert out[("proj-a", "s1")]["status"] == st
    assert out[("proj-a", "s1")]["state"] == "working"
    assert ("proj-a", "bad") not in out


def test_prune_removes_old_dead_files(tmp_path):
    import os
    for s in ("dead", "alive"):
        sfl.update(tmp_path, "proj-a", s, pre(), NOW)
        sfl.write_status(tmp_path, "proj-a", s, {"v": 1}, NOW)
    d = sfl.files_dir(tmp_path, "proj-a")
    old = (NOW - timedelta(days=2)).timestamp()
    for f in d.iterdir():
        os.utime(f, (old, old))
    sfl.prune(tmp_path, {("proj-a", "alive")}, NOW)
    names = sorted(f.name for f in d.iterdir() if f.suffix == ".json")
    assert names == ["alive.json", "alive.status.json"]


def test_session_change_resets_gate_and_marks_start(tmp_path):
    sfl.update(tmp_path, "proj-a", "s1", pre(session_id="a"), NOW)
    sfl.set_gate(tmp_path, "proj-a", "s1", checked="x")
    rec = sfl.update(tmp_path, "proj-a", "s1", pre(session_id="a"), NOW + timedelta(seconds=5))
    assert rec["gate"] == {"checked": "x"} and rec["session"]["start"] == NOW.isoformat()
    rec = sfl.update(tmp_path, "proj-a", "s1", pre(session_id="b"), NOW + timedelta(seconds=9))
    assert rec["gate"] is None and rec["session"] == {"id": "b", "start": (NOW + timedelta(seconds=9)).isoformat()}
