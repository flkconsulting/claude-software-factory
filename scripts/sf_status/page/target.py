"""Deterministic target state of the phone page: documents, hash, delta, write ops and the server's item index.

Pure data, no `claude` calls. The event files stay the source of truth; the page only mirrors them.
"""
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import approvals as approvals_mod, collect, events, render, review as review_mod
from ..projects import Project

PAGE_FIELDS = frozenset({"answer", "answered_at", "done", "done_at", "dismissed", "dismissed_at", "decision", "message", "sent_at"})
CLOSED_HOURS = 24  # closed items and finished strands stay on the page this long
TOMORROW_HOURS = 20
INFO_MAX = 30
WAITING_DAYS = 7  # an approved row that has not started stays on the page this long
THREAD_MAX = 5
THREAD_HOURS = 72
MESSAGE_LINE_MAX = 300
MESSAGE_SHOWN_MAX = 600
REPLY_SHOWN_MAX = 1500
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
NOTICE_TIME = "%Y%m%d-%H%M%S"
BOARD_STATE = "board/state"
MACHINES = "board/machines"
NOTICES = "notices/"
# deleted once they leave the target; the read run also takes closed ones, so they must not stay for ever
DELETABLE = (NOTICES, "questions/", "tasks/", "approvals/", "reviews/", "messages/", MACHINES)  # MACHINES: removed when the strand view is off


@dataclass
class Target:
    docs: dict[str, dict] = field(default_factory=dict)  # hashed content
    volatile: dict[str, dict] = field(default_factory=dict)  # written, never hashed
    index: dict[str, tuple] = field(default_factory=dict)  # path -> (kind, project, key, extra)
    hash: str = ""
    trigger: str = ""  # coarse change of the machines document (see machine_trigger); empty without data


def hash_of(docs: dict) -> str:
    return hashlib.sha256(json.dumps(docs, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _half(value) -> float | None:
    return round(value * 2) / 2 if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def machine_trigger(machines: dict | None) -> str:
    """Hash of the coarse parts of the machines data: hosts, strands, states, tools, helper count and memory in
    half GB. Lane, times, context, cost, CPU and subscription are left out, they change on every run."""
    if not machines:
        return ""
    hosts = []
    for h in machines.get("hosts") or []:
        strands = []
        for r in h.get("strands") or []:
            act = r.get("activity")
            tool = act.get("tool") if isinstance(act, dict) else None
            helpers = r.get("helpers")
            strands.append([r.get("project"), r.get("strand"), r.get("state"), tool, _half(r.get("rss_gb")),
                            len(helpers) if isinstance(helpers, list) else 0])
        hosts.append([h.get("name"), _half(h.get("mem_used_gb")), strands])
    return hash_of({"hosts": hosts})


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(TIME_FORMAT)


def _notice_path(e: dict) -> str:
    time = str(e.get("time", ""))
    try:
        stamp = datetime.strptime(time, TIME_FORMAT).strftime(NOTICE_TIME)
    except ValueError:
        stamp = "00000000-000000"
    raw = f"{e.get('project', '')}|{time}|{e.get('title', '')}"
    return f"notices/{stamp}-{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:6]}"


def _strands(data: dict, cutoff: str, t: Target) -> None:
    for item in data["strands"]:
        if item["state"] == "done" and item["since"] < cutoff:
            continue
        path = f"strands/{item['project']}-{item['strand']}"
        waiting = [w.strip() for w in str(item["waiting_for"]).split(",") if w.strip()]
        t.docs[path] = {"project": item["project"], "strand": item["strand"], "state": item["state"],
                        "stalled": item["stalled"], "text": item["text"], "topic": item["topic"],
                        "wave": item["wave"], "order": item["order"], "branch": item["branch"],
                        "model": item["model"], "progress": item["progress"], "waiting_for": waiting,
                        "updated": item["since"], "host": item["host"], "unreachable": item["unreachable"]}
        t.volatile[path] = {"usd": item["usd"]}


def _questions(p: Project, evs: list[dict], cutoff: str, t: Target) -> None:
    asked: dict[str, dict] = {}
    closed: dict[str, dict] = {}
    for e in evs:
        if e.get("kind") == "question" and isinstance(e.get("id"), str):
            asked[e["id"]] = e
            closed.pop(e["id"], None)
        elif e.get("kind") == "answer" and e.get("question_id") in asked:
            q = asked.pop(e["question_id"])
            if str(e.get("time", "")) >= cutoff:
                closed[q["id"]] = q
    for is_open, group in ((True, asked), (False, closed)):
        for qid, q in group.items():
            path = f"questions/{p.name}-{qid}"
            t.docs[path] = {"project": p.name, "strand": q.get("strand", ""), "id": qid,
                            "question": render._line(q.get("question"), render.QUESTION_MAX),
                            "background": render._long(q.get("background"), render.QUESTION_LINE_MAX, render.QUESTION_LONG_MAX),
                            "recommendation": render._long(q.get("recommendation"), render.QUESTION_LINE_MAX,
                                                           render.QUESTION_LONG_MAX), "open": is_open,
                            "since": str(q.get("time", ""))}
            t.index[path] = ("question", p.name, qid, {"since": str(q.get("time", ""))})


def _tasks(p: Project, evs: list[dict], cutoff: str, t: Target) -> None:
    open_: dict[str, dict] = {}
    closed: dict[str, dict] = {}
    for e in evs:
        if e.get("kind") == "task" and isinstance(e.get("id"), str):
            open_[e["id"]] = e
            closed.pop(e["id"], None)
        elif e.get("kind") == "task_done" and e.get("id") in open_:
            task = open_.pop(e["id"])
            if str(e.get("time", "")) >= cutoff:
                closed[task["id"]] = task
    for is_open, group in ((True, open_), (False, closed)):
        for tid, task in group.items():
            path = f"tasks/{p.name}-{tid}"
            t.docs[path] = {"project": p.name, "strand": task.get("strand", ""), "id": tid,
                            "title": render._line(task.get("title"), render.WATCH_TEXT_MAX),
                            "why": render._long(task.get("why")), "priority": task.get("priority") or "normal",
                            "link": task.get("link") or "",
                            "link_text": render._line(task.get("link_text") or "", render.WATCH_TEXT_MAX),
                            "created": task.get("time", ""), "open": is_open, "since": str(task.get("time", ""))}
            t.index[path] = ("task", p.name, tid, {"strand": str(task.get("strand", "")),
                                                   "since": str(task.get("time", ""))})


def _reviews(p: Project, evs: list[dict], cutoff: str, assets: dict, t: Target) -> None:
    latest: dict[str, dict] = {}
    decided: dict[tuple, str] = {}
    for e in evs:
        if e.get("kind") == "review_request" and isinstance(e.get("strand"), str):
            latest[e["strand"]] = e
        elif e.get("kind") == "review":
            decided[(e.get("strand"), e.get("round"))] = str(e.get("time", ""))
    for strand, req in latest.items():
        at = decided.get((strand, req.get("round")))
        if at is not None and at < cutoff:
            continue
        path = f"reviews/{p.name}-{strand}"
        t.docs[path] = {"project": p.name, "strand": strand, "round": req["round"],
                        "title": render._line(req.get("title"), render.WATCH_TEXT_MAX),
                        "images": [{"name": i["name"], "caption": render._line(i["caption"], render.WATCH_TEXT_MAX),
                                    "asset_id": assets.get(i.get("sha256"), "")} for i in req["images"]],
                        "open": at is None}
        t.index[path] = ("review", p.name, strand, {"round": req["round"]})


def _approvals(p: Project, evs: list[dict], cutoff: str, t: Target, state_dir: Path, now: datetime,
               supervisor_on: bool) -> None:
    open_ = {a["short"]: a for a in approvals_mod.open_approvals(p, evs, state_dir)}
    for short, a in open_.items():
        path = f"approvals/{p.name}-{short}"
        t.docs[path] = {"project": p.name, "short": short, "strand": a["strand"],
                        "text": render._long(a["why"]), "open": True, "since": str(a["since"]),
                        "ready": not a["start_file"], "supervised": p.supervisor and supervisor_on}
        t.index[path] = ("approval", p.name, short, {"since": str(a["since"])})
    requests: dict[str, dict] = {}
    decisions: dict[str, dict] = {}
    for e in evs:
        if e.get("kind") == "approval_request" and isinstance(e.get("short"), str):
            requests[e["short"]] = e
        elif e.get("kind") == "approval" and isinstance(e.get("short"), str):
            decisions[e["short"]] = e
    for short, d in decisions.items():
        if short in open_:
            continue
        since = str(d.get("time", ""))
        if since < _iso(now - timedelta(days=WAITING_DAYS)):
            continue
        result = approvals_mod.outcome(state_dir, p, evs, d, now, supervisor_on)
        if since < cutoff and result["result"] != "waiting":
            continue
        req = requests.get(short, {})
        path = f"approvals/{p.name}-{short}"
        t.docs[path] = {"project": p.name, "short": short, "strand": req.get("strand", ""),
                        "text": render._long(req.get("text", "")), "open": False, "since": str(req.get("time", "")),
                        "result": result["result"], "reason": result["reason"],
                        "detail": render._line(result["detail"], render.WATCH_TEXT_MAX), "decided": since}
        t.index[path] = ("approval", p.name, short, {"since": str(req.get("time", ""))})


def _messages(p: Project, evs: list[dict], now: datetime, t: Target, mailbox: dict) -> None:
    """One mailbox per supervised project: the page writes `message` and `sent_at`; `handled` (the
    `sent_at` the server took last) frees the field again, `thread` shows the latest notes to the supervisor with their replies."""
    if not p.supervisor:
        return
    cutoff = _iso(now - timedelta(hours=THREAD_HOURS))
    replies = {e["note_id"]: e for e in evs if e.get("kind") == "reply" and isinstance(e.get("note_id"), str)}
    notes = [e for e in evs if e.get("kind") == "note" and e.get("to") == "supervisor"]
    thread = []
    for e in [n for n in notes if str(n.get("time", "")) >= cutoff][-THREAD_MAX:]:
        r = replies.get(e.get("id"), {})
        thread.append({"id": str(e.get("id", "")), "time": str(e.get("time", "")),
                       "text": render._long(e.get("text"), MESSAGE_LINE_MAX, MESSAGE_SHOWN_MAX),
                       "reply": render._long(r.get("text", ""), MESSAGE_LINE_MAX, REPLY_SHOWN_MAX),
                       "reply_time": str(r.get("time", ""))})
    path = f"messages/{p.name}"
    last = mailbox.get(path)
    handled = str(last.get("sent_at", "")) if isinstance(last, dict) else ""
    t.docs[path] = {"project": p.name, "open": True, "handled": handled, "thread": thread}
    t.index[path] = ("message", p.name, p.name, {"handled": handled})


def _board(all_events: list[dict], data: dict, now: datetime, t: Target) -> None:
    note = quota = tomorrow = None
    for e in all_events:  # board order: the last one wins
        kind = e.get("kind")
        if kind == "note" and "to" not in e:
            note = e
        elif kind == "quota":
            quota = e
        elif kind == "tomorrow":
            tomorrow = e
    if tomorrow is not None and str(tomorrow.get("time", "")) >= _iso(now - timedelta(hours=TOMORROW_HOURS)):
        lines = [render._line(x, events.TOMORROW_LINE_MAX) for x in tomorrow.get("lines", []) if isinstance(x, str)]
        t.docs["board/tomorrow"] = {"time": tomorrow["time"], "lines": lines[: events.TOMORROW_LINES]}
    t.docs[BOARD_STATE] = {
        "note": render._line(note.get("text"), render.WATCH_TEXT_MAX) if note else "",
        "quota": render._line(quota.get("text"), render.WATCH_TEXT_MAX) if quota else "",
        "runs": data["runs"],
        "events": [{"time": i.get("time"), "text": render._line(i.get("text"), render.WATCH_TEXT_MAX)}
                   for i in data["info"][:INFO_MAX]],
        "hosts": [{k: h.get(k) for k in ("name", "role", "brake", "strands", "min_free_gb", "slots", "max_strands")} for h in data["hosts"]],
    }
    # free memory and helper counts change every run: written with the next change or heartbeat, never hashed
    t.volatile[BOARD_STATE] = {"updated": _iso(now), "hosts": data["hosts"],
                               "helpers": {f"{s['project']}-{s['strand']}": s["helpers"]
                                           for s in data["strands"] if s.get("helpers") is None or s["helpers"] > 0}}
    if "cost" in data:
        t.volatile[BOARD_STATE]["cost"] = data["cost"]


def build(state_dir: Path, items: list[Project], state, now: datetime) -> Target:
    t = Target()
    now = now.astimezone(timezone.utc)
    cutoff = _iso(now - timedelta(hours=CLOSED_HOURS))
    stored = events.load_json(Path(state_dir) / "page" / "state.json")
    mailbox = stored.get("mailbox") if isinstance(stored.get("mailbox"), dict) else {}
    assets = stored.get("assets")
    assets = assets if isinstance(assets, dict) else {}
    all_events: list[dict] = []
    for p in items:
        evs = collect.sort_events(events.read(Path(state_dir), p.name)[0])
        all_events.extend(evs)
        _questions(p, evs, cutoff, t)
        _tasks(p, evs, cutoff, t)
        _reviews(p, evs, cutoff, assets, t)
        _approvals(p, evs, cutoff, t, Path(state_dir), now, getattr(state, "supervisor_on", True))
        _messages(p, evs, now, t, mailbox)
    all_events = collect.sort_events(all_events)
    data = render.watch_data(state, now, None, items)  # same numbers as the Watcher
    _strands(data, cutoff, t)
    for e in collect.shown_notices(all_events, collect.cutoff_iso(now.timestamp())):
        path = _notice_path(e)
        t.docs[path] = {"project": e.get("project", ""), "strand": e.get("strand", ""), "time": e.get("time", ""),
                        "level": e.get("level", ""), "title": render._line(e.get("title"), render.WATCH_TEXT_MAX),
                        "text": render._long(e.get("text"))}
        t.index[path] = ("notice", e.get("project", ""), str(e.get("time", "")), {"title": str(e.get("title", ""))})
    _board(all_events, data, now, t)
    machines = getattr(state, "machines", None)
    if machines:  # constant document in the hash; the data is written but never hashed
        t.docs[MACHINES] = {"v": 1}
        t.volatile[MACHINES] = machines
        t.trigger = machine_trigger(machines)
    t.hash = hash_of(t.docs)
    return t


def _with_volatile(new: Target, path: str) -> dict:
    return {**new.docs[path], **new.volatile.get(path, {})}


def delta(new: Target, written: dict | None, only_heartbeat: bool) -> tuple[dict[str, dict], list[str]]:
    """(documents to merge, paths to delete). Heartbeat: board/state and board/machines only.
    A written notice, question, task, approval or review that left the target is deleted (closed items leave
    24 h after closing); strands and board documents are never deleted."""
    if only_heartbeat:
        return {p: _with_volatile(new, p) for p in (BOARD_STATE, MACHINES) if p in new.docs}, []
    written = written or {}
    to_set = {p: _with_volatile(new, p) for p in sorted(new.docs) if p in (BOARD_STATE, MACHINES) or new.docs[p] != written.get(p)}
    to_delete = sorted(p for p in written if p.startswith(DELETABLE) and p not in new.docs)
    return to_set, to_delete


def ops(to_set: dict, to_delete: list, written: dict | None) -> list[dict]:
    """Write operations: merge per document, delete per deletable path. Never page fields; `open` only when new or
    changed."""
    written = written or {}
    out = []
    for path in sorted(to_set):
        data = {k: v for k, v in to_set[path].items() if k not in PAGE_FIELDS}
        old = written.get(path)
        if old is not None and "open" in data and old.get("open") == data["open"]:
            del data["open"]
        out.append({"op": "merge", "path": path, "data": data})
    out.extend({"op": "delete", "path": p} for p in to_delete if p.startswith(DELETABLE))
    return out
