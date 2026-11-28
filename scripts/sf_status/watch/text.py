"""Software-Factory-Watcher: plain-text rendering of a snapshot (`sf-status watch show`).

Standard library only, pure.
"""
from __future__ import annotations

GROUPS = (("running", "l\u00e4uft"), ("yours", "bei dir"), ("done", "fertig"))


def _entry(item: dict) -> str:
    detail = item.get("detail")
    return f"- {item.get('title')}" + (f" ({detail})" if detail else "")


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
    if s.get("format") == "attention":
        line += " \u2013 ohne laufende Str\u00e4nge (sf-status zu alt)"
    return line


def render(snapshot: dict) -> str:
    out: list[str] = []
    for p in snapshot.get("projects", []):
        out.append(str(p.get("name")))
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
