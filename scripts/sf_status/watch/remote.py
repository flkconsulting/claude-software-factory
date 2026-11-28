"""Software-Factory-Watcher: read one server's state over ssh, with fallback and cache.

Standard library only. The only remote commands are reads: `<remote> watch data`,
falling back to `<remote> attention` on servers that do not know `watch` yet.
"""
from __future__ import annotations

import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sf_status.watch.config import Server, WatchConfig


@dataclass(frozen=True)
class ServerState:
    name: str
    ok: bool
    format: str | None      # "watch" | "attention" | None (never fetched)
    data: dict | None       # watch.json shape
    fetched: str | None     # UTC ISO of the last good fetch
    error: str | None       # this round only


def _cache_path(cfg: WatchConfig, server: Server) -> Path:
    return cfg.state_dir / "servers" / f"{server.name}.json"


def _read_cache(path: Path) -> tuple[str | None, dict | None, str | None]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("data"), dict):
            return raw.get("format"), raw["data"], raw.get("fetched")
    except (OSError, ValueError):
        pass
    return None, None, None


def _write_cache(path: Path, fmt: str, data: dict, fetched: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"format": fmt, "data": data, "fetched": fetched},
                              sort_keys=True, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _argv(cfg: WatchConfig, server: Server, command: str) -> list[str]:
    return [cfg.ssh, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
            "-o", "ServerAliveInterval=15", "--", server.target,
            f"{server.remote} {command}"]


def _call(cfg: WatchConfig, server: Server, command: str, run):
    return run(_argv(cfg, server, command), capture_output=True, encoding="utf-8", errors="replace",
               timeout=cfg.ssh_timeout_seconds, stdin=subprocess.DEVNULL)


def _last_line(text: str | None, fallback: str) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return lines[-1] if lines else fallback


def fetch(server: Server, cfg: WatchConfig, now: datetime, run=subprocess.run) -> ServerState:
    path = _cache_path(cfg, server)
    fmt, data, error = "watch", None, None
    try:
        res = _call(cfg, server, "watch data", run)
        if res.returncode == 2 and "invalid choice" in (res.stderr or ""):
            fmt = "attention"
            res = _call(cfg, server, "attention", run)
        if res.returncode != 0:
            error = _last_line(res.stderr, f"Exit-Code {res.returncode}")
        else:
            parsed = json.loads(res.stdout)
            if fmt == "watch":
                if not isinstance(parsed, dict):
                    raise ValueError("watch data: kein Objekt")
                data = parsed
            else:
                if not isinstance(parsed, dict):
                    raise ValueError("attention: kein Objekt")
                data = {"format": 1, "generated": None, "strands": [], "local": [],
                        "attention": parsed}
    except subprocess.TimeoutExpired:
        error = f"Zeit\u00fcberschreitung nach {cfg.ssh_timeout_seconds} s"
    except (OSError, ValueError) as exc:
        error = str(exc) or type(exc).__name__
    if data is not None:
        fetched = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            _write_cache(path, fmt, data, fetched)
        except OSError:
            pass
        return ServerState(server.name, True, fmt, data, fetched, None)
    cfmt, cdata, cfetched = _read_cache(path)
    return ServerState(server.name, False, cfmt, cdata, cfetched, error)


def fetch_all(cfg: WatchConfig, now: datetime, run=subprocess.run) -> list[ServerState]:
    if not cfg.servers:
        return []
    with ThreadPoolExecutor(max_workers=len(cfg.servers)) as pool:
        futures = [pool.submit(fetch, s, cfg, now, run) for s in cfg.servers]
        states = []
        for server, f in zip(cfg.servers, futures):
            try:
                states.append(f.result())
            except Exception as exc:  # one server must never take the round down
                cfmt, cdata, cfetched = _read_cache(_cache_path(cfg, server))
                states.append(ServerState(server.name, False, cfmt, cdata, cfetched,
                                          str(exc) or type(exc).__name__))
        return states
