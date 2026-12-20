"""Wake triggers: what makes the supervisor run. Fixed words and ids only, never free text.

collect_triggers() reads and computes, it changes nothing on disk. commit_triggers() first
adopts the triggers into supervisor/triggers.json and only then advances markers/wake.json,
so a failed write leaves everything to be found again by the next run.
"""
import json
import os
import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import approvals, devops_pr, devops_pull, events, start_files, train
from .devops_client import DevopsError
from .config import ServerConfig
from .projects import Project, main_only
from .supervisor import triggers_lock
from .wave_plan import parse_wave_plan

READER = "wake"
DEBOUNCE = timedelta(hours=6)
MEMORY_GAP = timedelta(minutes=20)  # a waiting row may find the room taken again: try again soon, not after 6 h
DEBOUNCED_STATES = ("done", "blocked")
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
WAIT_FILES = ("brake.json", "slots.json")
STATE_KEYS = ("rows", "seen", "last_safety", "no_start_file", "file_asked")


class Triggers(list):
    """Trigger ids plus the marker state to write once they are adopted."""

    pending: dict
    notices: list  # (project, sanitized short cell) of approved rows that cannot become a trigger
    train_marks: dict  # new markers/train.json content
    train_notices: list  # (project, level, title, text) for skipped / missed train dates
    devops_prs: dict  # project -> new watched-PR store (only projects that were queried successfully)
    devops_queried: dict  # project -> PR IDs that were in the store when it was queried
    devops_wake: list  # (project, ok) of every wake-up query; commit updates the wake_failures counter
    brake_gone: list  # keys of markers/brake.json and slots.json whose row left the plan; commit removes them


def _stamp(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime(TIME_FORMAT)


def _parse(value) -> datetime | None:
    try:
        return datetime.strptime(value, TIME_FORMAT).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _approved_rows(project: Project) -> dict[str, str] | None:
    """{row hash: short} of approved rows; None if the plan cannot be read."""
    try:
        text = (Path(project.folder) / project.wave_plan).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return {r.row_hash: r.short for r in parse_wave_plan(text) if r.approved}


def _start_file_triggers(project: Project, state_dir: Path, evs: list[dict], lacking: dict, asked: dict, add) -> None:
    """Wake for start files: `start-file:<short>` once for a requested row without one, and `approved:<short>`
    again when the file of an approved row that never started appears later.

    `lacking` ({project/hash: true}, approved rows without a file) and `asked` (requested rows already reported)
    are the marker entries of all projects; those of rows that left the plan are dropped."""
    prefix = f"{project.name}/"
    try:
        text = (Path(project.folder) / project.wave_plan).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    rows = parse_wave_plan(text)
    keys = {prefix + r.row_hash for r in rows}
    for marks in (lacking, asked):
        for key in [k for k in marks if k.startswith(prefix) and k not in keys]:
            del marks[key]
    requested = {a["short"] for a in approvals.open_approvals(project, evs, state_dir)}
    for row in rows:
        key, short = prefix + row.row_hash, row.short.lower()
        if not events.valid_id(short):
            continue
        ready = not start_files.problem(state_dir, project.name, row.short)
        if row.approved:
            if approvals.started(evs, row.short) is not None:
                lacking.pop(key, None)
            elif not ready:
                lacking[key] = True
            elif lacking.pop(key, None):
                add(f"approved:{short}", False)
        elif ready:
            asked.pop(key, None)
        elif row.short in requested and key not in asked:
            asked[key] = True
            add(f"start-file:{short}", False)


def _gap(trigger: str) -> timedelta:
    return MEMORY_GAP if trigger.startswith("memory:") else DEBOUNCE


def _plan_hosts(project: Project) -> dict[str, str] | None:
    """{short in lower case, as strands are named: server cell} of all rows of the wave plan (any approval);
    None if the plan cannot be read."""
    try:
        text = (Path(project.folder) / project.wave_plan).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return {r.short.lower(): r.server for r in parse_wave_plan(text)}


def _memory_triggers(project, marks: dict, roomy: set[str], own: str, found, add) -> None:
    """`memory:<short>` for rows waiting for memory or a slot while a host they may use has both; drops marks of rows
    no longer in the plan. A slot can become free without a done report: a workbench answers again.

    Nothing is written here: the stale keys go to found.brake_gone and commit_triggers removes them.
    """
    prefix = f"{project.name}/"
    mine = [k for k in marks if k.startswith(prefix)]
    if not mine:
        return
    hosts = _plan_hosts(project)
    if hosts is None:
        return
    for key in sorted(mine):
        short = key[len(prefix):]
        if short.lower() not in hosts:
            found.brake_gone.append(key)
            continue
        here = main_only(project) or short.lower().startswith(train.TRAIN_PREFIX)
        wanted = own if here else hosts[short.lower()]
        if (wanted in roomy if wanted else roomy) and events.valid_id(short.lower()):
            add(f"memory:{short.lower()}", True)


def _devops_triggers(project: Project, state_dir: Path, client_for, found, add) -> None:
    """`devops-pr:<project>:<pr id>:<event>` for the watched pull requests; the new store goes to found.devops_prs."""
    prs = devops_pr.load_prs(state_dir, project.name)
    if not prs or not events.valid_id(project.name):
        return
    try:
        client = client_for(project)
    except Exception:  # settings problem: counted
        found.devops_wake.append((project.name, False))
        return
    if client is None:
        return
    new_store, fired, failed = {}, [], False
    for pr_id, prev in sorted(prs.items(), key=lambda kv: int(kv[0])):
        try:
            if client.pr(int(pr_id)).get("status") in ("completed", "abandoned"):
                continue  # leaves the store
            st = devops_pr.status(client, int(pr_id))
            now_state = devops_pr.snapshot(st, client.s.owner_id)
        except DevopsError as e:
            if str(e).endswith("HTTP 404"):
                continue  # the PR is gone: leaves the store
            failed = True
            new_store[pr_id] = prev  # keeps its old state
            continue
        except Exception:  # unexpected answer: this PR keeps its state, the others go on
            failed = True
            new_store[pr_id] = prev
            continue
        if prev.get("source_branch"):
            now_state["source_branch"] = prev["source_branch"]
        new_store[pr_id] = now_state
        names = devops_pr.new_events(prev, st)
        if now_state["owner_vote"] != prev.get("owner_vote", 0):
            names.append("owner-vote")
        fired += [f"devops-pr:{project.name}:{int(pr_id)}:{n}" for n in names]
    found.devops_wake.append((project.name, not failed))  # one count per project run
    found.devops_prs[project.name] = new_store
    found.devops_queried[project.name] = set(prs)
    for trigger in fired:
        add(trigger, False)


def collect_triggers(cfg: ServerConfig, projects: list[Project], state_dir: Path, now: datetime,
                     devops_client_for: Callable[[Project], object | None] = lambda p: None) -> Triggers:
    state_dir = Path(state_dir)
    stored = _load(state_dir / "markers" / f"{READER}.json")
    offsets = events.load_marker(state_dir, READER)
    rows: dict[str, bool] = dict(stored["rows"]) if isinstance(stored.get("rows"), dict) else {}
    seen = {k: v for k, v in (stored.get("seen") or {}).items()
            if isinstance(stored.get("seen"), dict) and (t := _parse(v)) and now - t < _gap(k)}
    lacking, asked = ({k: True for k in stored[name]} if isinstance(stored.get(name), dict) else {}
                      for name in ("no_start_file", "file_asked"))
    found = Triggers()
    found.notices = []
    found.train_notices = []
    found.brake_gone = []
    found.devops_prs = {}
    found.devops_queried = {}
    found.devops_wake = []
    train_marks = train.load_marker(state_dir)
    new_offsets = dict(offsets)
    wait_marks = {k: v for name in WAIT_FILES
                  for k, v in events.load_json(state_dir / "markers" / name).items() if v is True}
    roomy = {name for name, h in events.load_json(state_dir / "markers" / "hosts.json").items()
             if isinstance(h, dict) and h.get("ok") is True and h.get("slot") is not False}

    def add(trigger: str, debounce: bool) -> None:
        if trigger in found or (debounce and trigger in seen):
            return
        found.append(trigger)
        if debounce:
            seen[trigger] = _stamp(now)

    for project in projects:
        evs, new_offsets[project.name] = events.read(state_dir, project.name, offsets.get(project.name, 0))
        if not project.supervisor:
            continue
        for e in evs:
            strand, kind = e.get("strand"), e.get("kind")
            if kind in ("start", "delivered") or (kind == "report" and e.get("state") not in DEBOUNCED_STATES):
                for state in DEBOUNCED_STATES:  # the strand works again: its next done or blocked is a new one
                    seen.pop(f"{state}:{strand}", None)
            if strand == "supervisor" and kind not in ("answer", "local_result"):  # written by the human / the laptop
                continue
            if kind == "report" and e.get("state") in DEBOUNCED_STATES and events.valid_id(strand):
                add(f"{e['state']}:{strand}", True)
            elif kind == "answer" and events.valid_id(e.get("question_id")):
                qid = e["question_id"]
                if project.train and train.QID_RE.match(qid):  # train answers wake only when unclear
                    state = (train_marks.get(project.name, {}).get("questions", {}).get(qid) or {}).get("state")
                    if state != "unclear":
                        continue
                add(f"answer:{qid}", False)
            elif kind == "local_result" and events.valid_id(e.get("request_id")):
                add(f"local:{e['request_id']}", False)
            elif kind == "note" and e.get("to") == "supervisor" and events.valid_id(e.get("id")):
                add(f"note:{e['id']}", False)
            elif kind == "follow_up_due" and events.valid_id(e.get("follow_up_id")):
                add(f"follow-up:{e['follow_up_id']}", False)
            elif (kind == "review" and e.get("status") == "accepted" and events.valid_id(strand)
                  and isinstance(e.get("round"), int)):
                add(f"review:{strand}:{e['round']}", False)
            elif kind == "approval" and e.get("decision") == "rejected" and isinstance(e.get("short"), str):
                if events.valid_id(e["short"].lower()):
                    add(f"rejected:{e['short'].lower()}", False)
                else:
                    found.notices.append((project.name, re.sub(r"[^A-Za-z0-9 _.-]", "?", e["short"])[:40],
                                          "The rejection of the row"))
            elif kind == "stall" and events.valid_id(strand):
                add(f"stall:{strand}", True)
        due = train.check(project, train_marks, now)
        if due is not None:
            first = project.name not in train_marks  # first sighting (train just switched on)
            entry = train_marks.setdefault(project.name, {})
            entry.setdefault("dates", {})[due.date] = due.kind
            entry.setdefault("questions", {})
            if due.kind == "due":
                add(f"train:{due.date}", False)
            elif not (first and due.kind == "missed"):  # a first missed date is recorded silently
                level = "info" if due.kind == "skipped" else "warning"
                found.train_notices.append((project.name, level, f"Train {due.date} {due.kind}",
                                            f"The train cut-off of {due.date} was {due.kind}; no train question was asked."))
        _memory_triggers(project, wait_marks, roomy, getattr(cfg, "name", ""), found, add)
        if project.ticket_source == "azure-devops" and getattr(cfg, "role", "") == "main":
            _devops_triggers(project, state_dir, devops_client_for, found, add)
        _start_file_triggers(project, state_dir, events.read(state_dir, project.name)[0], lacking, asked, add)
        approved = _approved_rows(project)
        if approved is None:
            continue
        for row_hash, short in sorted(approved.items(), key=lambda kv: kv[1]):
            key = f"{project.name}/{row_hash}"
            if key in rows:
                continue
            if events.valid_id(short.lower()):
                rows[key] = True
                add(f"approved:{short.lower()}", False)
            else:  # remembered with False so the warning comes once per row hash
                rows[key] = False
                found.notices.append((project.name, re.sub(r"[^A-Za-z0-9 _.-]", "?", short)[:40],
                                      "The approval of the row"))

    last = _parse(stored.get("last_safety"))
    last_safety = stored.get("last_safety") if last else None
    if any(p.supervisor for p in projects) and (last is None or now - last >= timedelta(hours=cfg.safety_pass_hours)):
        add("safety", False)
        last_safety = _stamp(now)

    found.train_marks = train_marks
    found.pending = {**new_offsets, "rows": rows, "seen": seen, "no_start_file": lacking, "file_asked": asked}
    if last_safety:
        found.pending["last_safety"] = last_safety
    return found


def commit_triggers(state_dir: Path, triggers: Triggers, now: datetime | None = None) -> None:
    """Adopt triggers into supervisor/triggers.json, then advance the marker. Raises OSError on failure."""
    state_dir = Path(state_dir)
    path = state_dir / "supervisor" / "triggers.json"
    when = now or datetime.now(timezone.utc)
    since = _stamp(when)
    with triggers_lock(state_dir):  # shared with the supervisor's writes
        data = _load(path)
        open_items = [i for i in data.get("open", []) if isinstance(i, dict) and "id" in i]
        known = {i["id"] for i in open_items}
        for trigger in triggers:
            if trigger not in known:
                open_items.append({"id": trigger, "since": since, "tries": 0})
                known.add(trigger)
        data["open"] = open_items
        data.setdefault("parked", [])
        data.setdefault("last_run", None)
        _atomic(path, data)
    for project, short, what in triggers.notices:
        events.append(state_dir, project, {
            "kind": "notice", "strand": "server", "level": "warning", "title": "wave plan row skipped",
            "text": f"{what} with short {short!r} has no valid id (a-z, 0-9, hyphens) and starts nothing."}, when)
    for project, level, title, text in triggers.train_notices:
        events.append(state_dir, project, {"kind": "notice", "strand": "server", "level": level,
                                           "title": title, "text": text}, when)
    if triggers.train_marks:
        train.save_marker(state_dir, triggers.train_marks)
    if triggers.brake_gone:  # re-read: pick-host may have changed the marker since collect
        for name in WAIT_FILES:
            path = state_dir / "markers" / name
            marker = events.load_json(path)
            if [k for k in triggers.brake_gone if marker.pop(k, None) is not None]:
                events.save_json(path, marker)
    _commit_devops(state_dir, triggers)
    _atomic(state_dir / "markers" / f"{READER}.json", triggers.pending)


def _commit_devops(state_dir: Path, triggers: Triggers) -> None:
    for name, store in getattr(triggers, "devops_prs", {}).items():
        queried = getattr(triggers, "devops_queried", {}).get(name, set(store))
        devops_pr.merge_prs(state_dir, name, queried, store)
    for name, ok in getattr(triggers, "devops_wake", []):
        devops_pull.update_wake_health(state_dir, name, ok)


def fast_forward(cfg: ServerConfig, projects: list[Project], state_dir: Path, now: datetime) -> None:
    """Set all wake markers to now without raising triggers; afterwards only new things wake."""
    triggers = collect_triggers(cfg, projects, state_dir, now)
    pending = dict(triggers.pending)
    pending["last_safety"] = _stamp(now)
    pending["file_asked"] = {}  # a requested row without a start file must still ask for it
    if triggers.train_marks:
        train.save_marker(state_dir, triggers.train_marks)
    _commit_devops(Path(state_dir), triggers)
    _atomic(Path(state_dir) / "markers" / f"{READER}.json", pending)
