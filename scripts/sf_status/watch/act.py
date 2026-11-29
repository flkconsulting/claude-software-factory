"""Software-Factory-Watcher: the write actions of the buttons, sent to one server over ssh.

Standard library only. Exactly these remote command forms exist: answer, task --done, dismiss (train approval
and suspension are `answer`), review decide, approval decide and note. Every value is
shlex-quoted; the core never sets SF_SOURCE, so train answers count as the human's.
`run` never raises.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from sf_status import events, train
from sf_status.watch import model, remote
from sf_status.watch.config import WatchConfig
from sf_status.watch.remote import ServerState

ANSWER_MAX = 3000  # UTF-8 bytes: stays below the 4000-byte event limit
SUSPEND_TEXT = "Train suspended"
ACT_STRAND = "watcher"
REMARK_MAX = 1000
SOURCE = "--source watcher"
PENDING_MAX_AGE = 3600
STALE = "Eintrag nicht mehr aktuell, bitte aktualisieren"
NOT_POSSIBLE = "Aktion f\u00fcr diesen Eintrag nicht m\u00f6glich"
SUCCESS = "gesendet \u2013 erscheint beim n\u00e4chsten Serverlauf als erledigt"


class ActError(Exception):
    """The message is the German text shown to Frank."""


def _need_no_value(value: str | None) -> None:
    if value is not None:
        raise ActError(NOT_POSSIBLE)


def _free_text(value: str | None, what: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ActError(f"{what} ist leer")
    if len(text.encode("utf-8")) > ANSWER_MAX:
        raise ActError(f"{what} ist zu lang (h\u00f6chstens {ANSWER_MAX} Byte)")
    if "\x00" in text:
        raise ActError(f"{what} enth\u00e4lt ein ung\u00fcltiges Zeichen")
    return text


def _remarks_json(ref: dict, value: str | None) -> str:
    """The remarks the app sends ({"general": str, "images": {name: str}}), checked, as one JSON line."""
    try:
        raw = json.loads(value or "")
    except ValueError:
        raise ActError("Anmerkungen sind ung\u00fcltig") from None
    if not isinstance(raw, dict) or set(raw) - {"general", "images"}:
        raise ActError("Anmerkungen sind ung\u00fcltig")
    general, images = raw.get("general", ""), raw.get("images", {})
    if not isinstance(general, str) or not isinstance(images, dict):
        raise ActError("Anmerkungen sind ung\u00fcltig")
    names = ref.get("names") or []
    for name, text in images.items():
        if name not in names or not isinstance(text, str):
            raise ActError("Anmerkung zu einem unbekannten Bild")
    texts = [general, *images.values()]
    if any(len(t) > REMARK_MAX or "\x00" in t for t in texts):
        raise ActError(f"Eine Anmerkung ist zu lang (h\u00f6chstens {REMARK_MAX} Zeichen)")
    if not any(t.strip() for t in texts):
        raise ActError("Anmerkungen sind leer")
    return json.dumps({"general": general, "images": dict(sorted(images.items()))}, ensure_ascii=True)


def _text_for(item: dict, action: str, value: str | None) -> str | None:
    """Validate the value of an action; return the free text of answer/approve/suspend/reject/note, else None."""
    ref = item["ref"]
    if action == "answer":
        if train.QID_RE.match(str(ref.get("id"))):
            raise ActError(NOT_POSSIBLE)
        return _free_text(value, "Antwort")
    if action == "approve":
        cands = ref.get("candidates") or []
        if value not in cands or train.decide(value, cands) != ("approve", value):
            raise ActError(STALE)
        return value
    if action == "suspend":
        _need_no_value(value)
        if train.decide(SUSPEND_TEXT, ref.get("candidates") or []) != ("skip", None):
            raise ActError(NOT_POSSIBLE)
        return SUSPEND_TEXT
    if action == "reject":
        return _free_text(value, "Begr\u00fcndung")
    if action == "note":
        return _free_text(value, "Notiz")
    if action in ("done", "dismiss", "accept", "grant"):
        _need_no_value(value)
        return None
    if action == "remarks":
        return _remarks_json(ref, value)
    raise ActError(NOT_POSSIBLE)


def remote_command(item: dict, action: str, value: str | None, remote: str, person: str = "human") -> str:
    q = shlex.quote
    ref = item["ref"]
    text = _text_for(item, action, value)
    p = q(str(ref.get("project")))
    if action in ("answer", "approve", "suspend"):
        return f"{remote} answer --project {p} --id {q(str(ref.get('id')))} {SOURCE} -- {q(text)}"
    if action == "done":
        return (f"{remote} task --project {p} --strand {ACT_STRAND} --done {q(str(ref.get('id')))} "
                f"{SOURCE}")
    if action == "dismiss":
        return (f"{remote} dismiss --project {p} --time {q(str(ref.get('time')))} "
                f"--title {q(str(ref.get('title')))} --by watcher {SOURCE}")
    if action in ("accept", "remarks"):
        rnd, strand = ref.get("round"), ref.get("strand")
        if not (isinstance(rnd, int) and not isinstance(rnd, bool) and rnd >= 1 and events.valid_id(strand)):
            raise ActError(NOT_POSSIBLE)
        status = "accepted" if action == "accept" else "remarks"
        cmd = (f"{remote} review decide --project {p} --strand {q(strand)} --round {rnd} "
               f"--status {status} {SOURCE}")
        return cmd if text is None else f"{cmd} --remarks {q(text)}"
    if action in ("grant", "reject"):
        short = ref.get("short")
        if not (isinstance(short, str) and events.SHORT_RE.fullmatch(short)):
            raise ActError(NOT_POSSIBLE)
        decision = "approved" if action == "grant" else "rejected"
        cmd = (f"{remote} approval decide --project {p} --short {q(short)} --decision {decision} "
               f"--by {q(person)} {SOURCE}")
        return cmd if text is None else f"{cmd} -- {q(text)}"
    return f"{remote} note --project {p} --strand {ACT_STRAND} --to supervisor -- {q(text)}"


def _pending_path(cfg: WatchConfig) -> Path:
    return cfg.state_dir / "pending.json"


def load_pending(cfg: WatchConfig) -> dict[str, dict]:
    try:
        raw = json.loads(_pending_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict)}


def save_pending(cfg: WatchConfig, pending: dict[str, dict]) -> None:
    path = _pending_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(pending, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def save_pruned(cfg: WatchConfig, loaded: dict[str, dict], pruned: dict[str, dict]) -> dict[str, dict]:
    """Save `pruned`, keeping entries another process (an act) added since `loaded` was read."""
    fresh = load_pending(cfg)
    merged = dict(pruned)
    merged.update({k: v for k, v in fresh.items() if k not in loaded})
    save_pending(cfg, merged)
    return merged


def _parse(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def prune_pending(pending: dict[str, dict], snapshot_items_by_key: dict[str, dict],
                  servers: list[ServerState], now: datetime) -> dict:
    """Keep an entry only while its item exists, the server has not caught up and it is under an hour old."""
    generated = {}
    for s in servers:
        data = s.data if isinstance(s.data, dict) else {}
        generated[s.name] = _parse(data.get("generated"))
    out = {}
    for key, entry in pending.items():
        item = snapshot_items_by_key.get(key)
        at = _parse(entry.get("at"))
        if item is None or at is None or (now - at).total_seconds() > PENDING_MAX_AGE:
            continue
        gen = generated.get(item.get("source"))
        if gen is not None and gen >= at:
            continue
        out[key] = entry
    return out


def cached_states(cfg: WatchConfig) -> list[ServerState]:
    states = []
    for s in cfg.servers:
        fmt, data, fetched = remote._read_cache(remote._cache_path(cfg, s))
        states.append(ServerState(s.name, data is not None, fmt, data, fetched, None))
    return states


def items_by_key(snap: dict) -> dict[str, dict]:
    return {i["key"]: i for g in snap["projects"] for grp in ("running", "yours", "done", "info") for i in g[grp]}


def build_items(cfg: WatchConfig, servers: list[ServerState], now: datetime,
                pending: dict[str, dict] | None = None) -> dict[str, dict]:
    snap = model.build(cfg, servers, [], [], False, now, pending)
    return items_by_key(snap)


def _fail(message: str) -> dict:
    return {"ok": False, "message": message}


def run(cfg: WatchConfig, key: str, action: str, value: str | None, now: datetime,
        run=subprocess.run) -> dict:
    try:
        pending = load_pending(cfg)
        item = build_items(cfg, cached_states(cfg), now, pending).get(key)
        if item is None or not item.get("ref"):
            return _fail(STALE)
        if item.get("pending") or action not in item["actions"]:
            return _fail(NOT_POSSIBLE)
        server = next((s for s in cfg.servers if s.name == item["ref"].get("server")), None)
        if server is None:
            return _fail(STALE)
        command = remote_command(item, action, value, server.remote, cfg.person)
        argv = remote._argv(cfg, server, command[len(server.remote) + 1:])
        try:
            res = run(argv, capture_output=True, encoding="utf-8", errors="replace",
                      timeout=cfg.ssh_timeout_seconds, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return _fail(f"Zeit\u00fcberschreitung nach {cfg.ssh_timeout_seconds} s")
        except OSError as exc:
            return _fail(f"ssh nicht startbar: {exc}")
        if res.returncode != 0:
            return _fail("Server: " + remote._last_line(res.stderr, f"Exit-Code {res.returncode}"))
        if action != "note":  # a note can be repeated, nothing becomes "done" for it
            pending[key] = {"at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "action": action}
            try:
                save_pending(cfg, pending)
            except OSError:
                pass
        return {"ok": True, "message": SUCCESS}
    except ActError as exc:
        return _fail(str(exc))
    except Exception as exc:  # never raise to the app
        return _fail(f"Fehler: {exc}")
