"""Software-Factory-Watcher: the PNGs of an image review, fetched over ssh and cached.

Standard library only. Reading an image is the one remote command that needs no click.
`fetch` and `prune` never raise.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from sf_status import events
from sf_status.review import MAX_BYTES, PNG_MAGIC
from sf_status.watch import remote
from sf_status.watch.config import WatchConfig

FETCH_TIMEOUT = 60
MAX_AGE_DAYS = 14
NOT_AVAILABLE = "Bild nicht verf\u00fcgbar"
_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _fail(message: str) -> dict:
    return {"ok": False, "message": message}


def _root(cfg: WatchConfig) -> Path:
    return cfg.state_dir / "reviews"


def _valid(path: Path) -> bool:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return False
        with path.open("rb") as f:
            return f.read(len(PNG_MAGIC)) == PNG_MAGIC
    except OSError:
        return False


def fetch(cfg: WatchConfig, item: dict, name: str, now: datetime, run=subprocess.run) -> dict:
    try:
        ref = item.get("ref") if isinstance(item, dict) else None
        ref = ref if isinstance(ref, dict) else {}
        server = next((s for s in cfg.servers if s.name == ref.get("server")), None)
        project, strand, rnd = ref.get("project"), ref.get("strand"), ref.get("round")
        if (item.get("kind") != "review" or server is None or name not in (ref.get("names") or [])
                or not events.IMAGE_NAME_RE.fullmatch(name)
                or not (isinstance(project, str) and _PART.fullmatch(project) and ".." not in project)
                or not events.valid_id(strand) or not (isinstance(rnd, int) and not isinstance(rnd, bool) and rnd >= 1)):
            return _fail(NOT_AVAILABLE)
        folder = _root(cfg) / server.name / project / strand / str(rnd)
        path = folder / name
        if _valid(path):
            return {"ok": True, "path": str(path)}
        command = (f"review image --project {shlex.quote(project)} --strand {shlex.quote(strand)} "
                   f"--round {rnd} --name {shlex.quote(name)}")
        try:
            res = run(remote._argv(cfg, server, command), capture_output=True, timeout=FETCH_TIMEOUT,
                      stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return _fail(f"Zeit\u00fcberschreitung nach {FETCH_TIMEOUT} s")
        except OSError as exc:
            return _fail(f"ssh nicht startbar: {exc}")
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="replace") if isinstance(res.stderr, bytes) else str(res.stderr or "")
            return _fail("Server: " + remote._last_line(err, f"Exit-Code {res.returncode}"))
        data = res.stdout if isinstance(res.stdout, bytes) else b""
        if len(data) > MAX_BYTES or not data.startswith(PNG_MAGIC):
            return _fail("Bild ist keine g\u00fcltige PNG-Datei")
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f"{name}.{os.getpid()}.tmp"
        tmp.write_bytes(data)
        os.replace(tmp, path)
        return {"ok": True, "path": str(path)}
    except Exception as exc:  # never raise to the app
        return _fail(f"Fehler: {exc}")


def _drop(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def _empty_dirs(path: Path, root: Path) -> None:
    while path != root and path.is_dir() and not any(path.iterdir()):
        path.rmdir()
        path = path.parent


def prune(cfg: WatchConfig, open_keys: set[str], now: datetime) -> None:
    """Remove round folders that are not open any more and files older than 14 days; never raises."""
    try:
        root = _root(cfg)
        if not root.is_dir():
            return
        limit = now.timestamp() - MAX_AGE_DAYS * 86400
        for rnd in sorted(root.glob("*/*/*/*")):
            srv, project, strand = rnd.parent.parent.parent.name, rnd.parent.parent.name, rnd.parent.name
            try:
                if f"{srv}/{project}/review/{strand}/{rnd.name}" not in open_keys:
                    _drop(rnd)
                else:
                    for f in rnd.iterdir():
                        if f.stat().st_mtime < limit:
                            _drop(f)
                _empty_dirs(rnd if rnd.exists() else rnd.parent, root)
            except OSError:
                continue
    except Exception:
        return
