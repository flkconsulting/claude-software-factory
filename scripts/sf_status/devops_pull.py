"""Mirror of Azure DevOps tickets and iterations into planning/TICKETS.md and RELEASES.md.

Everything is fetched first; files are written (atomically) only when all calls succeeded. The states set by
the factory itself live in <state_dir>/devops/<project>.json and are mixed in while mirroring.
"""
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import devops_map, devops_zerlegung, planning
from .devops_map import FACTORY_STATES
from .events import valid_id

_NR = re.compile(r"^T-(\d+)$")


@dataclass
class PullResult:
    changed: bool = False
    tickets: int = 0
    notes: list[str] = field(default_factory=list)


def _atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _store(state_dir: Path, project: str) -> Path:
    if not valid_id(project):
        raise ValueError("invalid project name")
    return Path(state_dir) / "devops" / f"{project}.json"


def load_factory_states(state_dir: Path, project: str) -> dict[str, str]:
    try:
        data = json.loads(_store(state_dir, project).read_text(encoding="utf-8"))
        states = data.get("states", {})
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(states, dict):
        return {}
    return {k: v for k, v in states.items() if _NR.match(str(k)) and v in FACTORY_STATES}


def set_factory_state(state_dir: Path, project: str, nr: str, state: str) -> None:
    if not _NR.match(nr):
        raise ValueError(f"ticket number {nr!r} is not of the form T-<number>")
    if state not in FACTORY_STATES:
        raise ValueError(f"state must be one of {', '.join(FACTORY_STATES)}")
    states = load_factory_states(state_dir, project)
    states[nr] = state
    _atomic(_store(state_dir, project), json.dumps({"states": states}, indent=2, sort_keys=True) + "\n")


def _health(state_dir: Path, project: str) -> Path:
    return _store(state_dir, project).with_suffix(".health.json")


def load_health(state_dir: Path, project: str) -> dict:
    """{"pull_failures": n, "notes": [...]} of the last pulls; defaults when missing or broken."""
    try:
        data = json.loads(_health(state_dir, project).read_text(encoding="utf-8"))
        failures, notes = data.get("pull_failures", 0), data.get("notes", [])
    except (OSError, ValueError, AttributeError):
        return {"pull_failures": 0, "notes": []}
    if not isinstance(failures, int) or isinstance(failures, bool) or failures < 0:
        failures = 0
    if not isinstance(notes, list):
        notes = []
    return {"pull_failures": failures, "notes": [n for n in notes if isinstance(n, str)]}


def load_wake_failures(state_dir: Path, project: str) -> int:
    """Failed wake-up queries in a row (own counter: a good pull must not hide a wake-up outage)."""
    try:
        n = json.loads(_health(state_dir, project).read_text(encoding="utf-8")).get("wake_failures", 0)
    except (OSError, ValueError, AttributeError):
        return 0
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else 0


def _write_health(state_dir: Path, project: str, failures: int, notes: list[str], wake_failures: int) -> None:
    data = {"pull_failures": failures, "notes": notes}
    if wake_failures:
        data["wake_failures"] = wake_failures
    _atomic(_health(state_dir, project), json.dumps(data, indent=2) + "\n")


def update_health(state_dir: Path, project: str, ok: bool, notes: list[str] | None = None) -> None:
    """After every pull: a failure counts one more, a success resets to 0 and stores the notes."""
    old = load_health(state_dir, project)
    _write_health(state_dir, project, 0 if ok else old["pull_failures"] + 1,
                  list(notes or []) if ok else old["notes"], load_wake_failures(state_dir, project))


def update_wake_health(state_dir: Path, project: str, ok: bool) -> None:
    """After every wake-up query of a project: +1 on failure, reset to 0 on success."""
    old = load_health(state_dir, project)
    _write_health(state_dir, project, old["pull_failures"], old["notes"],
                  0 if ok else load_wake_failures(state_dir, project) + 1)


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _write_context(state_dir: Path, project: str, wid: int, client, settings, cache=None, comments=None) -> None:
    from . import devops_context
    text = devops_context.render_ticket(client, wid, settings, cache, comments)
    path = _store(state_dir, project).with_suffix("") / "context" / f"T-{wid}.md"
    if _read(path) != text:
        _atomic(path, text)


def _prune_context(state_dir: Path, project: str, keep: set[int]) -> None:
    """Remove context/T-<n>.md of tickets that left the mirror; other files in the folder stay."""
    folder = _store(state_dir, project).with_suffix("") / "context"
    try:
        names = [p for p in folder.iterdir() if p.is_file()]
    except OSError:
        return
    for path in names:
        m = re.fullmatch(r"T-(\d+)\.md", path.name)
        if m and int(m.group(1)) not in keep:
            try:
                path.unlink()
            except OSError:
                pass


def _evidence_revs(folder) -> dict[str, set]:
    """Revisions written by apply per work item id; empty when the evidence is missing or unreadable."""
    try:
        files = devops_zerlegung.load_evidence(Path(folder))["files"]
    except (OSError, ValueError):
        return {}
    out: dict[str, set] = {}
    for entries in files.values():
        for wid, e in (entries.items() if isinstance(entries, dict) else ()):
            if isinstance(e, dict):
                revs = e.get("revs") if isinstance(e.get("revs"), list) else []
                out.setdefault(str(wid), set()).update(r for r in revs if isinstance(r, int))
    return out


def _criteria_note(item, settings, client, applied: dict[str, set]) -> str | None:
    """Note when someone else (or the owner's apply) changed description/criteria after the assessment."""
    since = devops_map.assessment_time(item.get("comments") or [])
    if since is None:
        return None
    changed = devops_map.parse_time((item.get("fields") or {}).get("System.ChangedDate"))
    if changed is not None and changed <= since:
        return None  # nothing changed since the assessment: spare the updates call
    watched = {"System.Description", settings.criteria_field}
    who = None
    for u in client.updates(item["id"]):
        when = devops_map.parse_time(devops_map.change_time(u))
        if when is None or when <= since or not watched & set((u.get("fields") or {})):
            continue
        by = u.get("revisedBy") or {}
        name = " ".join(str(by.get("displayName") or "unknown").split())[:80]
        if u.get("rev") in applied.get(str(item["id"]), set()):
            who = f"{name} (apply)"
        elif str(by.get("id") or "") != settings.owner_id:
            who = name
    return f"criteria-changed:T-{item['id']}:{who}" if who else None


def pull(project, settings, client, state_dir: Path, now: datetime, force: bool = False) -> PullResult:
    """Mirror once. Raises DevopsError on a failed call (nothing written then)."""
    pdir = planning.planning_dir(project)
    tickets_path, releases_path = pdir / "TICKETS.md", pdir / "RELEASES.md"
    old_text = _read(tickets_path)
    notes: list[str] = []
    old_hash = None
    status = "ok"
    if old_text is not None and old_text.strip():
        status, old_hash = devops_map.inspect_file(old_text)
        if status != "ok":
            notes.append("hand-edit")
            if not force:
                return PullResult(False, len(planning.parse_tickets(old_text).rows), notes)
            old_hash = None
    existing = planning.parse_tickets(old_text).rows if old_text else []
    # Only a file with the mirror header carries Boards IDs; manual T-numbers are never Boards IDs.
    known = ({int(m.group(1)) for t in existing if (m := _NR.match(t.nr))} if status == "ok" else set())
    ids = sorted(set(client.wiql()) | known)
    items = client.work_items(ids) if ids else []
    good = []
    for item in items:
        try:
            item["id"] = int(item["id"])
        except (KeyError, TypeError, ValueError):
            notes.append("skipped work item without a numeric id")
            continue
        item["comments"] = client.comments(item["id"])
        good.append(item)
    items = good
    iterations = client.iterations()

    if settings.own_org:  # no factory-state file: the board state is the only truth
        for item in items:
            hint = devops_map.unknown_state(item, settings)
            if hint:
                notes.append(hint)
        rows = [devops_map.to_ticket(i, None, settings) for i in items]
    else:
        states = load_factory_states(state_dir, project.name)
        store = _store(state_dir, project.name)
        if not store.exists():
            _atomic(store, json.dumps({"states": {}}, indent=2) + "\n")
        rows = [devops_map.to_ticket(i, states.get(f"T-{i['id']}"), settings) for i in items]
    rows.sort(key=lambda t: int(t.nr[2:]))
    table = devops_map.tickets_table(rows)
    changed = False
    if devops_map.body_hash(table) != old_hash or old_text is None:
        _atomic(tickets_path, devops_map.render_tickets(rows, now.strftime("%Y-%m-%dT%H:%M:%SZ")))
        changed = True
    rel_text = _read(releases_path)
    section = devops_map.render_versions(iterations, planning.parse_releases(rel_text or ""), settings.iteration_root,
                                         project.main_branch)
    new_rel = devops_map.splice_versions(rel_text, section)
    if new_rel != rel_text:
        _atomic(releases_path, new_rel)
        changed = True
    cache = {i["id"]: i for i in items}  # the batch call expands all; a missing "relations" means none
    for item in items:
        try:
            _write_context(state_dir, project.name, item["id"], client, settings, cache, item.get("comments") or [])
        except Exception as e:  # the context of one ticket must not break the mirror
            notes.append(f"context-failed:T-{item['id']}:{type(e).__name__}")
            if getattr(e, "status", None) in (401, 403):
                break  # sign-in problem: further tickets would fail the same way
    _prune_context(state_dir, project.name, {i["id"] for i in items})
    applied = _evidence_revs(project.folder) if project.folder else {}
    for item in items:
        if not any(devops_map.MARKER in str(c.get("text") or "") for c in item.get("comments") or []
                   if isinstance(c, dict)):
            continue
        try:
            note = _criteria_note(item, settings, client, applied)
        except Exception as e:  # the check of one ticket must not break the mirror
            notes.append(f"criteria-check-failed:T-{item['id']}:{type(e).__name__}")
            if getattr(e, "status", None) in (401, 403):
                break
            continue
        if note:
            notes.append(note)
    return PullResult(changed, len(rows), notes)
