"""Memory brake: no strand starts on a host with too little free memory.

A start reserves RESERVE_GB for RESERVE_MINUTES on its host, so that strands started in quick succession
(before the new Claude process has taken its memory) do not all see the same free memory."""
import contextlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import events
from .config import ServerConfig

try:
    import fcntl
except ImportError:  # Windows: the Watcher imports sf_status there; strands only start on a POSIX server
    fcntl = None

RESERVE_GB = 5
RESERVE_MINUTES = 10
EXIT_WAIT = 75  # EX_TEMPFAIL: nothing is wrong, try again later
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_KB_PER_GB = 1024 * 1024


@dataclass(frozen=True)
class Mem:
    total_kb: int
    available_kb: int

    @property
    def available_gb(self) -> float:
        return self.available_kb / _KB_PER_GB

    @property
    def total_gb(self) -> float:
        return self.total_kb / _KB_PER_GB


@dataclass(frozen=True)
class BrakeResult:
    host: str
    ok: bool
    free_gb: float | None
    reserved_gb: float
    reason: str


def parse_meminfo(text: str | None) -> Mem | None:
    """Mem from /proc/meminfo text; None if MemTotal or MemAvailable is missing or not an integer."""
    if not isinstance(text, str):
        return None
    found: dict[str, int] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if key in ("MemTotal", "MemAvailable"):
            parts = rest.split()
            if len(parts) != 2 or parts[1] != "kB" or not (parts[0].isascii() and parts[0].isdigit()):
                return None
            found[key] = int(parts[0])
    if "MemTotal" not in found or "MemAvailable" not in found:
        return None
    return Mem(total_kb=found["MemTotal"], available_kb=found["MemAvailable"])


def _path(state_dir: Path) -> Path:
    return Path(state_dir) / "markers" / "reserve.json"


def _parse_time(value) -> datetime | None:
    try:
        return datetime.strptime(value, TIME_FORMAT).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _live(values, now: datetime) -> list[str]:
    limit = timedelta(minutes=RESERVE_MINUTES)
    kept = []
    for v in values if isinstance(values, list) else []:
        t = _parse_time(v)
        if t is not None and timedelta(0) <= now - t < limit:
            kept.append(v)
    return kept


def load_reservations(state_dir: Path, now: datetime) -> dict[str, list[str]]:
    """Reservation times per host; expired or invalid entries are dropped."""
    data = events.load_json(_path(state_dir))
    return {host: _live(values, now) for host, values in data.items() if isinstance(host, str)}


def reserve(state_dir: Path, host: str, now: datetime) -> str:
    """Record a reservation on `host`; returns its entry (the time string), which release() takes back."""
    data = load_reservations(state_dir, now)
    entry = now.astimezone(timezone.utc).strftime(TIME_FORMAT)
    data.setdefault(host, []).append(entry)
    events.save_json(_path(state_dir), data)
    return entry


def release(state_dir: Path, host: str, now: datetime, entry: str | None = None) -> None:
    """Drop the reservation `entry` of `host` (the one a failed start made; the newest if `entry` is None).

    Takes start_lock itself (read-modify-write must not race with a start): never call it inside start_lock."""
    with start_lock(state_dir):
        data = load_reservations(state_dir, now)
        entries = sorted(data.get(host, []))
        if entry in entries:
            entries.remove(entry)
        elif entry is None and entries:
            entries.pop()
        data[host] = entries
        events.save_json(_path(state_dir), data)


def evaluate(cfg: ServerConfig, host: str, mem: Mem | None, reservations: dict, now: datetime) -> BrakeResult:
    if mem is None:
        return BrakeResult(host, False, None, 0.0, f"cannot read free memory of {host}")
    reserved = float(RESERVE_GB * len(_live(reservations.get(host), now)))
    free = mem.available_gb - reserved
    ok = free >= cfg.min_free_gb
    reason = "" if ok else f"host {host} has {free:.1f} GB available, min_free_gb is {cfg.min_free_gb}: not started"
    return BrakeResult(host, ok, free, reserved, reason)


@contextlib.contextmanager
def start_lock(state_dir: Path):
    """Serializes check-and-reserve across processes (blocking flock on markers/launch.lock)."""
    if fcntl is None:
        raise RuntimeError("starting strands needs a POSIX server (fcntl)")
    path = Path(state_dir) / "markers" / "launch.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def choose_host(cfg: ServerConfig, results: dict[str, BrakeResult]) -> str | None:
    """The passing host with the most free memory; on a tie the local one (cfg.name); None if none passes."""
    passing = [r for r in results.values() if r.ok and r.free_gb is not None]
    if not passing:
        return None
    return max(passing, key=lambda r: (r.free_gb, r.host == cfg.name)).host
