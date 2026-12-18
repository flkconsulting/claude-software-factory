import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from sf_status import events, export, pickup
from sf_status.config import ServerConfig, Workbench
from sf_status.projects import Project

NOW = datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc)
TARGET = "user@server-b"
OTHER = "user@server-c"


@pytest.fixture
def wbs():
    return (Workbench("server-b", TARGET, "proj-a", Path("/home/user/proj-a")),)


@pytest.fixture
def cfg2(tmp_path, wbs):
    return ServerConfig(enabled=True, state_dir=tmp_path, usage_report=False, name="server-a", workbenches=wbs)


@pytest.fixture
def items(tmp_path):
    return [Project(name="proj-a", title="A", folder=str(tmp_path / "proj-a"))]


def ev(i=1, **kw):
    return {"kind": "report", "strand": "x", "state": "running", "text": f"t{i}", "time": f"2026-12-07T09:0{i}:00Z",
            "project": "proj-a", **kw}


def answer(**kw):
    base = {"version": export.VERSION, "now": "2026-12-07T10:00:00Z", "project": "proj-a", "offset": 0,
            "reset": False, "events": [], "reports": {}, "sessions": [], "signals": {}, "mem": None}
    return {**base, **kw}


def serve(fake_ssh, data, target=TARGET):
    fake_ssh.routes[target] = lambda cmd, stdin: (0, data if isinstance(data, str) else json.dumps(data), "")


def run(cfg2, items, tmp_path, now=NOW):
    return pickup.pickup(cfg2, items, tmp_path, now)


def stored(tmp_path, kind=None):
    got = events.read(tmp_path, "proj-a")[0]
    return [e for e in got if kind is None or e["kind"] == kind]


def marker(tmp_path):
    return json.loads((tmp_path / "markers" / "pickup.json").read_text())["server-b"]


def test_events_picked_with_host_and_original_time(fake_ssh, cfg2, items, tmp_path):
    serve(fake_ssh, answer(events=[ev(1, project="other-name")], offset=100))
    snap = run(cfg2, items, tmp_path)["server-b"]
    assert snap.ok and snap.reachable and snap.version_ok
    got = stored(tmp_path)
    assert len(got) == 1
    assert got[0]["host"] == "server-b" and got[0]["time"] == "2026-12-07T09:01:00Z"
    assert got[0]["picked_at"] == "2026-12-07T10:00:00Z" and got[0]["project"] == "proj-a"
    assert fake_ssh.calls[0][:3] == ("ssh", TARGET, "sf-status export --project proj-a --since 0 --clone /home/user/proj-a")


def test_second_pickup_starts_at_offset_no_duplicates(fake_ssh, cfg2, items, tmp_path):
    serve(fake_ssh, answer(events=[ev(1)], offset=123))
    run(cfg2, items, tmp_path)
    serve(fake_ssh, answer(events=[], offset=123))
    run(cfg2, items, tmp_path)
    assert fake_ssh.calls[-1][2] == "sf-status export --project proj-a --since 123 --clone /home/user/proj-a"
    assert len(stored(tmp_path)) == 1


def test_crash_between_event_and_marker_no_duplicates(fake_ssh, cfg2, items, tmp_path):
    serve(fake_ssh, answer(events=[ev(1), ev(2)], offset=50))
    run(cfg2, items, tmp_path)
    (tmp_path / "markers" / "pickup.json").unlink()  # the marker was not saved
    before = (tmp_path / "events" / "proj-a.jsonl").read_bytes()
    run(cfg2, items, tmp_path)
    assert (tmp_path / "events" / "proj-a.jsonl").read_bytes() == before
    assert marker(tmp_path)["offset"] == 50


def test_reset_rereads_without_duplicates(fake_ssh, cfg2, items, tmp_path):
    serve(fake_ssh, answer(events=[ev(1), ev(2)], offset=50))
    run(cfg2, items, tmp_path)
    serve(fake_ssh, answer(events=[ev(1), ev(2), ev(3)], offset=80, reset=True))
    run(cfg2, items, tmp_path)
    assert [e["text"] for e in stored(tmp_path)] == ["t1", "t2", "t3"]
    assert marker(tmp_path)["offset"] == 80


@pytest.mark.parametrize("out", [
    "note: motd\n" + json.dumps(answer()),
    json.dumps(answer(events=[ev(1)]))[:-30],
    "[]",
    "",
    json.dumps({k: v for k, v in answer().items() if k != "signals"}),
    json.dumps(answer(offset="5")),
    json.dumps(answer(events=["x"])),
    json.dumps(answer(mem={"total_kb": "1"})),
])
def test_garbage_output_counts_as_failure_and_writes_nothing(fake_ssh, cfg2, items, tmp_path, out):
    serve(fake_ssh, out)
    snap = run(cfg2, items, tmp_path)["server-b"]
    assert not snap.ok and not snap.reachable
    assert stored(tmp_path) == [] and marker(tmp_path)["fails"] == 1 and marker(tmp_path)["offset"] == 0


def test_nonzero_exit_is_failure(fake_ssh, cfg2, items, tmp_path):
    fake_ssh.routes[TARGET] = lambda cmd, stdin: (255, json.dumps(answer()), "boom")
    assert not run(cfg2, items, tmp_path)["server-b"].reachable


def test_one_invalid_event_skipped_rest_written(fake_ssh, cfg2, items, tmp_path):
    bad_time = ev(2, time="yesterday")
    too_long = ev(3, text="x" * 70000)
    serve(fake_ssh, answer(events=[ev(1), bad_time, too_long, ev(4)], offset=9))
    snap = run(cfg2, items, tmp_path)["server-b"]
    assert snap.ok and [e["text"] for e in stored(tmp_path)] == ["t1", "t4"]
    log = (tmp_path / "run.log").read_text()
    assert log.count("pickup server-b: event skipped") == 2
    assert marker(tmp_path)["offset"] == 9


def test_version_mismatch_hint_once_no_pickup(fake_ssh, cfg2, items, tmp_path):
    serve(fake_ssh, answer(version="0.0.1", events=[ev(1)], offset=7))
    for _ in range(2):
        snap = run(cfg2, items, tmp_path)["server-b"]
        assert snap.version_ok is False and snap.ok is False and snap.reachable is True
    notes = stored(tmp_path, "notice")
    assert [n["title"] for n in notes] == ["server-b: sf-status version differs"]
    assert notes[0]["level"] == "warning" and stored(tmp_path, "report") == []
    assert marker(tmp_path)["offset"] == 0


def test_unreachable_notice_only_after_second_failure(fake_ssh, cfg2, items, tmp_path):
    notes = lambda: [n["title"] for n in stored(tmp_path, "notice")]  # noqa: E731
    run(cfg2, items, tmp_path)  # no route: timeout
    assert notes() == []
    run(cfg2, items, tmp_path)
    assert notes() == ["server-b: workbench unreachable"]
    assert stored(tmp_path, "notice")[0]["level"] == "warning"
    run(cfg2, items, tmp_path)
    assert notes() == ["server-b: workbench unreachable"]
    assert marker(tmp_path)["down"] is True and marker(tmp_path)["fails"] == 3


def test_recovery_notice_exactly_once_offset_continues(fake_ssh, cfg2, items, tmp_path):
    serve(fake_ssh, answer(events=[ev(1)], offset=40))
    run(cfg2, items, tmp_path)
    del fake_ssh.routes[TARGET]
    run(cfg2, items, tmp_path)
    run(cfg2, items, tmp_path)
    serve(fake_ssh, answer(events=[ev(2)], offset=70))
    run(cfg2, items, tmp_path)
    run(cfg2, items, tmp_path)
    assert fake_ssh.calls[2][2].endswith("--since 40 --clone /home/user/proj-a") and fake_ssh.calls[3][2].endswith("--since 40 --clone /home/user/proj-a")
    titles = [n["title"] for n in stored(tmp_path, "notice")]
    assert titles == ["server-b: workbench unreachable", "server-b: workbench reachable again"]
    assert stored(tmp_path, "notice")[1]["level"] == "info"
    assert marker(tmp_path) == {**marker(tmp_path), "fails": 0, "down": False, "offset": 70}


def test_timeout_on_one_host_does_not_block_other_host_or_local(fake_ssh, tmp_path, items):
    two = (Workbench("server-b", TARGET, "proj-a", Path("/home/user/proj-a")),
           Workbench("server-c", OTHER, "proj-a", Path("/home/user/proj-a")))
    cfg = ServerConfig(enabled=True, state_dir=tmp_path, usage_report=False, name="server-a", workbenches=two)
    serve(fake_ssh, answer(events=[ev(1)], offset=5), target=OTHER)  # server-b has no route: timeout
    got = pickup.pickup(cfg, items, tmp_path, NOW)
    assert not got["server-b"].reachable and got["server-c"].ok
    assert [e["host"] for e in stored(tmp_path)] == ["server-c"]


def test_exception_in_one_host_is_contained(fake_ssh, cfg2, items, tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("disk\nfull")
    monkeypatch.setattr(pickup, "_write_events", boom)
    serve(fake_ssh, answer(events=[ev(1)]))
    snap = run(cfg2, items, tmp_path)["server-b"]
    assert not snap.ok and "RuntimeError: disk full" in (tmp_path / "run.log").read_text()


def test_workbench_of_unknown_project_is_skipped(fake_ssh, cfg2, tmp_path):
    assert pickup.pickup(cfg2, [], tmp_path, NOW) == {} and fake_ssh.calls == []


def test_snapshot_carries_sessions_signals_reports_mem(fake_ssh, cfg2, items, tmp_path):
    serve(fake_ssh, answer(sessions=[{"name": "proj-a-x", "path": "/home/user/proj-a-x"}],
                           signals={"proj-a-x": {"pane_hash": "h1", "last_message": "2026-12-07T08:00:00Z",
                                                 "children": []}},
                           reports={"x": "A DONE\nbody\n"}, mem={"total_kb": 16 * 1048576, "available_kb": 9 * 1048576}))
    snap = run(cfg2, items, tmp_path)["server-b"]
    assert snap.sessions == [("proj-a-x", "/home/user/proj-a-x")]
    assert snap.signals["proj-a-x"]["pane_hash"] == "h1"
    assert snap.reports == {"x": "A DONE\nbody\n"}
    assert snap.mem.available_gb == 9.0


def test_signal_age_uses_remote_clock(fake_ssh, cfg2, items, tmp_path):
    # the workbench clock runs 2 h behind this server: its "now" is 08:00 while ours is 10:00
    serve(fake_ssh, answer(now="2026-12-07T08:00:00Z",
                           signals={"proj-a-x": {"pane_hash": "h", "last_message": "2026-12-07T07:30:00Z",
                                                 "children": []}}))
    snap = run(cfg2, items, tmp_path)["server-b"]
    assert snap.signals["proj-a-x"]["age_s"] == 1800  # not 2.5 h


def test_exception_counts_as_failure_notice_on_second(fake_ssh, cfg2, items, tmp_path, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(pickup, "_write_events", boom)
    serve(fake_ssh, answer(events=[ev(1)]))
    first = run(cfg2, items, tmp_path)["server-b"]
    assert (first.fails, first.down) == (1, False) and stored(tmp_path, "notice") == []
    second = run(cfg2, items, tmp_path)["server-b"]
    assert (second.fails, second.down) == (2, True)
    run(cfg2, items, tmp_path)
    assert [n["title"] for n in stored(tmp_path, "notice")] == ["server-b: workbench unreachable"]
    assert marker(tmp_path)["fails"] == 3 and marker(tmp_path)["down"] is True


def test_failure_snapshot_carries_fails_and_down(fake_ssh, cfg2, items, tmp_path):
    snaps = [run(cfg2, items, tmp_path)["server-b"] for _ in range(3)]
    assert [(s.fails, s.down, s.reachable) for s in snaps] == [(1, False, False), (2, True, False), (3, True, False)]


def test_recovery_notice_once_even_if_event_write_fails(fake_ssh, cfg2, items, tmp_path, monkeypatch):
    run(cfg2, items, tmp_path)
    run(cfg2, items, tmp_path)  # down
    serve(fake_ssh, answer(events=[ev(1)], offset=9))
    real = pickup._write_events

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(pickup, "_write_events", boom)
    run(cfg2, items, tmp_path)  # answers, but writing fails after the recovery notice
    monkeypatch.setattr(pickup, "_write_events", real)
    snap = run(cfg2, items, tmp_path)["server-b"]
    assert snap.ok
    titles = [n["title"] for n in stored(tmp_path, "notice")]
    assert titles.count("server-b: workbench reachable again") == 1
    assert [e["text"] for e in stored(tmp_path, "report")] == ["t1"]


def test_local_result_from_a_workbench_is_not_stored_again(fake_ssh, cfg2, items, tmp_path):
    result = {"kind": "local_result", "strand": "x", "request_id": "x-l1", "state": "ok", "text": "fine",
              "time": "2026-12-07T09:05:00Z", "project": "proj-a"}
    serve(fake_ssh, answer(events=[ev(1), result], offset=100))
    run(cfg2, items, tmp_path)
    assert [e["kind"] for e in stored(tmp_path)] == ["report"]
    serve(fake_ssh, answer(events=[ev(1), result], offset=100))
    run(cfg2, items, tmp_path)
    assert [e["kind"] for e in stored(tmp_path)] == ["report"]


def test_pickup_machine_wrong_type(fake_ssh, cfg2, items, tmp_path):
    serve(fake_ssh, answer(machine="x"))
    snap = run(cfg2, items, tmp_path)["server-b"]
    assert snap.ok is True and snap.machine is None


def test_stall_measured_here_is_not_picked_up_twice(fake_ssh, cfg2, items, tmp_path):
    stall = ev(1, kind="stall", session="proj-a-x", minutes=45)
    stall.pop("state"), stall.pop("text")
    note = ev(2, kind="notice", level="warning", title="x: possibly stalled")
    other = ev(3, kind="notice", level="warning", title="x: look")
    for n in (note, other):
        n.pop("state")
    serve(fake_ssh, answer(events=[stall, note, other], offset=9))
    run(cfg2, items, tmp_path)
    assert [e["title"] for e in stored(tmp_path, "notice")] == ["x: look"] and stored(tmp_path, "stall") == []


def test_images_of_a_workbench_review_are_fetched(fake_ssh, cfg2, items, tmp_path, monkeypatch):
    import hashlib

    from sf_status import effects, review
    png = b"\x89PNG\r\n\x1a\nabc"
    req = {"kind": "review_request", "strand": "x", "round": 1, "title": "Look", "time": "2026-12-07T09:01:00Z",
           "project": "proj-a", "images": [{"name": "01.png", "caption": "c", "sha256": hashlib.sha256(png).hexdigest()}]}
    serve(fake_ssh, answer(events=[req], offset=9))
    monkeypatch.setattr(effects, "remote_state_dir", lambda wb: "/home/user/state")
    content, asked = [None, b"broken", png], []

    def copy(target, remote_path, local, timeout=30):
        asked.append(remote_path)
        data = content.pop(0)
        if data is not None:
            Path(local).write_bytes(data)
        return data is not None
    monkeypatch.setattr(effects, "scp_from", copy)
    for _ in range(2):  # a failed copy, then a damaged one
        assert run(cfg2, items, tmp_path)["server-b"].ok
        with pytest.raises(ValueError):
            review.image_bytes(tmp_path, "proj-a", "x", 1, "01.png")
    run(cfg2, items, tmp_path)
    assert review.image_bytes(tmp_path, "proj-a", "x", 1, "01.png") == png
    run(cfg2, items, tmp_path)
    assert asked == ["/home/user/state/reviews/proj-a/x/1/01.png"] * 3
