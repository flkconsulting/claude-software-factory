"""Pure mapping of Azure DevOps work items and iterations to the rows of TICKETS.md / RELEASES.md."""
import hashlib
import re
from datetime import datetime, timezone

from .planning import Releases, Ticket, Version

FACTORY_STATES = ("in-progress", "in-train", "shipped")
SUMMARY_MAX = 80
MARKER = "Agenten der FLK"  # origin note of the assessment comment (task 5 renders it)
HEADER = "<!-- mirrored from Azure DevOps, do not edit; hash:{} -->"
HEADER_RE = re.compile(r"^<!-- mirrored from Azure DevOps, do not edit; hash:([0-9a-f]{64}) -->")
TICKET_COLUMNS = ("nr", "since", "kind", "rank", "version", "state", "effort", "source", "summary")
VERSION_COLUMNS = ("version", "line", "state", "train", "notes")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_VERSION_OWN = re.compile(r"^(V\d+|\d+\.\d+(\.\d+)?)$")
_SIZES = ("S", "M", "L")
_EFFORT = re.compile(r"(?:Aufwand|Effort)\s*:\s*(XL|S|M|L)\b", re.IGNORECASE)
_TAGS = re.compile(r"<[^>]*>")
_BLOCKS = re.compile(r"</?(?:p|h\d|li|ul|ol|div|blockquote|br|tr)\b[^>]*>", re.IGNORECASE)


def rank_for(kind: str, priority, settings) -> str:
    per_kind = settings.rank_map.get(kind, {})
    if priority is None:
        return "normal"
    got = per_kind.get(str(priority))
    if got is None:
        got = per_kind.get(priority) if isinstance(priority, int) else None
    return got if isinstance(got, str) and got else "normal"


def state_for(boards_state: str, factory_state: str | None, has_assessment: bool, has_iteration: bool,
              settings) -> str:
    if factory_state in FACTORY_STATES:
        return factory_state
    mapped = settings.state_map.get(boards_state)
    if not isinstance(mapped, str) or not mapped:
        return "new"
    if mapped == "planned":
        return "planned" if has_iteration else ("assessed" if has_assessment else "new")
    if mapped == "new":
        return "assessed" if has_assessment else "new"
    return mapped


def version_from_iteration(path: str, own_org: bool = False) -> str:
    last = (path or "").replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1].strip()
    return last if (_VERSION_OWN if own_org else _VERSION).match(last) else ""


def unknown_state(item: dict, settings) -> str | None:
    """own-org: hint for a board state the state_map does not know (the ticket gets `new`), else None."""
    if not settings.own_org:
        return None
    f = item.get("fields") or {}
    board = str(f.get("System.State") or "")
    mapped = settings.state_map.get(board)
    if isinstance(mapped, str) and mapped:
        return None
    return f"T-{item.get('id') or f.get('System.Id')}: Zustand {board} unbekannt"


def _to_ticket_own_org(item: dict, settings) -> Ticket:
    f = item.get("fields") or {}
    wid = item.get("id") or f.get("System.Id")
    kind = "bug" if str(f.get("System.WorkItemType", "")).lower() == "bug" else "feature"
    mapped = settings.state_map.get(str(f.get("System.State") or ""))
    effort = str(f.get("Custom.Aufwand") or "").strip().upper()
    return Ticket(
        nr=f"T-{wid}", since=str(f.get("System.CreatedDate") or "")[:10], kind=kind,
        rank=rank_for(kind, f.get("Microsoft.VSTS.Common.Priority"), settings),
        effort=effort if effort in _SIZES else "",
        state=mapped if isinstance(mapped, str) and mapped else "new",
        version=version_from_iteration(str(f.get("System.IterationPath") or ""), True),
        source=_cell(f.get("Custom.Quelle") or settings.source_label), summary=_cell(f.get("System.Title")))


def _cell(text, limit: int | None = None) -> str:
    out = " ".join(str(text or "").split()).replace("|", "/")
    if limit is not None and len(out) > limit:
        out = out[:limit - 1].rstrip() + "…"
    return out


def _plain(html: str) -> str:
    return _TAGS.sub(" ", html or "")


def is_assessment(comment: dict) -> bool:
    """True when MARKER is in the last non-empty line of the comment, where render_comment writes it."""
    if not isinstance(comment, dict):
        return False
    lines = [ln for ln in _plain(_BLOCKS.sub("\n", str(comment.get("text") or ""))).splitlines() if ln.strip()]
    return bool(lines) and MARKER in lines[-1]


def _time_key(comment: dict) -> tuple:
    raw = str(comment.get("createdDate") or "")
    d = parse_time(raw)
    return (1, d, raw) if d else (0, datetime.min.replace(tzinfo=timezone.utc), raw)


def assessment(comments: list[dict]) -> tuple[bool, str]:
    """(has an agent assessment comment, effort of the last one that names a valid size)."""
    ordered = sorted((c for c in comments if isinstance(c, dict)), key=_time_key)
    has, effort = False, ""
    for c in ordered:
        text = _plain(str(c.get("text") or ""))
        if not is_assessment(c):
            continue
        has = True
        found = _EFFORT.findall(text)
        if found:
            effort = found[-1].upper()
    return has, effort


def last_assessment(comments: list[dict]) -> str | None:
    """ISO createdDate of the newest comment carrying the assessment MARKER, else None."""
    found = [(d, str(c["createdDate"])) for c in comments if is_assessment(c)
             and (d := parse_time(c.get("createdDate")))]
    if found:
        return max(found, key=lambda x: x[0])[1]
    raws = [str(c.get("createdDate") or "") for c in comments if is_assessment(c)]
    return max(raws) if raws and max(raws) else None


def parse_time(text) -> datetime | None:
    """ISO timestamp (Z or offset, any fraction length) as aware datetime; None when unreadable."""
    m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:?\d\d)?$", str(text or ""))
    if not m:
        return None
    base, frac, zone = m.groups()
    try:
        d = datetime.fromisoformat(base + ("." + frac[:6].ljust(6, "0") if frac else "")
                                   + ("+00:00" if zone in (None, "Z") else zone[:3] + ":" + zone[-2:]))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def change_time(update: dict) -> str:
    """When an update happened: System.ChangedDate.newValue. revisedDate is the time the revision was
    superseded (9999 for the newest), so it is only a fallback when ChangedDate is missing and not 9999."""
    f = update.get("fields") or {}
    new = (f.get("System.ChangedDate") or {}).get("newValue") if isinstance(f, dict) else None
    if parse_time(new):
        return str(new)
    revised = str(update.get("revisedDate") or "")
    d = parse_time(revised)
    return revised if d and d.year != 9999 else ""


def assessment_time(comments: list[dict]) -> datetime | None:
    """Newest assessment (MARKER) comment time, compared as datetimes."""
    dates = [d for c in comments if is_assessment(c) and (d := parse_time(c.get("createdDate")))]
    return max(dates) if dates else None


def to_ticket(item: dict, factory_state: str | None, settings) -> Ticket:
    """One work item (with optional item["comments"], attached by the pull) to a mirror row."""
    if settings.own_org:
        return _to_ticket_own_org(item, settings)
    f = item.get("fields") or {}
    wid = item.get("id") or f.get("System.Id")
    kind = "bug" if str(f.get("System.WorkItemType", "")).lower() == "bug" else "feature"
    priority = f.get("Microsoft.VSTS.Common.Priority")
    path = str(f.get("System.IterationPath") or "")
    version = version_from_iteration(path)
    has_assessment, effort = assessment(item.get("comments") or [])
    has_iteration = bool(version) or "\\" in path.strip("\\")
    return Ticket(
        nr=f"T-{wid}", since=str(f.get("System.CreatedDate") or "")[:10], kind=kind,
        rank=rank_for(kind, priority, settings), effort=effort,
        state=state_for(str(f.get("System.State") or ""), factory_state, has_assessment, has_iteration, settings),
        version=version, source=_cell(settings.source_label), summary=_cell(f.get("System.Title"), SUMMARY_MAX))


def _table(columns: tuple[str, ...], rows: list[tuple[str, ...]]) -> str:
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join("---" for _ in columns) + " |"]
    lines += ["| " + " | ".join(cells) + " |" for cells in rows]
    return "\n".join(lines) + "\n"


def tickets_table(rows: list[Ticket]) -> str:
    return _table(TICKET_COLUMNS, [tuple(_cell(getattr(t, c)) for c in TICKET_COLUMNS) for t in rows])


def body_hash(table_text: str) -> str:
    return hashlib.sha256(table_text.encode("utf-8")).hexdigest()


def render_tickets(rows: list[Ticket], stamp: str) -> str:
    table = tickets_table(rows)
    return f"{HEADER.format(body_hash(table))}\n<!-- pulled {_cell(stamp)} -->\n\n{table}"


def inspect_file(text: str) -> tuple[str, str | None]:
    """("ok"|"edited"|"foreign", stored hash). foreign: no mirror header; edited: hash does not match."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n")
    m = HEADER_RE.match(text)
    if not m:
        return "foreign", None
    lines = text.split("\n")
    start = next((i for i, ln in enumerate(lines) if ln.startswith("|")), len(lines))
    body = "\n".join(lines[start:])
    return ("ok" if body_hash(body) == m.group(1) else "edited"), m.group(1)


def _version_key(v: str) -> tuple:
    return tuple(int(x) for x in v.split(".")) if _VERSION.match(v) else (10 ** 9,)


def _date(value) -> str:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return ""


def _under_root(path: str, root: str) -> bool:
    if not root:
        return True
    parts = [p for p in path.replace("/", "\\").split("\\") if p]
    if len(parts) > 1 and parts[1].lower() == "iteration":
        del parts[1]
    return "\\".join(parts).lower().startswith(root.replace("/", "\\").strip("\\").lower())


def render_versions(iterations: list[dict], existing: Releases, root: str = "", default_line: str = "main") -> str:
    """The `## Versions` section: existing rows are kept, iterations named X.Y.Z add rows or set the train date."""
    rows = {v.version: v for v in existing.versions}
    for it in iterations:
        name = str(it.get("name") or "")
        if not _VERSION.match(name) or not _under_root(str(it.get("path") or ""), root):
            continue
        end = _date((it.get("attributes") or {}).get("finishDate"))
        old = rows.get(name)
        if old is None:
            rows[name] = Version(version=name, line=default_line, state="planned", train=end)
        elif end and old.state != "released" and old.train != end:
            rows[name] = Version(old.version, old.line, old.state, end, old.notes)
    ordered = sorted(rows.values(), key=lambda v: (_version_key(v.version), v.version))
    return "## Versions\n\n" + _table(VERSION_COLUMNS, [tuple(_cell(getattr(v, c)) for c in VERSION_COLUMNS)
                                                         for v in ordered])


_HEAD = re.compile(r"^\s*#{1,2}(?!#)\s*(.*)$")
_DELIVERIES = "## Deliveries\n\n| customer | version | planned | done | notes |\n| --- | --- | --- | --- | --- |\n"


def splice_versions(existing_text: str | None, section: str) -> str:
    """Replace the Versions section in RELEASES.md text; everything else (Deliveries) stays byte for byte."""
    if not existing_text or not existing_text.strip():
        return f"# Releases\n\n{section}\n{_DELIVERIES}"
    lines = existing_text.splitlines(keepends=True)
    start = end = None
    for i, ln in enumerate(lines):
        m = _HEAD.match(ln)
        if not m:
            continue
        if start is None and m.group(1).strip().lower() == "versions":
            start = i
        elif start is not None:
            end = i
            break
    if start is None:
        sep = "" if existing_text.endswith("\n") else "\n"
        return f"{existing_text}{sep}\n{section}"
    tail = "".join(lines[end:]) if end is not None else ""
    return "".join(lines[:start]) + section + ("\n" + tail if tail else "")
