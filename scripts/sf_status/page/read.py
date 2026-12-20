"""Reading step of the phone page: fetch the page fields (read-only run) and record them as events.

Every recorded action goes through `cli.main` in-process, so the existing first-wins checks apply
(a second decision becomes an `ignored` event with source page). Page text is data: it is cleaned
and cut before it reaches argv, and a document counts only if the server's own item index knows it.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import cli, events
from ..projects import Project
from . import claude, target as target_mod
from .config import PageConfig, page_dir
from .write import FAIL_LIMIT, PAUSE, _num, _same, _save, load_state, notify

COLLECTIONS = ["questions", "tasks", "notices", "reviews", "approvals", "messages"]
HIT_MINUTES = 5
ANSWER_MAX = 3200  # "Einverstanden mit der Empfehlung zu Frage <id>: " + a recommendation of up to 3000 characters
REMARK_MAX = 1000
REJECT_MAX = 1000
MESSAGE_MAX = 1500
RETRY_NOTICE = 3  # tries until the notice; the action is tried on until RETRY_MAX
RETRY_MAX = 20
SAME_MESSAGE_MINUTES = 2
ANSWER_BYTES = 3500  # an answer may carry a whole recommendation; the rest of its event line stays well below 500 bytes
LINE_BYTES = 3000  # an event line may hold 4000 bytes in all; counted on the JSON-escaped text
NOTICE_TITLE = "Antworten von der Seite kommen nicht an"
REFUSED_TITLE = "Antwort von der Seite abgewiesen"
DELAYED_TITLE = "Antwort von der Seite wartet"
RETRY = -1
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


@dataclass
class Action:
    key: str
    argv: list[str]
    value: str
    sent_at: str = ""  # messages only


def clean_text(text: str, limit: int, max_bytes: int = LINE_BYTES) -> str:
    """No control characters (newline stays), no <<< or >>>, at most `limit` characters and `max_bytes` UTF-8 bytes
    once JSON-escaped (as in the event line)."""
    t = _CONTROL.sub("", text)
    while "<<<" in t or ">>>" in t:
        t = t.replace("<<<", "").replace(">>>", "")
    t = t[:limit]
    while len(json.dumps(t, ensure_ascii=False).encode("utf-8")) > max_bytes:
        t = t[:-1]
    return t.strip()


def _text(value, limit: int, max_bytes: int = LINE_BYTES) -> str:
    return clean_text(value, limit, max_bytes) if isinstance(value, str) else ""


def _positional(text: str) -> list[str]:
    return ["--", text] if text.startswith("-") else [text]


def _remarks(decision: dict) -> dict | None:
    raw = decision.get("images")
    images = {}
    if isinstance(raw, dict):
        for name in sorted(k for k in raw if isinstance(k, str) and events.IMAGE_NAME_RE.fullmatch(k)):
            images[name] = _text(raw[name], REMARK_MAX)
    general = _text(decision.get("general"), REMARK_MAX)
    if not (general or any(images.values())):
        return None
    return {"general": general, "images": images}


def _moment(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        m = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return m if m.tzinfo else m.replace(tzinfo=timezone.utc)


def is_stale(at, since) -> bool:
    """A page field older than the latest request (`since`, from the event files) belongs to an earlier request.
    A missing or unreadable time on either side is not stale (the template always writes one)."""
    a, s = _moment(at), _moment(since)
    return a is not None and s is not None and a < s


def _stamp(kind: str, fields: dict):
    if kind == "question":
        return fields.get("answered_at")
    if kind == "task":
        return fields.get("done_at")
    if kind == "approval" and isinstance(fields.get("decision"), dict):
        return fields["decision"].get("at")
    return None


def _action(path: str, kind: str, project: str, key: str, extra: dict, fields: dict) -> tuple[list[str], str] | None:
    """(argv, value) for one indexed document, or None when the page fields do not make a valid action."""
    src = ["--source", "page"]
    if is_stale(_stamp(kind, fields), extra.get("since")):
        return None
    if kind == "question":
        text = _text(fields.get("answer"), ANSWER_MAX, ANSWER_BYTES)
        if text:
            return ["answer", "--project", project, "--id", key, *src, *_positional(text)], text
    elif kind == "message":
        text = _text(fields.get("message"), MESSAGE_MAX)
        if text and _moment(fields.get("sent_at")) and fields["sent_at"] != extra.get("handled"):
            return ["note", "--project", project, "--strand", "page", "--to", "supervisor", *src, *_positional(text)], text
    elif kind == "task":
        if fields.get("done") is True and extra.get("strand"):
            return ["task", "--project", project, "--strand", extra["strand"], "--done", key, *src], "done"
    elif kind == "notice":
        if fields.get("dismissed") is True:
            return ["dismiss", "--project", project, f"--time={key}", f"--title={extra.get('title', '')}", *src], "dismissed"
    elif kind == "review" and isinstance(fields.get("decision"), dict):
        d = fields["decision"]
        rnd = d.get("round")
        if isinstance(rnd, bool) or rnd != extra.get("round") or d.get("status") not in events.REVIEW_STATUSES:
            return None
        argv = ["review", "decide", "--project", project, "--strand", key, "--round", str(rnd),
                "--status", d["status"], *src]
        value = {"round": rnd, "status": d["status"]}
        if d["status"] == "remarks":
            remarks = _remarks(d)
            if remarks is None:
                return None
            value["remarks"] = remarks
            argv += ["--remarks", json.dumps(remarks, ensure_ascii=False, sort_keys=True)]
        return argv, json.dumps(value, sort_keys=True, ensure_ascii=False)
    elif kind == "approval" and isinstance(fields.get("decision"), dict):
        d = fields["decision"]
        if d.get("value") == "approved":
            return ["approval", "decide", "--project", project, "--short", key, "--decision", "approved",
                    "--by", "human", *src], "approved"
        if d.get("value") == "rejected":
            text = _text(d.get("text"), REJECT_MAX)
            if text:
                return (["approval", "decide", "--project", project, "--short", key, "--decision", "rejected",
                         "--by", "human", *src, *_positional(text)], f"rejected|{text}")
    return None


def parse(entries: list, index: dict) -> tuple[list[Action], int]:
    """(actions, dropped). Dropped: entries that are not indexed or not valid; page fields only."""
    actions: list[Action] = []
    dropped = 0
    for entry in entries:
        path = entry.get("path") if isinstance(entry, dict) else None
        fields = entry.get("fields") if isinstance(entry, dict) else None
        if isinstance(path, str) and isinstance(fields, dict) and not fields.keys() & target_mod.PAGE_FIELDS:
            continue  # listed only for `open` (see heal)
        if not isinstance(path, str) or path not in index or not isinstance(fields, dict):
            dropped += 1
            continue
        kind, project, key, extra = index[path]
        made = _action(path, kind, project, key, extra,
                       {k: v for k, v in fields.items() if k in target_mod.PAGE_FIELDS})
        if made is None:
            dropped += 1
            continue
        argv, value = made
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
        if kind == "message":  # its own time is the key: `since` moves with every recorded note
            actions.append(Action(f"{path}|{fields['sent_at']}|{digest}", argv, value, fields["sent_at"]))
            continue
        actions.append(Action(f"{path}|{extra.get('since', '')}|{digest}", argv, value))
    return actions, dropped


def drop_invented(entries: list, st: dict) -> list:
    """Entries without the page fields the write model invented (see write._note_invented). An entry that differs
    from them was changed by the human since: it counts, and the quarantine ends."""
    tainted = st.get("tainted") if isinstance(st.get("tainted"), dict) else {}
    out = []
    for entry in entries:
        path = entry.get("path") if isinstance(entry, dict) else None
        fields = entry.get("fields") if isinstance(entry, dict) else None
        if not isinstance(path, str) or path not in tainted or not isinstance(fields, dict):
            out.append(entry)
            continue
        mine = {k: v for k, v in fields.items() if k in target_mod.PAGE_FIELDS}
        if all(k in tainted[path]["fields"] and _same(tainted[path]["fields"][k], v) for k, v in mine.items()):
            tainted[path]["confirmed"] = True
            out.append({**entry, "fields": {k: v for k, v in fields.items() if k not in target_mod.PAGE_FIELDS}})
        else:
            del tainted[path]
            out.append(entry)
    return out


def _repeated(st: dict, action: Action) -> bool:
    """The same message again because the read run miscopied its time by a little."""
    last = (st.get("mailbox") or {}).get(action.key.split("|")[0])
    if not isinstance(last, dict) or last.get("text") != action.key.rsplit("|", 1)[1]:
        return False
    a, b = _moment(last.get("sent_at")), _moment(action.sent_at)
    return a is not None and b is not None and abs(a - b) < timedelta(minutes=SAME_MESSAGE_MINUTES)


def _handled(st: dict, action: Action) -> None:
    """Remember the time of a taken message: the page frees its field when `handled` equals its own `sent_at`."""
    if action.sent_at:
        path, _, digest = action.key.split("|")
        st.setdefault("mailbox", {})[path] = {"sent_at": action.sent_at, "text": digest}


def heal(entries: list, st: dict) -> int:
    """Forget written documents whose `open` on the page differs from what was written, so the next write sends
    them again. The write tool can alter a value and still report success (08.12.: open false sent as true)."""
    written = st.get("written") if isinstance(st.get("written"), dict) else {}
    healed = 0
    for entry in entries:
        path = entry.get("path") if isinstance(entry, dict) else None
        fields = entry.get("fields") if isinstance(entry, dict) else None
        if not isinstance(fields, dict) or not isinstance(fields.get("open"), bool):
            continue
        old = written.get(path) if isinstance(path, str) else None
        if isinstance(old, dict) and isinstance(old.get("open"), bool) and old["open"] != fields["open"]:
            del written[path]
            healed += 1
    # an open document without `open` on the page is damaged (16.12.: a question got the fields of a strand)
    whole = {e["path"] for e in entries if isinstance(e, dict) and isinstance(e.get("path"), str)
             and isinstance(e.get("fields"), dict) and isinstance(e["fields"].get("open"), bool)}
    before = st.get("absent") if isinstance(st.get("absent"), list) else []
    absent = [p for p, d in written.items() if p.split("/", 1)[0] in COLLECTIONS and p not in whole
              and isinstance(d, dict) and d.get("open") is True]
    for path in [p for p in absent if p in before]:  # twice in a row: the read run may skip one by mistake
        absent.remove(path)
        del written[path]
        healed += 1
    st["absent"] = absent
    if healed:
        st.pop("written_hash", None)
    return healed


def due(cfg: PageConfig, state_dir: Path, now: datetime) -> bool:
    st = load_state(Path(state_dir), cfg.slug)[0]
    ts = now.timestamp()
    if ts < _num(st.get("read_pause_until")):
        return False
    wait = cfg.read_minutes * 60
    if ts - _num(st.get("last_hit")) < wait:
        wait = min(wait, HIT_MINUTES * 60)
    return ts - _num(st.get("last_read")) >= wait


def _fetch(cfg: PageConfig, state_dir: Path) -> tuple[list | None, str]:
    """(entries, reason). entries is None on any failure."""
    prompt = claude.build_prompt("read", cfg.slug, {"collections": COLLECTIONS})
    res = claude.invoke(prompt, mode="read", model=cfg.model, schema=claude.SCHEMA_READ, cwd=page_dir(state_dir))
    claude.save_limits(state_dir, res.limits)
    so = res.structured
    if so is None:
        return None, "no usable answer from claude"
    if res.denied:
        return None, f"{res.denied} tool call(s) denied"
    if so.get("result") != "ok":  # a failed db_list must not pass as "nothing new"
        return None, str(so.get("reason") or "result is not ok")
    if not isinstance(so.get("entries"), list):
        return None, "entries is not a list"
    return so["entries"], ""


def _name(action: Action) -> str:
    """Document name for a notice title: two notices of one run must differ, a notice is told by time and title."""
    return action.key.split("|")[0].split("/", 1)[-1][:60]


def _record(state_dir: Path, action: Action) -> int:
    """Exit code of the command; RETRY when it failed for a reason that can pass (exit 1 without "ignored")."""
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = cli.main(action.argv)
    except Exception as e:  # noqa: BLE001 - one bad action must not stop the others
        rc = 2
        err.write(f"{type(e).__name__}: {e}")
    claude.log_call(state_dir, "record", rc in (0, 1), f"{action.argv[0]} {action.key.split('|')[0]} rc={rc} "
                    f"{' '.join(err.getvalue().split())}"[:200], 0)
    return RETRY if rc == 1 and "; ignored" not in err.getvalue() else rc


def _fail(state_dir: Path, items: list[Project], st: dict, reason: str, now: datetime) -> str:
    fail = st.get("read_fail") if isinstance(st.get("read_fail"), dict) else {}
    n = int(_num(fail.get("n"))) + 1
    notified = bool(fail.get("notified"))
    if n >= FAIL_LIMIT or notified:
        st["read_pause_until"] = (now + PAUSE).timestamp()
        if not notified:
            notify(state_dir, items, NOTICE_TITLE,
                   f"Antworten von der Seite kommen nicht an ({n} Fehlversuche, danach eine Pruefung alle 30 Minuten): {reason}",
                   now)
            notified = True
    st["read_fail"] = {"n": n, "notified": notified}
    return f"page read: failed ({reason[:80]})"


def _read(cfg: PageConfig, state_dir: Path, items: list[Project], state, now: datetime, only_mark: bool) -> str:
    state_dir = Path(state_dir)
    st = load_state(state_dir, cfg.slug)[0]
    st["last_read"] = now.timestamp()
    entries, reason = _fetch(cfg, state_dir)
    if entries is None:
        claude.log_call(state_dir, "read", False, reason, 0)
        result = _fail(state_dir, items, st, reason, now)
        _save(state_dir, st)
        return result
    st.pop("read_fail", None)
    st.pop("read_pause_until", None)
    entries = drop_invented(entries, st)
    healed = heal(entries, st)
    index = target_mod.build(state_dir, items, state, now).index
    actions, dropped = parse(entries, index)
    seen = st["seen"] if isinstance(st.get("seen"), dict) else {}
    st["seen"] = seen
    only_mark = only_mark or bool(st.get("mute"))
    retry = st["retry"] if isinstance(st.get("retry"), dict) else {}
    waiting: dict[str, int] = {}
    recorded = 0
    for action in actions:
        if action.key in seen:
            continue
        if only_mark:
            seen[action.key] = "baseline"
            _handled(st, action)
            continue
        if action.sent_at and _repeated(st, action):
            seen[action.key] = "repeated"
            _handled(st, action)
            continue
        rc = _record(state_dir, action)
        if rc == RETRY:  # for example an approval while the wave plan has local changes: must not get lost
            tries = int(_num(retry.get(action.key))) + 1
            if tries == RETRY_NOTICE:
                notify(state_dir, items, f"{DELAYED_TITLE}: {_name(action)}",
                       f"{action.argv[0]} {action.key.split('|')[0]}: noch nicht uebernommen, sf-status versucht es "
                       "weiter (Grund in page/calls.jsonl).", now)
            if tries < RETRY_MAX:
                waiting[action.key] = tries
                continue
            rc = 2
        seen[action.key] = "rejected" if rc == 2 else "done"
        _handled(st, action)
        if rc == 2:  # the page already says "angekommen": say loudly that it was not taken
            notify(state_dir, items, f"{REFUSED_TITLE}: {_name(action)}",
                   f"{action.argv[0]} {action.key.split('|')[0]}: sf-status hat die Angabe abgewiesen; "
                   "bitte im Terminal oder im Watcher erneut senden (Grund in page/calls.jsonl).", now)
        recorded += 1
    st["retry"] = waiting
    st.pop("mute", None)
    if recorded:
        st["last_hit"] = now.timestamp()
    claude.log_call(state_dir, "read", True, f"{len(entries)} entries, {recorded} recorded, {dropped} dropped"
                    + (f", {healed} healed" if healed else ""), 0)
    _save(state_dir, st)
    if only_mark:
        return f"page read: {len(actions)} marked as seen"
    return f"page read: {recorded} recorded"


def run(cfg: PageConfig, state_dir: Path, items: list[Project], state, now: datetime) -> str:
    if not cfg.enabled or not due(cfg, state_dir, now):
        return ""
    return _read(cfg, state_dir, items, state, now, False)


def baseline(cfg: PageConfig, state_dir: Path, items: list[Project], state, now: datetime) -> str:
    """Mark everything on the page as seen without recording anything."""
    if not cfg.enabled:
        return ""
    return _read(cfg, state_dir, items, state, now, True)
