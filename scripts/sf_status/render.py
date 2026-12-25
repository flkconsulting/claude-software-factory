"""Deterministic STATUS.md and status.html from a collected State.

render_* are pure (state, now). Free text is stripped of control characters, shortened in
tables and escaped in HTML. The supervisor triggers travel in State.triggers; write() fills
that field from supervisor/triggers.json when the file exists. attention() is the part of
"Needs you" a watcher compares: stable fields only, written as attention.json.
"""
import dataclasses
import html
import json
import os
import re
import shlex
from datetime import datetime
from pathlib import Path

from . import events
from .collect import State
from .projects import Project

CELL_MAX = 200
TEXT_MAX = 1000
UNKNOWN = "unknown"
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
CTRL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
WS = re.compile(r"\s+")
USAGE_NOTE = "list-price equivalent, not an invoice"

CSS = ("body{font-family:sans-serif;margin:2em;max-width:70em}table{border-collapse:collapse}"
       "td,th{border:1px solid #999;padding:.2em .5em;text-align:left;vertical-align:top}"
       "pre{background:#eee;padding:.4em}h2{margin-top:1.5em}")

HOST_CSS = (".hosts{display:grid;gap:.8rem;margin:.6rem 0 1.2rem;grid-template-columns:repeat(auto-fit,minmax(18rem,1fr))}"
            ".g{background:#16212b;color:#eef3f6;border-radius:18px;padding:.9rem 1rem 1rem}"
            ".g.off{background:#2a2226;outline:2px dashed #d98a85;outline-offset:-6px}"
            ".gt{display:flex;justify-content:space-between;align-items:baseline}.gt b{font-size:1.05rem}"
            ".big{font-size:2.6rem;font-weight:300;letter-spacing:-.03em;line-height:1.1;margin:.2rem 0 0;"
            "font-variant-numeric:tabular-nums}.big span{font-size:1rem;color:#a9b8c3;letter-spacing:0}"
            ".bar{position:relative;height:22px;background:#2b3b48;border-radius:11px;margin:.7rem 0 .3rem}"
            ".bar i{position:absolute;left:0;top:0;bottom:0;border-radius:11px;background:#5fc08a}"
            ".bar.low i{background:#f0a23a}"
            ".bar.stale i{background:repeating-linear-gradient(45deg,#6c7a85 0 6px,#4a5762 6px 12px)}"
            ".bar u{position:absolute;top:-6px;bottom:-6px;width:3px;background:#fff;border-radius:2px}"
            ".bar em{position:absolute;top:30px;font-style:normal;font-size:.75rem;color:#cfdae2;"
            "transform:translateX(-50%);white-space:nowrap}"
            ".ax{display:flex;justify-content:space-between;font-size:.75rem;color:#a9b8c3;margin-top:1.4rem}"
            ".gn{margin:.7rem 0 0;font-size:.88rem;color:#d7e1e8}.gn.bad{color:#ffc9c5}")
BRAKE_NOTE = {"ok": "memory ok", "low": "below the limit: no starts, waiting",
              "unknown": "free memory unknown", "unreachable": "workbench unreachable"}


def _clean(value) -> str:
    """Printable text: ANSI and control characters removed, newlines kept."""
    if value is None:
        return ""
    text = ANSI.sub("", str(value)).replace("\r\n", "\n").replace("\r", "\n")
    return CTRL.sub("", text)


def _line(value, limit: int = TEXT_MAX) -> str:
    text = WS.sub(" ", _clean(value)).strip()
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _cell(value) -> str:
    return _line(value, CELL_MAX)


def _get(d, key, default=UNKNOWN):
    if isinstance(d, dict):
        v = d.get(key)
        if v not in (None, ""):
            return v
    return default


def _percent(value) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:.0%}"
    return UNKNOWN


def _dicts(items) -> list[dict]:
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


# Block model: ("p", text) ("li", text) ("code", text) ("table", headers, rows)
def _needs_you(state: State) -> list:
    b: list = []
    qs = _dicts(state.questions)
    b.append(("h3", f"Open questions ({len(qs)})"))
    if not qs:
        b.append(("p", "None."))
    for q in qs:
        raw_project, raw_id = q.get("project"), q.get("id")
        project, qid = _line(raw_project if raw_project is not None else "?", 80), _line(raw_id if raw_id is not None else "?", 80)
        b.append(("li", f"{project} / {qid}: {_line(_get(q, 'question'))}"))
        b.append(("p", f"Background: {_line(_get(q, 'background'))}"))
        b.append(("p", f"Recommendation: {_line(_get(q, 'recommendation'))}"))
        if events.valid_id(raw_project) and events.valid_id(raw_id):
            b.append(("code", f'sf-status answer --project {shlex.quote(raw_project)} --id {shlex.quote(raw_id)} "..."'))
        else:
            b.append(("p", "id invalid, no answer line."))
    ts = _dicts(state.tasks)
    b.append(("h3", f"Open tasks ({len(ts)})"))
    if not ts:
        b.append(("p", "None."))
    for t in ts:
        b.append(("li", f"{_line(_get(t, 'project', '?'), 80)} / {_line(_get(t, 'id', '?'), 80)}: "
                        f"{_line(_get(t, 'title'))} (why: {_line(_get(t, 'why'))})"))
    ns = _dicts(state.notices)
    b.append(("h3", f"Notices ({len(ns)})"))
    if not ns:
        b.append(("p", "None."))
    for n in ns:
        b.append(("li", f"[{_line(_get(n, 'level'), 20)}] {_line(_get(n, 'title'))}: {_line(_get(n, 'text'))}"))
        raw_project, raw_time, raw_title = n.get("project"), n.get("time"), n.get("title")
        if events.valid_id(raw_project) and isinstance(raw_time, str) and raw_time and isinstance(raw_title, str) and raw_title:
            b.append(("code", f"sf-status dismiss --project {shlex.quote(raw_project)} "
                              f"--time {shlex.quote(raw_time)} --title {shlex.quote(raw_title)}"))
    return b


def _num(value) -> str:
    return _cell(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else UNKNOWN


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _slots(h: dict) -> str:
    """Strand slots as "n/m"; "?/m" when the host's sessions are unknown; the old strand count without a capacity."""
    m = h.get("max_strands")
    if not _is_int(m):
        return _num(h.get("strands"))
    n = h.get("slots")
    return f"{n if _is_int(n) else '?'}/{m}"


def _hosts(state: State) -> list:
    rows = [[_cell(_get(h, "name")), _num(h.get("free_gb")), _num(h.get("total_gb")), _num(h.get("min_free_gb")),
             _cell(_get(h, "brake")), _slots(h)] for h in _dicts(state.hosts)]
    return [("cards", _dicts(state.hosts)), ("table", ["host", "free GB", "total GB", "min", "brake", "slots"], rows)]


def _strands(state: State) -> list:
    rows = []
    with_host = bool(state.hosts)
    main = _cell(_get(_dicts(state.hosts)[0], "name", "")) if with_host and _dicts(state.hosts) else ""
    for key in sorted(state.strands):
        v = state.strands[key]
        row = [_cell(v.project), _cell(v.strand)]
        if with_host:
            row.append(_cell(v.host or main) + (" (workbench unreachable)" if v.unreachable else ""))
        rows.append(row + [_cell(v.state), _cell(v.since), _cell(v.branch or ""), _cell(v.text)])
    if not rows:
        return [("p", "None.")]
    heads = ["project", "strand"] + (["host"] if with_host else []) + ["state", "since", "branch", "last message"]
    return [("table", heads, rows)]


def _local(state: State) -> list:
    rows = [[_cell(_get(e, "project")), _cell(_get(e, "id")), _cell(_get(e, "strand")),
             _cell(_get(e, "step")), _cell(_get(e, "branch")), _cell(str(e.get("commit") or "")[:12]),
             _cell(_get(e, "since")), _cell(e.get("last_result") or "")]
            for e in _dicts(state.local)]
    if not rows:
        return [("p", "None.")]
    return [("table", ["project", "id", "strand", "step", "branch", "commit", "waiting since", "last result"],
             rows)]


def _tickets(state: State) -> list:
    b: list = []
    for o in _dicts(state.tickets):
        b.append(("h3", _line(_get(o, "project", "?"), 80)))
        bugs = _dicts(o.get("bugs"))
        b.append(("h3", f"Open bugs ({len(bugs)})"))
        b.append(("table", ["nr", "rank", "state", "version", "summary"],
                  [[_cell(_get(x, k, "")) for k in ("nr", "rank", "state", "version", "summary")]
                   for x in bugs]) if bugs else ("p", "None."))
        nxt = _dicts(o.get("next"))
        b.append(("h3", "Next versions"))
        b.append(("table", ["version", "line", "state", "tickets"],
                  [[_cell(_get(x, "version", "")), _cell(_get(x, "line", "")), _cell(_get(x, "state", "")),
                    _cell(", ".join(str(n) for n in x["tickets"]) if isinstance(x.get("tickets"), list) else "")]
                   for x in nxt]) if nxt else ("p", "None."))
        new = _dicts(o.get("new"))
        b.append(("h3", "New, not assessed"))
        b.append(("table", ["nr", "kind", "rank", "summary"],
                  [[_cell(_get(x, k, "")) for k in ("nr", "kind", "rank", "summary")] for x in new])
                 if new else ("p", "None."))
    return b


def _stalls(state: State) -> list:
    out = [("li", f"{_line(k, 160)}: {_line(v.state, 40)} since {_line(v.since, 40)}")
           for k, v in sorted(state.strands.items()) if v.stalled]
    return out or [("p", "None.")]


def _supervisor(state: State) -> list:
    b: list = []
    runs = _dicts(state.runs)[:5]
    b.append(("h3", "Last runs"))
    if not runs:
        b.append(("p", "No runs."))
    else:
        rows = []
        for r in runs:
            trig = r.get("triggers")
            trig_s = ", ".join(_line(t, 60) for t in trig) if isinstance(trig, list) else UNKNOWN
            rows.append([_cell(_get(r, "start")), _cell(_get(r, "end")), _cell(_get(r, "result")), _cell(trig_s)])
        b.append(("table", ["start", "end", "result", "triggers"], rows))
    trig = state.triggers if isinstance(state.triggers, dict) else None
    for label in ("open", "parked"):
        b.append(("h3", f"{label.capitalize()} triggers"))
        items = _dicts(trig.get(label)) if trig else []
        if not items:
            b.append(("p", "None."))
        for t in items:
            b.append(("li", f"{_line(_get(t, 'id'), 120)} (since {_line(_get(t, 'since'), 40)}, "
                            f"tries {_line(_get(t, 'tries'), 10)})"))
    return b


def _usage(usage: dict) -> list:
    b: list = [("p", f"Day: {_line(_get(usage, 'day'), 40)}. Costs are a {USAGE_NOTE}.")]

    def mapping(title: str, key: str) -> None:
        data = usage.get(key)
        rows = []
        if isinstance(data, dict):
            for k in sorted(data, key=str):
                v = data[k]
                if isinstance(v, dict):
                    v = ", ".join(f"{n} {_get(v, n)}" for n in sorted(v, key=str))
                elif isinstance(v, list):
                    v = None
                rows.append([_cell(k), _cell(_get({"v": v}, "v"))])
        b.append(("h3", title))
        b.append(("table", ["name", "value"], rows) if rows else ("p", UNKNOWN))

    mapping("By model", "by_model")
    mapping("By project", "by_project")
    share = usage.get("helper_share")
    if isinstance(share, dict) and share:
        share_s = ", ".join(f"{k} {_percent(share[k])}" for k in sorted(share, key=str))
    else:
        share_s = UNKNOWN
    b.append(("p", f"Helper share: {_line(share_s, 300)}"))
    b.append(("p", f"Unknown lines: {_line(_get(usage, 'unknown_lines'), 60)}"))
    top = _dicts(usage.get("top_context"))
    b.append(("h3", "Top context (main sessions by cache read)"))
    if top:
        b.append(("table", ["session", "project", "responses", "cache read"],
                  [[_cell(_get(t, k)) for k in ("session", "project", "responses", "cache_read")] for t in top]))
    else:
        b.append(("p", UNKNOWN))
    return b


def _recent(state: State) -> list:
    rows = [[_cell(_get(e, "time")), _cell(_get(e, "project")), _cell(_get(e, "strand")),
             _cell(_get(e, "kind")), _cell(e.get("text") or e.get("title") or e.get("question") or e.get("step") or "")]
            for e in _dicts(state.recent)]
    if not rows:
        return [("p", "None.")]
    return [("table", ["time", "project", "strand", "kind", "text"], rows)]


def _sections(state: State) -> list[tuple[str, list]]:
    secs = [("Hosts", _hosts(state))] if _dicts(state.hosts) else []
    secs += [("Needs you", _needs_you(state)), ("Waiting for local step", _local(state))]
    if _dicts(state.tickets):
        secs.append(("Tickets", _tickets(state)))
    secs += [("Strands", _strands(state)), ("Stalls", _stalls(state)), ("Supervisor", _supervisor(state))]
    if isinstance(state.usage, dict):
        secs.append(("Usage", _usage(state.usage)))
    secs.append(("Recent events", _recent(state)))
    return secs


def _headline(state: State) -> list[str]:
    """Train lines under "Generated:"; empty without a project that has the train on."""
    entries = [t for t in _dicts(state.train) if t.get("date")]
    out = []
    for t in entries:
        prefix = f"{_line(_get(t, 'project', '?'), 80)}: " if len(entries) > 1 else ""
        skipped = " (skipped)" if t.get("skipped") else ""
        out.append(f"{prefix}Next train: {_line(t['date'], 40)}{skipped} - {_line(_get(t, 'in', 0), 10)} in / "
                   f"{_line(_get(t, 'working', 0), 10)} in progress / {_line(_get(t, 'waiting', 0), 10)} waiting for you")
        on_test = t.get("on_test")
        names = ", ".join(_line(v, 80) for v in on_test) if isinstance(on_test, list) and on_test else "none"
        out.append(f"{prefix}On the test environment: {names}")
    return out


def _stamp(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def _md(text: str) -> str:
    """Defuse Markdown/HTML in free text: no raw HTML, links or code spans."""
    for ch, rep in (("\\", "\\\\"), ("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ("`", "\\`"), ("[", "\\["), ("]", "\\]")):
        text = text.replace(ch, rep)
    return text


def _fence(text: str) -> str:
    """A backtick fence longer than any backtick run in text, so a title with ``` cannot close it."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def render_markdown(state: State, now: datetime) -> str:
    out = ["# Status", "", f"Generated: {_stamp(now)}", ""]
    for line in _headline(state):
        out += [_md(line), ""]
    for title, blocks in _sections(state):
        out += [f"## {title}", ""]
        for blk in blocks:
            kind = blk[0]
            if kind == "h3":
                out += [f"### {_md(blk[1])}", ""]
            elif kind == "p":
                out += [_md(blk[1]), ""]
            elif kind == "li":
                out.append(f"- {_md(blk[1])}")
            elif kind == "code":
                fence = _fence(blk[1])
                out += [fence, blk[1], fence, ""]
            elif kind == "table":
                out.append("| " + " | ".join(blk[1]) + " |")
                out.append("|" + " --- |" * len(blk[1]))
                for row in blk[2]:
                    out.append("| " + " | ".join(_md(c).replace("|", "\\|") for c in row) + " |")
                out.append("")
        if out[-1] != "":
            out.append("")
    return "\n".join(out).rstrip("\n") + "\n"


def _gb(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _host_card(h: dict) -> str:
    """Dark measuring card of variant C: free GB of total, bar with the min_free_gb mark, brake line."""
    e = html.escape
    brake = _line(_get(h, "brake"), 20)
    free, total, floor = _gb(h.get("free_gb")), _gb(h.get("total_gb")), _gb(h.get("min_free_gb"))
    off = brake == "unreachable"
    pct = lambda v: 0 if v is None or not total else max(0, min(100, v / total * 100))  # noqa: E731
    bar_cls = "bar" + (" low" if brake == "low" else "") + (" stale" if off else "")
    free_s = f"{free:g}" if free is not None else "?"
    total_s = f"{total:g}" if total is not None else "?"
    mark = ""
    if floor is not None and total:
        mark = f'<u style="left:{pct(floor):.1f}%"></u><em style="left:{pct(floor):.1f}%">min {floor:g} GB</em>'
    note = BRAKE_NOTE.get(brake, brake)
    n = h.get("strands")
    if _is_int(h.get("max_strands")):
        count = f" {_slots(h)} strands."
    else:
        count = f" {n} {'strand' if n == 1 else 'strands'}." if _is_int(n) else ""
    return (f'<div class="g{" off" if off else ""}"><div class="gt"><b>{e(_cell(_get(h, "name")))} - '
            f'{e(_cell(_get(h, "role")))}</b><span>{e(brake)}</span></div>'
            f'<p class="big">{e(free_s)} <span>GB free of {e(total_s)} GB{", last known" if off else ""}</span></p>'
            f'<div class="{bar_cls}" role="img" aria-label="{e(free_s)} of {e(total_s)} GB free"><i style="width:{pct(free):.1f}%"></i>{mark}</div>'
            f'<div class="ax"><span>0</span><span>{e(total_s)} GB</span></div>'
            f'<p class="gn{" bad" if off else ""}">{e(note)}.{e(count)}</p></div>')


def render_html(state: State, now: datetime) -> str:
    e = html.escape
    css = CSS + HOST_CSS if _dicts(state.hosts) else CSS
    out = ["<!DOCTYPE html>", '<html lang="en"><head><meta charset="utf-8">', "<title>Status</title>",
           f"<style>{css}</style></head><body>", "<h1>Status</h1>", f"<p>Generated: {e(_stamp(now))}</p>"]
    out += [f"<p>{e(line)}</p>" for line in _headline(state)]
    for title, blocks in _sections(state):
        out.append(f"<h2>{e(title)}</h2>")
        in_list = False
        for blk in blocks:
            if blk[0] != "li" and in_list:
                out.append("</ul>")
                in_list = False
            kind = blk[0]
            if kind == "li":
                if not in_list:
                    out.append("<ul>")
                    in_list = True
                out.append(f"<li>{e(blk[1])}</li>")
            elif kind == "h3":
                out.append(f"<h3>{e(blk[1])}</h3>")
            elif kind == "p":
                out.append(f"<p>{e(blk[1])}</p>")
            elif kind == "code":
                out.append(f"<pre>{e(blk[1])}</pre>")
            elif kind == "cards":
                out.append('<div class="hosts">' + "".join(_host_card(h) for h in blk[1]) + "</div>")
            elif kind == "table":
                out.append("<table><tr>" + "".join(f"<th>{e(h)}</th>" for h in blk[1]) + "</tr>")
                for row in blk[2]:
                    out.append("<tr>" + "".join(f"<td>{e(c)}</td>" for c in row) + "</tr>")
                out.append("</table>")
        if in_list:
            out.append("</ul>")
    out.append("</body></html>")
    return "\n".join(out) + "\n"


ATTENTION_LEVELS = ("approval", "decision", "warning")
ATTENTION_STATES = ("waiting", "blocked")


def _pick(d: dict, keys: tuple[str, ...]) -> dict:
    return {k: d[k] for k in keys if k in d}


def attention(state: State) -> dict:
    """What needs the human, without fields that change while nothing new happens."""
    out = {
        "questions": [_pick(q, ("project", "id", "question")) for q in _dicts(state.questions)],
        "tasks": [_pick(t, ("project", "id", "title")) for t in _dicts(state.tasks)],
        "notices": [_pick(n, ("project", "strand", "time", "level", "title")) for n in _dicts(state.notices)
                    if n.get("level") in ATTENTION_LEVELS],
        "strands": [{"project": v.project, "strand": v.strand, "state": v.state}
                    for _, v in sorted(state.strands.items()) if v.state in ATTENTION_STATES],
    }
    critical = [{"project": o.get("project"), "nr": b.get("nr")}
                for o in _dicts(state.tickets) for b in _dicts(o.get("bugs"))
                if str(b.get("rank", "")).lower() == "critical" and re.fullmatch(r"T-\d+", str(b.get("nr", "")))]
    if critical:
        out["tickets"] = critical
    return out


WATCH_FORMAT = 1
WATCH_TEXT_MAX = 200
WATCH_LONG_MAX = 1000
# Questions on the phone page and recommendations in the watcher (the rest keeps the limits above)
QUESTION_MAX = 1000
QUESTION_LINE_MAX = 3000  # a recommendation is taken over as the answer: a cut line would change it
QUESTION_LONG_MAX = 3000


def _long(value, line_max: int = WATCH_TEXT_MAX, total_max: int = WATCH_LONG_MAX) -> str:
    """Multi-line text: every line cut to one line of line_max, the whole cut to total_max."""
    text = "\n".join(_line(ln, line_max) for ln in _clean(value).split("\n")).strip("\n")
    return text if len(text) <= total_max else text[: total_max - 3] + "..."


def _train_items(state: State, train_marker) -> list[dict]:
    out = []
    marker = train_marker if isinstance(train_marker, dict) else {}
    for q in _dicts(state.questions):
        proj = marker.get(q.get("project"))
        qs = proj.get("questions") if isinstance(proj, dict) else None
        entry = qs.get(q.get("id")) if isinstance(qs, dict) else None
        if not isinstance(entry, dict):
            continue
        cands = entry.get("candidates")
        out.append({"project": q.get("project"), "id": q.get("id"),
                    "candidates": [c for c in cands if isinstance(c, str)] if isinstance(cands, list) else []})
    return out


def _cost(usage: dict | None) -> dict | None:
    if not isinstance(usage, dict):
        return None
    models = usage.get("by_model") if isinstance(usage.get("by_model"), dict) else {}
    usd = {k: v["usd"] for k, v in models.items() if isinstance(v, dict) and isinstance(v.get("usd"), (int, float))}
    return {"usd_today": round(sum(usd.values()), 4),
            "opus_usd": round(sum(v for k, v in usd.items() if "opus" in k), 4)}


def _project_items(state: State, items: list[Project]) -> list[dict]:
    by_project = state.usage.get("by_project") if isinstance(state.usage, dict) else None
    out = []
    for p in items:
        usd = ((by_project or {}).get(p.name) or {}).get("usd") if isinstance(by_project, dict) else None
        out.append({"project": p.name, "supervisor": bool(p.supervisor), "budget_usd_day": p.budget_usd_day,
                    "usd_today": usd if isinstance(usd, (int, float)) else None})
    return out


def watch_data(state: State, now: datetime, train_marker: dict | None = None,
               items: list[Project] | None = None) -> dict:
    """Read-only output for the Software-Factory-Watcher: strands, local steps, open questions and tasks, train, attention."""
    data = {
        "format": WATCH_FORMAT,
        "generated": _stamp(now),
        "strands": [{"project": v.project, "strand": v.strand, "state": v.state, "since": v.since,
                     "branch": v.branch or "", "waiting_for": _line(v.waiting_for, WATCH_TEXT_MAX),
                     "text": _line(v.text, WATCH_TEXT_MAX), "stalled": bool(v.stalled),
                     "topic": _line(v.topic, WATCH_TEXT_MAX), "wave": v.wave, "order": v.order, "model": v.model,
                     "progress": v.progress, "usd": v.usd, "helpers": v.helpers,
                     "host": v.host, "unreachable": bool(v.unreachable)}
                    for _, v in sorted(state.strands.items())],
        "hosts": _dicts(state.hosts),
        "local": [{"project": e.get("project"), "id": e.get("id"), "strand": e.get("strand"),
                   "step": e.get("step"), "branch": e.get("branch"), "commit": e.get("commit"),
                   "since": e.get("since")} for e in _dicts(state.local)],
        "questions": [{"project": q.get("project"), "id": q.get("id"), "strand": q.get("strand"),
                       "question": _line(q.get("question"), WATCH_TEXT_MAX),
                       "background": _long(q.get("background")), "recommendation": _long(q.get("recommendation"), QUESTION_LINE_MAX, QUESTION_LONG_MAX)}
                      for q in _dicts(state.questions)],
        "tasks": [{"project": t.get("project"), "id": t.get("id"), "strand": t.get("strand"),
                   "title": _line(t.get("title"), WATCH_TEXT_MAX), "why": _long(t.get("why")),
                   "priority": t.get("priority") or "normal", "link": t.get("link") or "",
                   "link_text": _line(t.get("link_text") or "", WATCH_TEXT_MAX)}
                  for t in _dicts(state.tasks)],
        "train": _train_items(state, train_marker),
        "attention": attention(state),
        "projects": _project_items(state, items or []),
        "board": _dicts(state.board),
        "info": _dicts(state.info),
        "reviews": _dicts(state.reviews),
        "approvals": _dicts(state.approvals),
        "runs": [{"start": r.get("start"), "end": r.get("end"), "result": r.get("result")}
                 for r in _dicts(state.runs)[:5]],
    }
    cost = _cost(state.usage)
    if cost is not None:
        data["cost"] = cost
    return data


def _atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _load_triggers(state_dir: Path) -> dict | None:
    try:
        data = json.loads((state_dir / "supervisor" / "triggers.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _load_train_marker(state_dir: Path) -> dict | None:
    try:
        data = json.loads((state_dir / "markers" / "train.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write(state_dir, state: State, now: datetime, items: list[Project] | None = None) -> None:
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    full = dataclasses.replace(state, triggers=_load_triggers(state_dir))
    _atomic(state_dir / "STATUS.md", render_markdown(full, now))
    _atomic(state_dir / "status.html", render_html(full, now))
    _atomic(state_dir / "attention.json", json.dumps(attention(state), ensure_ascii=False, indent=1) + "\n")
    _atomic(state_dir / "watch.json", json.dumps(watch_data(state, now, _load_train_marker(state_dir), items), ensure_ascii=False, indent=1) + "\n")


def _mins(t, now: datetime) -> str | None:
    """Whole minutes between an ISO time and now as '<n> min' (None if unparsable)."""
    try:
        d = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=now.tzinfo)
    return f"{max(0, int((now - d).total_seconds() // 60))} min"


def _gb_text(v) -> str:
    return f"{v:.1f}"


def _pct(v) -> str:
    return f"{v:.0f}%"


def _left(end, now: datetime) -> str:
    """' (noch 4 Tage 3 h)' until the end of a limit window; empty without a future end."""
    try:
        s = int((datetime.fromisoformat(str(end).replace("Z", "+00:00")) - now).total_seconds())
    except (TypeError, ValueError):
        return ""
    if s <= 0:
        return ""
    days, hours, minutes = s // 86400, s % 86400 // 3600, s % 3600 // 60
    if days:
        return f" (noch {days} {'Tag' if days == 1 else 'Tage'} {hours} h)"
    return f" (noch {hours} h {minutes} min)"


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _strand_line(row: dict, now: datetime) -> str:
    parts = [f"{row.get('project')}/{row.get('strand')}"]
    state = row.get("state")
    since = _mins(row.get("since"), now)
    if state:
        parts.append(f"{state} seit {since}" if since else str(state))
    act = row.get("activity")
    if isinstance(act, dict) and act.get("tool"):
        text = " ".join(str(x) for x in (act.get("tool"), act.get("target")) if x)
        ago = _mins(act.get("time"), now)
        parts.append(f"{text} vor {ago}" if ago else text)
    if row.get("branch"):
        parts.append(str(row["branch"]))
    if _is_num(row.get("rss_gb")):
        parts.append(f"{_gb_text(row['rss_gb'])} GB")
    if _is_num(row.get("context_pct")):
        parts.append(f"ctx {_pct(row['context_pct'])}")
    if _is_num(row.get("cost_usd")):
        parts.append(f"~{row['cost_usd']:.2f} USD")
    return "  ".join(parts)


def machines_text(data: dict, now: datetime) -> str:
    """Text view of machines.json: one block per host, one line per strand, helpers indented."""
    lines = []
    stand = _mins(data.get("time"), now)
    for host in data.get("hosts") or []:
        head = [str(host.get("name"))]
        if _is_num(host.get("mem_used_gb")) and _is_num(host.get("mem_total_gb")):
            head.append(f"RAM {_gb_text(host['mem_used_gb'])}/{host['mem_total_gb']:g} GB")
        if _is_num(host.get("cpu_pct")):
            head.append(f"CPU {_pct(host['cpu_pct'])}")
        if stand:
            head.append(f"(Stand vor {stand})")
        lines.append("  ".join(head))
        for row in host.get("strands") or []:
            lines.append("  " + _strand_line(row, now))
            for h in row.get("helpers") or []:
                parts = [f"Hilfsagent {h.get('type') or ''}".rstrip()]
                since = _mins(h.get("since"), now)
                if since:
                    parts.append(f"seit {since}")
                if _is_num(h.get("tools")):
                    parts.append(f"{h['tools']} Aufrufe")
                lines.append("    " + "  ".join(parts))
        if _is_num(host.get("other_gb")):
            lines.append(f"  System und Sonstiges  {_gb_text(host['other_gb'])} GB")
    sub = data.get("subscription")
    stand = _mins(sub.get("time"), now) if isinstance(sub, dict) else None
    if stand is not None and int(stand.split()[0]) <= 60:
        parts = []
        if _is_num(sub.get("five_hour_pct")):
            parts.append(f"5 h {_pct(sub['five_hour_pct'])}{_left(sub.get('five_hour_resets_at'), now)}")
        if _is_num(sub.get("seven_day_pct")):
            parts.append(f"7 Tage {_pct(sub['seven_day_pct'])}{_left(sub.get('seven_day_resets_at'), now)}")
        if parts:
            lines.append("Abo: " + "  ".join(parts) + f"  (Stand vor {stand})")
    return "\n".join(lines)
