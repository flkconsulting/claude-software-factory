"""Software-Factory-Watcher: which "yours" items and reminders are new since the last run.

Standard library only. The store holds exactly the current keys (pruned).
"""
from __future__ import annotations

import json
from pathlib import Path

from sf_status.render import _atomic


def _keys(snapshot: dict) -> list[str]:
    out: list[str] = []
    for p in snapshot.get("projects", []):
        out += [i["key"] for i in p.get("yours", [])]
    out += [i["key"] for i in snapshot.get("reminders", [])]
    return out


def _pending(snapshot: dict) -> set[str]:
    return {i["key"] for p in snapshot.get("projects", []) for g in ("running", "yours", "done", "info")
            for i in p.get(g, []) if i.get("pending")}


def _load(path: Path) -> set[str]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        keys = raw.get("keys") if isinstance(raw, dict) else None
        if isinstance(keys, list):
            return {k for k in keys if isinstance(k, str)}
    except (OSError, ValueError):
        pass
    return set()


def mark(snapshot: dict, path: Path, save: bool = True) -> dict:
    path = Path(path)
    current = _keys(snapshot)
    known = _load(path)
    out = dict(snapshot)
    pending = _pending(snapshot)
    out["new"] = [k for k in current if k not in known and k not in pending]
    if save:
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic(path, json.dumps({"keys": sorted(set(current))}, ensure_ascii=False))
    return out
