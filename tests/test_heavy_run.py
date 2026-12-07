import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "heavy-run.sh"

pytestmark = pytest.mark.skipif(shutil.which("flock") is None, reason="flock not installed")


@pytest.fixture
def env(tmp_path):
    def make(slots, min_free_gb=None):
        home = tmp_path / "home"
        (home / ".claude").mkdir(parents=True, exist_ok=True)
        cfg = {"server": {"heavy_slots": slots, "state_dir": str(tmp_path / "state")}}
        if min_free_gb is not None:
            cfg["server"]["min_free_gb"] = min_free_gb
        (home / ".claude" / "software-factory.json").write_text(json.dumps(cfg), encoding="utf-8")
        e = dict(os.environ)
        e["HOME"] = str(home)
        e["SF_HEAVY_POLL"] = "0.2"
        return e, tmp_path / "state" / "heavy"
    return make


def run(args, e, **kw):
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=e, timeout=30, **kw)


def hold(lock, seconds):
    lock.parent.mkdir(parents=True, exist_ok=True)
    p = subprocess.Popen(["flock", str(lock), "sleep", str(seconds)], start_new_session=True)
    time.sleep(0.5)
    return p


def release(p):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    p.wait()


def test_no_args_exit_2(env):
    e, _ = env(1)
    r = run([], e)
    assert r.returncode == 2
    assert "usage" in r.stderr


def test_passes_exit_code(env):
    e, _ = env(1)
    assert run(["sh", "-c", "exit 7"], e).returncode == 7
    assert run(["true"], e).returncode == 0


def test_second_job_waits_with_one_slot(env):
    e, heavy = env(1)
    holder = hold(heavy / "slot-1.lock", 2)
    try:
        t0 = time.monotonic()
        r = run(["true"], e)
        waited = time.monotonic() - t0
    finally:
        release(holder)
    assert r.returncode == 0
    assert waited >= 1.0
    assert r.stderr.count("waiting for a heavy-run slot") == 1


def test_two_slots_run_parallel(env):
    e, heavy = env(2)
    holder = hold(heavy / "slot-1.lock", 10)
    try:
        t0 = time.monotonic()
        r = run(["true"], e)
        waited = time.monotonic() - t0
    finally:
        release(holder)
    assert r.returncode == 0
    assert waited < 5.0
    assert "waiting" not in r.stderr


def test_heavy_run_term_waits_for_child(env, tmp_path):
    e, heavy = env(1)
    pidfile = tmp_path / "child.pid"
    p = subprocess.Popen(["bash", str(SCRIPT), "sh", "-c", f"echo $$ > {pidfile}; exec sleep 30"],
                         env=e, start_new_session=True)
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (pidfile.exists() and pidfile.read_text().strip()):
            time.sleep(0.1)
        child = int(pidfile.read_text().strip())
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=10)
        with pytest.raises(ProcessLookupError):
            os.kill(child, 0)
        # slot lock is free again
        r = subprocess.run(["flock", "-n", str(heavy / "slot-1.lock"), "true"], timeout=10)
        assert r.returncode == 0
    finally:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait()


def test_heavy_run_invalid_slots_falls_back_to_two(env):
    e, heavy = env(0)
    h1 = hold(heavy / "slot-1.lock", 10)
    h2 = None
    try:
        t0 = time.monotonic()
        r = run(["true"], e)
        assert r.returncode == 0 and time.monotonic() - t0 < 5.0 and "waiting" not in r.stderr
        h2 = hold(heavy / "slot-2.lock", 10)
        p = subprocess.Popen(["bash", str(SCRIPT), "true"], env=e, stderr=subprocess.PIPE, text=True)
        time.sleep(1.5)
        assert p.poll() is None
        release(h1)
        assert p.wait(timeout=10) == 0
    finally:
        release(h1)
        if h2 is not None:
            release(h2)


def test_stdin_reaches_command(env):
    e, _ = env(1)
    r = run(["cat"], e, input="hello\n")
    assert r.returncode == 0 and r.stdout == "hello\n"


def _sleepers(marker):
    """Pids of processes whose command line is `sleep <marker>` (Linux /proc)."""
    out = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                if (d / "cmdline").read_bytes().split(b"\0")[:2] == [b"sleep", marker.encode()]:
                    out.append(int(d.name))
            except OSError:
                pass
    return out


@pytest.mark.skipif(not Path("/proc/self").exists(), reason="needs /proc")
def test_heavy_run_int_to_group_ends_command(env):
    e, heavy = env(1)
    marker = "7731"
    p = subprocess.Popen(["bash", str(SCRIPT), "sh", "-c", f"sleep {marker}; true"],
                         env=e, start_new_session=True)
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not _sleepers(marker):
            time.sleep(0.1)
        assert _sleepers(marker)
        os.killpg(p.pid, signal.SIGINT)
        p.wait(timeout=10)
        time.sleep(0.5)
        assert _sleepers(marker) == [], "command tree survived Ctrl-C"
        r = subprocess.run(["flock", "-n", str(heavy / "slot-1.lock"), "true"], timeout=10)
        assert r.returncode == 0
    finally:
        for pid in _sleepers(marker):
            os.kill(pid, signal.SIGKILL)
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait()


def _meminfo(path, gb):
    path.write_text(f"MemTotal:       99999999 kB\nMemAvailable:   {int(gb * 1048576)} kB\n", encoding="utf-8")


def test_waits_for_memory_then_runs(env, tmp_path):
    e, _ = env(1, min_free_gb=8)
    mi = tmp_path / "meminfo"
    _meminfo(mi, 1)
    e["SF_MEMINFO"] = str(mi)
    p = subprocess.Popen(["bash", str(SCRIPT), "true"], env=e, stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(1)
        assert p.poll() is None
        _meminfo(mi, 20)
        _, err = p.communicate(timeout=15)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    assert p.returncode == 0
    assert err.count("waiting for free memory") == 1


def test_memory_ok_runs_immediately(env, tmp_path):
    e, _ = env(1, min_free_gb=8)
    mi = tmp_path / "meminfo"
    _meminfo(mi, 20)
    e["SF_MEMINFO"] = str(mi)
    r = run(["true"], e)
    assert r.returncode == 0
    assert "waiting" not in r.stderr


def test_unreadable_meminfo_does_not_block(env, tmp_path):
    e, _ = env(1, min_free_gb=8)
    e["SF_MEMINFO"] = str(tmp_path / "missing")
    r = run(["true"], e)
    assert r.returncode == 0 and "waiting" not in r.stderr
    nomem = tmp_path / "nomem"
    nomem.write_text("MemTotal: 1000 kB\n", encoding="utf-8")
    e["SF_MEMINFO"] = str(nomem)
    r = run(["true"], e)
    assert r.returncode == 0 and "waiting" not in r.stderr


def test_slot_message_unchanged(env, tmp_path):
    e, heavy = env(1, min_free_gb=8)
    mi = tmp_path / "meminfo"
    _meminfo(mi, 20)
    e["SF_MEMINFO"] = str(mi)
    holder = hold(heavy / "slot-1.lock", 2)
    try:
        r = run(["true"], e)
    finally:
        release(holder)
    assert r.returncode == 0
    assert r.stderr.count("waiting for a heavy-run slot") == 1
    assert "free memory" not in r.stderr
