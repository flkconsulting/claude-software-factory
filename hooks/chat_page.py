"""Overview page for the running Claude chats (chats/index.html), used by chat_state.

Self-contained HTML (no network, no external CSS/JS) that reloads itself every
5 seconds. With reminders on it also reads heartbeat.js beside it (see chat_remind). All values from the state files are escaped with html.escape.
"""
from __future__ import annotations

import html
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path, PureWindowsPath
from urllib.parse import quote

from chat_state import Record, _parse_time

RANK = {"permission": 0, "question": 1, "failed": 1, "still": 2, "idle": 3, "working": 4}
TEXT = {"permission": "wartet auf Freigabe", "question": "wartet auf dich (Frage)",
        "failed": "abgebrochen", "idle": "wartet auf dich", "working": "arbeitet"}
WAITING = ("permission", "question", "failed", "idle")
DONE = (5, "done", "fertig")  # an idle chat when chats.questions is on
TURN = (2, "turn", "du bist dran")  # the same after the closing line DU BIST DRAN
WINDOWS_PATH = re.compile(r"^[A-Za-z]:[\\/]")

SCRIPT = """
var SILENT = %d;
function minutes(ms) { return Math.floor((Date.now() - ms) / 60000); }
function refresh() {
  document.querySelectorAll('tr[data-state]').forEach(function (row) {
    var state = row.dataset.state, text = null, cls = state;
    if (state === 'working') {
      var open = row.dataset.open === '1';
      var ref = open ? Number(row.dataset.openSince) : Number(row.dataset.last);
      var n = minutes(ref);
      if (open && n >= SILENT) { text = 'arbeitet: ' + row.dataset.tool + ' seit ' + n + ' Min'; }
      else if (!open && n >= SILENT && row.dataset.background !== '1') { text = 'still seit ' + n + ' Min'; cls = 'still'; }
    }
    var cell = row.querySelector('.state');
    if (text !== null) { cell.textContent = text; }
    cell.className = 'state ' + cls;
  });
}
refresh();
"""

# Only with reminders: says when their runs have stopped.
BEAT_SCRIPT = """
function beatText(now, beat) {
  if (!beat) { return 'Es wird nicht erinnert (Dienst l\u00e4uft nicht)'; }
  var n = Math.floor((now - beat) / 60000);
  return n >= 3 ? 'Es wird nicht mehr erinnert (Dienst still seit ' + n + ' Min)' : '';
}
(function () {
  var text = beatText(Date.now(), window.SF_BEAT), el = document.getElementById('beat');
  el.textContent = text;
  el.hidden = !text;
})();
"""

STYLE = """
body{font-family:system-ui,sans-serif;margin:2em;color:#222}
table{border-collapse:collapse;width:100%}
th,td{text-align:left;padding:.4em .8em;border-bottom:1px solid #ddd}
.permission,.failed{color:#b00020;font-weight:bold}
.question,.idle,.turn{color:#b36b00;font-weight:bold}
.still{color:#6a1b9a}
.working{color:#2e7d32}
.done{color:#666}
"""


def _minutes(delta_seconds: float) -> int:
    return int(delta_seconds // 60)


def display(rec: Record, now: datetime, silent_minutes: int,
            questions: bool = False) -> tuple[int, str, str]:
    """(rank, css class, text) of a record; minutes are rounded down."""
    state = rec.state
    if state == "failed":
        return RANK[state], state, f"{TEXT[state]} ({rec.cause})" if rec.cause else TEXT[state]
    if questions and state == "idle":
        return TURN if rec.turn_since else DONE
    background = _in_background(rec, questions)
    if state == "working":
        if rec.open_tool:
            since = _parse_time(rec.open_since) if rec.open_since else None
            if since is not None:
                n = _minutes((now - since).total_seconds())
                if n >= silent_minutes:
                    return 4, "working", f"arbeitet: {rec.open_tool} seit {n} Min"
        elif not background:
            last = _parse_time(rec.last_event)
            if last is not None:
                n = _minutes((now - last).total_seconds())
                if n >= silent_minutes:
                    return RANK["still"], "still", f"still seit {n} Min"
    return RANK[state], state, TEXT[state] + (" (Hintergrund)" if background else "")


def _in_background(rec: Record, questions: bool) -> bool:
    return questions and rec.state == "working" and rec.background_since is not None


def window_link(cwd: str, editor: str, entry: str | None) -> str | None:
    if entry == "cli" or editor not in ("cursor", "vscode"):
        return None
    path = str(PureWindowsPath(cwd).as_posix()) if WINDOWS_PATH.match(cwd) else cwd
    # windowId=_blank: a folder that is not open gets its own window instead of
    # replacing the last active one; an open folder's window still comes forward.
    return f"{editor}://file/" + quote(path.lstrip("/"), safe="/:") + "?windowId=_blank"


def _epoch_ms(text: str | None) -> int:
    parsed = _parse_time(text) if text else None
    return int(parsed.timestamp() * 1000) if parsed is not None else 0


def _hhmm(text: str) -> str:
    parsed = _parse_time(text)
    return parsed.strftime("%H:%M") if parsed is not None else ""


def _esc(value) -> str:
    return html.escape(str(value), quote=True)


def _row(rec: Record, now: datetime, silent_minutes: int, questions: bool = False) -> str:
    _, cls, text = display(rec, now, silent_minutes, questions)
    link = window_link(rec.cwd, rec.editor, rec.entry)
    project = _esc(rec.project)
    if link:
        project = f'<a href="{_esc(link)}">{project}</a>'
    tool = _esc(rec.tool or "") if rec.state == "permission" else ""
    # The script sets the class from data-state, so an idle row carries "done" or "turn".
    state = cls if cls in ("done", "turn") else rec.state
    attrs = (f'data-state="{_esc(state)}" data-open="{1 if rec.open_tool else 0}" '
             f'data-last="{_epoch_ms(rec.last_event)}" '
             f'data-open-since="{_epoch_ms(rec.open_since)}" '
             f'data-tool="{_esc(rec.open_tool or "")}"'
             + (' data-background="1"' if _in_background(rec, questions) else ""))
    return (f"<tr {attrs}><td>{project}</td>"
            f'<td class="state {_esc(cls)}">{_esc(text)}</td>'
            f"<td>{_esc(_hhmm(rec.since))}</td><td>{tool}</td></tr>")


def render_html(records: list[Record], now: datetime, silent_minutes: int,
                questions: bool = False, repeat: bool = False) -> str:
    ordered = sorted(records, key=lambda r: (display(r, now, silent_minutes, questions)[0],
                                             _epoch_ms(r.since)))
    waiting = sum(1 for r in records if r.state in WAITING
                  and not (questions and r.state == "idle"))
    title = f"({waiting}) Claude-Chats" if waiting else "Claude-Chats"
    if ordered:
        body = ("<table><thead><tr><th>Projekt</th><th>Zustand</th><th>seit</th>"
                "<th>Werkzeug</th></tr></thead><tbody>"
                + "".join(_row(r, now, silent_minutes, questions) for r in ordered)
                + "</tbody></table>")
    else:
        body = "<p>Keine laufenden Chats.</p>"
    script = SCRIPT % int(silent_minutes)
    beat = ""
    if repeat:
        beat = '<p id="beat" class="failed" hidden></p><script src="heartbeat.js"></script>'
        script += BEAT_SCRIPT
    return ('<!DOCTYPE html>\n<html lang="de"><head><meta charset="utf-8">'
            '<meta http-equiv="refresh" content="5">'
            f"<title>{_esc(title)}</title><style>{STYLE}</style></head><body>"
            f"<h1>Claude-Chats - Stand {now.strftime('%H:%M:%S')}</h1>{beat}{body}"
            f"<script>{script}</script></body></html>\n")


def write_page(directory: Path, records: list[Record], now: datetime,
               silent_minutes: int, questions: bool = False,
               repeat: bool = False) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "index.html"
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(render_html(records, now, silent_minutes, questions, repeat))
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target
