"""Software-Factory-Watcher: the one snapshot dict the app and `sf-status watch show` render.

Standard library only, pure (no I/O). Server text is kept literally, only cut to
one line of at most 200 characters; escaping is the renderer's job (textContent).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sf_status.events import IMAGE_NAME_RE, SHORT_RE
from sf_status.render import _line
from sf_status.watch.config import WatchConfig
from sf_status.watch.remote import ServerState

FORMAT = 1
TEXT_MAX = 200
DONE_DAYS = 7
AGENT_NOTE = ("Termin-Mitteilungen kommen doppelt: der launchd-Agent software-factory.reminders "
              "l\u00e4uft noch (R\u00fcckbau siehe README, Abschnitt Reminders).")
CHAT_RUNNING = {"working": "Chat arbeitet", "idle": "Chat offen, wartet nicht"}
CHAT_YOURS = {"permission": "Chat wartet auf Freigabe", "question": "Chat wartet auf Antwort",
              "failed": "Chat abgebrochen"}
TRAIN_NO_CANDIDATES = "Zugfreigabe im Watcher braucht ein aktuelles sf-status auf dem Server"
COMMAND_LINE = re.compile(r"^git (tag|push)\b")
UNSAFE_COMMAND = re.compile(r"[;&|$`<>()\r\n]")
WAIT_LOCAL = re.compile(r"^local[ :]\s*(.+)$")


def _text(value) -> str:
    return _line("" if value is None else value, TEXT_MAX)


def _item(key, project, group, kind, title, detail, since, source) -> dict:
    return {"key": key, "project": project, "group": group, "kind": kind,
            "title": _text(title), "detail": _text(detail), "since": since, "source": source,
            "ref": {}, "actions": [], "commands": []}


def _commands(text) -> list[str]:
    """Lines of `text` that are a git tag/push command (a leading "$ " removed), in order, unique."""
    out: list[str] = []
    for raw in str(text or "").split("\n"):
        line = raw.strip()
        if line.startswith("$ "):
            line = line[2:].strip()
        if (COMMAND_LINE.match(line) and not UNSAFE_COMMAND.search(line)
                and not line.endswith("...") and line not in out):
            out.append(line)
    return out


def _by_id(value) -> dict:
    return {(d.get("project"), str(d.get("id"))): d for d in _dicts(value)}


def _parse(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _dicts(value) -> list[dict]:
    return [d for d in value if isinstance(d, dict)] if isinstance(value, list) else []


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _facts(s: dict) -> list[str]:
    """German one-liners for the strand fields a newer server sends; only present values."""
    out: list[str] = []
    for key, label in (("wave", "Welle"), ("order", "Reihenfolge"), ("model", "Modell")):
        v = s.get(key)
        if (_number(v) or (isinstance(v, str) and v.strip())):
            out.append(f"{label} {_text(v)}")
    topic = s.get("topic")
    if isinstance(topic, str) and topic.strip():
        out.append(f"Thema {_text(topic)}")
    host = s.get("host")
    if isinstance(host, str) and host.strip():
        out.append(f"Host {_text(host)}")
    if _number(s.get("progress")):
        out.append(f"{s['progress']} %")
    if _number(s.get("usd")):
        out.append(f"{s['usd']:.2f} USD")
    return out


def _strand_item(srv: str, s: dict, now: datetime) -> dict | None:
    it = _strand_base(srv, s, now)
    if it is not None:
        facts = _facts(s)
        if facts:
            it["facts"] = facts
    return it


def _strand_base(srv: str, s: dict, now: datetime) -> dict | None:
    p, name, state = s.get("project"), s.get("strand"), s.get("state")
    base = f"{srv}/{p}/strand/{name}/{state}"
    since = s.get("since")
    if state == "running" and s.get("stalled") is True:
        return _item(f"{srv}/{p}/strand/{name}/stalled", p, "yours", "strand", f"Strang {name} h\u00e4ngt",
                     s.get("text"), since, srv)
    if state == "running":
        return _item(base, p, "running", "strand", f"Strang {name}", s.get("text"), since, srv)
    if state == "waiting":
        return _item(base, p, "yours", "strand", f"Strang {name} wartet",
                     s.get("waiting_for") or s.get("text"), since, srv)
    if state == "blocked":
        return _item(base, p, "yours", "strand", f"Strang {name} blockiert",
                     s.get("waiting_for") or s.get("text"), since, srv)
    if state == "done":
        at = _parse(since)
        if at is not None and at >= now - timedelta(days=DONE_DAYS):
            return _item(base, p, "done", "strand", f"Strang {name} fertig", s.get("text"), since, srv)
    return None


NOTICE_LEVELS = {"approval": "Freigabe", "decision": "Entscheidung", "warning": "Warnung", "info": "Info"}


def _server_items(srv: str, st: ServerState, now: datetime) -> list[dict]:
    data = st.data if isinstance(st.data, dict) else {}
    out: list[dict | None] = []
    att = data.get("attention")
    att = att if isinstance(att, dict) else {}
    strands = _dicts(att.get("strands")) if st.format == "attention" else _dicts(data.get("strands"))
    open_local = {(loc.get("project"), str(loc.get("id"))) for loc in _dicts(data.get("local"))}
    for s in strands:
        m = WAIT_LOCAL.match(str(s.get("waiting_for") or "").strip())
        if s.get("state") == "waiting" and m and (s.get("project"), m.group(1).strip()) in open_local:
            continue
        out.append(_strand_item(srv, s, now))
    details = _by_id(data.get("questions"))
    train = _by_id(data.get("train"))
    for q in _dicts(att.get("questions")):
        qid, p = str(q.get("id")), q.get("project")
        is_train = qid.startswith("train-")
        title = f"Zugfreigabe: {_text(q.get('question'))}" if is_train else q.get("question")
        it = _item(f"{srv}/{p}/question/{qid}", p, "yours", "train" if is_train else "question",
                   title, "", None, srv)
        ref = {"server": srv, "project": p, "id": qid}
        if is_train:
            cands = train.get((p, qid), {}).get("candidates")
            cands = [c for c in cands if isinstance(c, str)] if isinstance(cands, list) else []
            it["candidates"] = cands
            bg = str(details.get((p, qid), {}).get("background") or "")
            if bg:
                it["background"] = bg
            ref["candidates"] = list(cands)
            if cands:
                it["actions"] = ["approve", "suspend"]
            else:
                it["detail"] = TRAIN_NO_CANDIDATES
        else:
            d = details.get((p, qid), {})
            it["background"] = str(d.get("background") or "")
            it["recommendation"] = str(d.get("recommendation") or "")
            it["commands"] = _commands(it["recommendation"])
            it["actions"] = ["answer"]
        it["ref"] = ref
        out.append(it)
    tdetails = _by_id(data.get("tasks"))
    for t in _dicts(att.get("tasks")):
        p = t.get("project")
        it = _item(f"{srv}/{p}/task/{t.get('id')}", p, "yours", "task", t.get("title"), "", None, srv)
        it["ref"] = {"server": srv, "project": p, "id": str(t.get("id"))}
        it["actions"] = ["done"]
        d = tdetails.get((p, str(t.get("id"))), {})
        it["commands"] = _commands(d.get("why"))
        if isinstance(d.get("priority"), str) and d["priority"]:
            it["priority"] = _text(d["priority"])
        link = d.get("link")
        if isinstance(link, str) and link.startswith("https://") and not any(c.isspace() for c in link):
            it["link"] = link
            it["link_text"] = _text(d.get("link_text"))
        out.append(it)
    for n in _dicts(att.get("notices")):
        p = n.get("project")
        it = _item(f"{srv}/{p}/notice/{n.get('time')}/{n.get('title')}", p, "yours", "notice",
                   n.get("title"), NOTICE_LEVELS.get(n.get("level"), ""), n.get("time"), srv)
        it["ref"] = {"server": srv, "project": p, "time": n.get("time"), "title": n.get("title")}
        it["actions"] = ["dismiss"]
        out.append(it)
    for b in _dicts(att.get("tickets")):
        p, nr = b.get("project"), b.get("nr")
        out.append(_item(f"{srv}/{p}/ticket/{nr}", p, "yours", "ticket", f"Kritischer Fehler {nr}", "",
                         None, srv))
    for loc in _dicts(data.get("local")):
        p = loc.get("project")
        commit = str(loc.get("commit") or "")[:7]
        out.append(_item(f"{srv}/{p}/local/{loc.get('id')}", p, "yours", "local",
                         f"Lokaler Schritt {loc.get('step')}", f"{loc.get('branch')} @ {commit}",
                         loc.get("since"), srv))
    out += _review_items(srv, data) + _approval_items(srv, data) + _supervisor_items(srv, data)
    out += _info_items(srv, data)
    return [i for i in out if i is not None]


def _review_items(srv: str, data: dict) -> list[dict]:
    out = []
    for r in _dicts(data.get("reviews")):
        p, strand, rnd = r.get("project"), r.get("strand"), r.get("round")
        if not (isinstance(rnd, int) and not isinstance(rnd, bool) and rnd >= 1 and isinstance(strand, str)):
            continue
        images = [{"name": i["name"], "caption": _text(i.get("caption"))} for i in _dicts(r.get("images"))
                  if isinstance(i.get("name"), str) and IMAGE_NAME_RE.fullmatch(i["name"])]
        it = _item(f"{srv}/{p}/review/{strand}/{rnd}", p, "yours", "review",
                   f"Abnahme {strand}: {_text(r.get('title'))}", "", r.get("since"), srv)
        it["images"] = images
        it["actions"] = ["accept", "remarks"]
        it["ref"] = {"server": srv, "project": p, "strand": strand, "round": rnd,
                     "names": [i["name"] for i in images]}
        out.append(it)
    return out


def _approval_items(srv: str, data: dict) -> list[dict]:
    out = []
    for a in _dicts(data.get("approvals")):
        p, short, strand = a.get("project"), a.get("short"), str(a.get("strand") or "")
        title = f"Freigabe {short}: {strand}" if strand else f"Freigabe {short}"
        why = a.get("why")
        if a.get("start_file"):  # approving would start nothing
            why = "\n".join(x for x in ("Startdatei fehlt noch, Freigabe danach.", _text(why)) if x)
        it = _item(f"{srv}/{p}/approval/{short}", p, "yours", "approval", title, why,
                   a.get("since") or None, srv)
        it["ref"] = {"server": srv, "project": p, "short": short}
        if isinstance(short, str) and SHORT_RE.fullmatch(short):
            it["actions"] = ["reject"] if a.get("start_file") else ["grant", "reject"]
        out.append(it)
    return out


def _latest_run(data: dict) -> dict | None:
    runs = [r for r in _dicts(data.get("runs")) if isinstance(r.get("start"), str)]
    return max(runs, key=lambda r: r["start"]) if runs else None


def _supervisor_items(srv: str, data: dict) -> list[dict]:
    run = _latest_run(data)
    detail = ""
    if run is not None:
        at = _parse(run["start"])
        hhmm = at.astimezone().strftime("%H:%M") if at is not None else ""
        detail = " \u00b7 ".join(x for x in (_text(run.get("result")), hhmm) if x)
    out = []
    for pr in _dicts(data.get("projects")):
        p = pr.get("project")
        if pr.get("supervisor") is not True or not isinstance(p, str):
            continue
        it = _item(f"{srv}/{p}/supervisor", p, "running", "supervisor", "Supervisor", detail,
                   run["start"] if run else None, srv)
        it["ref"] = {"server": srv, "project": p}
        it["actions"] = ["note"]
        out.append(it)
    return out


def _info_items(srv: str, data: dict) -> list[dict]:
    out = []
    for i in _dicts(data.get("info")):
        kind, p = i.get("kind"), i.get("project")
        if kind not in ("ignored", "nudge", "notice"):
            continue
        out.append(_item(f"{srv}/{p}/info/{i.get('time')}/{kind}/{i.get('strand') or ''}", p, "info",
                         kind, i.get("text"), "", i.get("time"), srv))
    return out


def _project_extras(data: dict) -> dict[str, dict]:
    """Per project the board lines and the cost a newer server sends."""
    out: dict[str, dict] = {}
    for b in _dicts(data.get("board")):
        tomorrow = b.get("tomorrow")
        out.setdefault(b.get("project"), {})["board"] = {
            "note": _text(b.get("note")) if b.get("note") else None,
            "quota": _text(b.get("quota")) if b.get("quota") else None,
            "tomorrow": [_text(x) for x in tomorrow if isinstance(x, str)] if isinstance(tomorrow, list) else []}
    for pr in _dicts(data.get("projects")):
        usd, budget = pr.get("usd_today"), pr.get("budget_usd_day")
        if _number(usd) or _number(budget):
            out.setdefault(pr.get("project"), {})["cost"] = {
                "usd_today": usd if _number(usd) else None,
                "budget_usd_day": budget if _number(budget) else None}
    return out


def _chat_project(cfg: WatchConfig, chat: dict) -> str:
    cwd = chat.get("cwd")
    if isinstance(cwd, str) and cwd:
        for p in cfg.projects:
            if p.clone is not None:
                try:
                    Path(cwd).relative_to(p.clone)
                except ValueError:
                    continue
                return p.name
    return str(chat.get("project"))


def _chat_item(project: str, c: dict) -> dict | None:
    sid, state = c.get("session_id"), c.get("state")
    key = f"local/chat/{sid}/{state}"
    if state in CHAT_RUNNING:
        return _item(key, project, "running", "chat", CHAT_RUNNING[state], "", c.get("since"), "local")
    if state in CHAT_YOURS:
        return _item(key, project, "yours", "chat", CHAT_YOURS[state], "", c.get("since"), "local")
    return None


def _server_view(st: ServerState, interval: int, now: datetime) -> dict:
    at = _parse(st.fetched)
    age = int((now - at).total_seconds()) if at is not None else None
    stale = (not st.ok) or st.fetched is None or age is None or age > 2 * interval
    view = {"name": st.name, "ok": st.ok, "format": st.format, "fetched": st.fetched,
            "age_seconds": age, "stale": stale, "error": st.error}
    cost = st.data.get("cost") if isinstance(st.data, dict) else None
    if isinstance(cost, dict) and _number(cost.get("usd_today")):
        view["cost"] = {"usd_today": cost["usd_today"],
                        "opus_usd": cost["opus_usd"] if _number(cost.get("opus_usd")) else 0}
    return view


def build(cfg: WatchConfig, servers: list[ServerState], chats: list[dict], reminders: list[dict],
          agent_installed: bool, now: datetime, pending: dict[str, dict] | None = None) -> dict:
    pending = pending or {}
    groups: dict[str, dict] = {p.name: {"name": p.name, "running": [], "yours": [], "done": [], "info": []}
                               for p in cfg.projects}

    def add(it: dict) -> None:
        if it["key"] in pending:
            it["pending"] = True
            it["actions"] = []
        g = groups.setdefault(it["project"], {"name": it["project"], "running": [], "yours": [], "done": [], "info": []})
        g[it["group"]].append(it)

    by_server = {s.name: s for s in servers}
    for srv_name, st in by_server.items():
        mine = {p.name for p in cfg.projects if p.server == srv_name}
        for it in _server_items(srv_name, st, now):
            if it["project"] in mine:
                add(it)
        for name, extra in _project_extras(st.data if isinstance(st.data, dict) else {}).items():
            if name in mine and name in groups:
                groups[name].update(extra)
    for c in chats:
        project = _chat_project(cfg, c)
        it = _chat_item(project, c)
        if it is not None:
            add(it)

    rem = []
    for r in reminders:
        when, p = r.get("when"), r.get("project")
        rem.append(_item(f"reminder/{when}/{p}/{r.get('text')}", p, "reminder", "reminder",
                         r.get("text"), f"{when} \u00b7 {p}", when, "local"))

    projects = sorted(groups.values(), key=lambda g: (-len(g["yours"]), g["name"]))
    problems = list(cfg.problems)
    for s in cfg.servers:
        if not any(p.server == s.name for p in cfg.projects):
            problems.append(f"Server {s.name}: kein Projekt eingetragen")
    return {
        "format": FORMAT, "generated": now.isoformat(), "interval_seconds": cfg.interval_seconds,
        "ssh_timeout_seconds": cfg.ssh_timeout_seconds, "projects": projects, "reminders": rem,
        "servers": [_server_view(s, cfg.interval_seconds, now) for s in servers],
        "counts": {"yours": sum(1 for g in projects for i in g["yours"] if not i.get("pending")),
                   "reminders": len(rem)},
        "problems": problems, "notes": [AGENT_NOTE] if agent_installed else [], "new": [],
    }
