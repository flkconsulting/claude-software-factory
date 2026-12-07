import dataclasses
import multiprocessing
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sf_status import brake
from sf_status.brake import BrakeResult, Mem

NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)
GB = 1024 * 1024  # kB per GB


def mem(free_gb: float) -> Mem:
    return Mem(total_kb=32 * GB, available_kb=int(free_gb * GB))


def result(host: str, free_gb: float | None, ok: bool = True) -> BrakeResult:
    return BrakeResult(host, ok, free_gb, 0.0, "")


def test_parse_meminfo():
    m = brake.parse_meminfo("MemTotal:       32000000 kB\nMemFree: 1 kB\nMemAvailable:    9000000 kB\n")
    assert m is not None and m.total_kb == 32000000
    assert abs(m.available_gb - 8.58) < 0.01 and abs(m.total_gb - 30.52) < 0.01


def test_parse_meminfo_garbage():
    for text in ("", None, "MemAvailable: x kB", "MemTotal: 1 kB\n", "MemAvailable: 1 kB\n",
                 "MemTotal: 1 kB\nMemAvailable: 1.5 kB\n", "Welcome to server-a\n", "MemTotal: \u00b2 kB\nMemAvailable: 1 kB"):
        assert brake.parse_meminfo(text) is None


def test_evaluate_threshold(cfg):
    cfg = dataclasses.replace(cfg, name="server-a", min_free_gb=8)
    assert brake.evaluate(cfg, "server-a", mem(8.0), {}, NOW).ok is True
    low = brake.evaluate(cfg, "server-a", mem(7.9), {}, NOW)
    assert low.ok is False and "min_free_gb is 8" in low.reason and "7.9 GB" in low.reason


def test_evaluate_counts_reservations(cfg):
    cfg = dataclasses.replace(cfg, min_free_gb=8)
    fresh = {"server-a": [(NOW - timedelta(minutes=1)).strftime(brake.TIME_FORMAT)]}
    old = {"server-a": [(NOW - timedelta(minutes=11)).strftime(brake.TIME_FORMAT)]}
    r = brake.evaluate(cfg, "server-a", mem(9), fresh, NOW)
    assert r.ok is False and r.reserved_gb == 5 and abs(r.free_gb - 4) < 0.01
    assert brake.evaluate(cfg, "server-a", mem(9), old, NOW).ok is True


def test_unreadable_memory_refuses(cfg):
    r = brake.evaluate(cfg, "server-a", None, {}, NOW)
    assert r.ok is False and r.free_gb is None and r.reason == "cannot read free memory of server-a"


def test_choose_host_most_free(cfg):
    cfg = dataclasses.replace(cfg, name="server-a")
    assert brake.choose_host(cfg, {"server-a": result("server-a", 10), "server-b": result("server-b", 20)}) == "server-b"
    assert brake.choose_host(cfg, {"server-a": result("server-a", 30), "server-b": result("server-b", 20, ok=False)}) == "server-a"


def test_choose_host_tie_prefers_local(cfg):
    cfg = dataclasses.replace(cfg, name="server-a")
    results = {"server-b": result("server-b", 12), "server-a": result("server-a", 12)}
    assert brake.choose_host(cfg, results) == "server-a"


def test_choose_host_none_ok(cfg):
    assert brake.choose_host(cfg, {"server-a": result("server-a", 2, ok=False),
                                   "server-b": result("server-b", None, ok=False)}) is None
    assert brake.choose_host(cfg, {}) is None


def test_reservation_survives_marker_roundtrip(tmp_path):
    brake.reserve(tmp_path, "server-a", NOW)
    brake.reserve(tmp_path, "server-b", NOW)
    loaded = brake.load_reservations(tmp_path, NOW + timedelta(minutes=5))
    assert len(loaded["server-a"]) == 1 and len(loaded["server-b"]) == 1
    assert brake.load_reservations(tmp_path, NOW + timedelta(minutes=10))["server-a"] == []
    brake.release(tmp_path, "server-a", NOW)
    loaded = brake.load_reservations(tmp_path, NOW)
    assert loaded["server-a"] == [] and len(loaded["server-b"]) == 1


def test_load_reservations_ignores_garbage(tmp_path):
    (tmp_path / "markers").mkdir()
    (tmp_path / "markers" / "reserve.json").write_text('{"server-a": ["x", 5, null], "server-b": "no"}')
    assert brake.load_reservations(tmp_path, NOW) == {"server-a": [], "server-b": []}


def _start(state_dir: str, queue) -> None:
    """One launch's check-and-reserve with 12 GB free; defined at module level so that spawn can import it."""
    from sf_status.config import ServerConfig
    cfg = ServerConfig(enabled=True, state_dir=Path(state_dir), usage_report=False, min_free_gb=8)
    with brake.start_lock(Path(state_dir)):
        r = brake.evaluate(cfg, "server-a", mem(12), brake.load_reservations(Path(state_dir), NOW), NOW)
        if r.ok:
            time.sleep(0.3)  # widen the race window: without the lock both would pass
            brake.reserve(Path(state_dir), "server-a", NOW)
    queue.put(r.ok)


def test_two_starts_one_slot(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    procs = [ctx.Process(target=_start, args=(str(tmp_path), queue)) for _ in range(2)]
    for p in procs:
        p.start()
    answers = sorted(queue.get(timeout=60) for _ in procs)
    for p in procs:
        p.join(timeout=60)
    assert answers == [False, True]
