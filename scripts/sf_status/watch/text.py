"""Software-Factory-Watcher: plain-text rendering of a snapshot (`sf-status watch show`).

Standard library only, pure.
"""
from __future__ import annotations

GROUPS = (("running", "l\u00e4uft"), ("yours", "bei dir"), ("done", "fertig"), ("info", "Hinweise"))


def _entry(item: dict) -> str:
    parts = [item.get("detail")] if item.get("detail") else []
    parts += [str(f) for f in item.get("facts") or []]
    if item.get("kind") == "review":
        parts.append(f"{len(item.get('images') or [])} Bilder")
    if item.get("priority") not in (None, "", "normal"):
        parts.append(f"Priorit\u00e4t {item['priority']}")
    if item.get("link"):
        parts.append(str(item["link"]))
    return f"- {item.get('title')}" + (f" ({', '.join(parts)})" if parts else "")


def _project_lines(p: dict) -> list[str]:
    out: list[str] = []
    board, cost = p.get("board"), p.get("cost")
    if isinstance(board, dict):
        for label, key in (("Notiz", "note"), ("Kontingent", "quota")):
            if board.get(key):
                out.append(f"  {label}: {board[key]}")
        if board.get("tomorrow"):
            out.append("  Morgen: " + "; ".join(str(x) for x in board["tomorrow"]))
    if isinstance(cost, dict) and cost.get("usd_today") is not None:
        budget = cost.get("budget_usd_day")
        out.append(f"  Kosten heute: {cost['usd_today']:.2f} USD" + (f" von {budget:.2f} USD" if budget else ""))
    return out


def _age(s: dict) -> str:
    age = s.get("age_seconds")
    return f"Stand vor {max(age, 0) // 60} min" if isinstance(age, int) else "Stand unbekannt"


def _server(s: dict) -> str:
    name = s.get("name")
    if not s.get("ok"):
        err = s.get("error")
        line = f"{name}: nicht erreichbar" + (f": {err}" if err else "")
        if isinstance(s.get("age_seconds"), int):
            line += f" \u2013 {_age(s)} veraltet"
    else:
        line = f"{name}: {_age(s)}"
        if s.get("stale"):
            line += " veraltet"
    cost = s.get("cost")
    if isinstance(cost, dict) and cost.get("usd_today") is not None:
        line += f" \u2013 heute {cost['usd_today']:.2f} USD, davon Opus {cost.get('opus_usd') or 0:.2f}"
    if s.get("format") == "attention":
        line += " \u2013 ohne laufende Str\u00e4nge (sf-status zu alt)"
    return line


def render(snapshot: dict) -> str:
    out: list[str] = []
    for p in snapshot.get("projects", []):
        out.append(str(p.get("name")))
        out += _project_lines(p)
        for key, label in GROUPS:
            items = p.get(key) or []
            if items:
                out.append(f"  {label}")
                out += [f"    {_entry(i)}" for i in items]
        out.append("")
    reminders = snapshot.get("reminders") or []
    if reminders:
        out.append("Termine")
        out += [f"  {_entry(r)}" for r in reminders]
        out.append("")
    for s in snapshot.get("servers", []):
        out.append(_server(s))
    for key in ("problems", "notes"):
        lines = snapshot.get(key) or []
        if lines:
            out.append("")
            out += [str(x) for x in lines]
    return "\n".join(out).strip("\n") + "\n"
