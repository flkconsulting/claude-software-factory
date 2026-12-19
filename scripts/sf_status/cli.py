"""Command line entry point; each subcommand registers itself in COMMANDS."""
import argparse
import getpass
import json
import os
import re
import sys
from datetime import datetime, timezone
from dataclasses import fields
from pathlib import Path
from typing import Callable

from . import approvals, brake, budget, checks, cleanup, collect, devops_cli, dockerroot, effects, events, export, launch, nudge, page, pickup, plan_push, planning, prepare, projects, render, review, slots, supervisor, train, wake
from .config import DEFAULT_STATE_DIR, ServerConfig, Workbench, load_server_config
from .page.config import PAGE_MODELS, SLUG_RE, load_page_config
from .planning import load_releases, load_tickets


def _config() -> ServerConfig | None:
    """Server config, or None after one stderr line when the home folder is unknown."""
    try:
        return load_server_config()
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return None


def _add_config(sub) -> None:
    p = sub.add_parser("config", help="print one server setting")
    p.add_argument("key", choices=[f.name for f in fields(ServerConfig)])


def _run_config(args: argparse.Namespace) -> int:
    cfg = _config()
    if cfg is None:
        return 1
    value = getattr(cfg, args.key)
    print(str(value).lower() if isinstance(value, bool) else value)
    return 0


# ---- event commands -------------------------------------------------------

def _common(p, strand_required: bool = True) -> None:
    p.add_argument("--project", required=True)
    if strand_required:
        p.add_argument("--strand", required=True)


def _text(p, required: bool = True) -> None:
    p.add_argument("text", nargs=None if required else "?")


def _registered(state_dir: Path, name: str) -> bool:
    if any(p.name == name for p in projects.load(state_dir)):
        return True
    print(f"sf-status: project {name!r} is not registered (sf-status project add)", file=sys.stderr)
    return False


def _emit(args, event: dict, reserved_check: bool = True) -> dict | int:
    """Append an event; returns the stored event or an exit code."""
    cfg = _config()
    if cfg is None:
        return 1
    state_dir = cfg.state_dir
    if not _registered(state_dir, args.project):
        return 1
    strand = event["strand"]
    if reserved_check and strand == "supervisor" and os.environ.get("SF_SOURCE") != "supervisor":
        print("sf-status: strand id 'supervisor' is reserved for the supervisor", file=sys.stderr)
        return 2
    if reserved_check and strand == projects.SYSTEM_STRAND:
        print(f"sf-status: strand id '{projects.SYSTEM_STRAND}' is reserved", file=sys.stderr)
        return 2
    try:
        return events.append(state_dir, args.project, event)
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"sf-status: cannot write event: {e}", file=sys.stderr)
        return 1


def _finish(result) -> int:
    return result if isinstance(result, int) else 0


def _add_source(p, choices=events.SOURCES, more: str = "") -> None:
    p.add_argument("--source", choices=choices, default="cli",
                   help=f"channel of the action (default cli; the watcher sends watcher{more})")


def _with_source(ev: dict, args) -> dict:
    """Store the channel only when it is not the plain command line."""
    if args.source != "cli":
        ev["source"] = args.source
    return ev


def _ignored(args, target: str, source: str, reason: str) -> int:
    """First action wins: record that a later decision was ignored; always returns 1."""
    print(f"sf-status: {target}: {reason}; ignored", file=sys.stderr)
    _emit(args, {"kind": "ignored", "strand": projects.SYSTEM_STRAND, "target": target, "reason": reason,
                 "source": source}, reserved_check=False)
    return 1


def _add_report(sub) -> None:
    p = sub.add_parser("report", help="report the state of a strand")
    _common(p)
    p.add_argument("--state", required=True)
    p.add_argument("--progress", type=int)
    p.add_argument("--branch")
    p.add_argument("--waiting-for", dest="waiting_for")
    _text(p)


def _run_report(args) -> int:
    ev = {"kind": "report", "strand": args.strand, "state": args.state, "text": args.text}
    for name in ("progress", "branch", "waiting_for"):
        if getattr(args, name) is not None:
            ev[name] = getattr(args, name)
    return _finish(_emit(args, ev))


def _add_start(sub) -> None:
    p = sub.add_parser("start", help="announce that a strand started")
    _common(p)
    p.add_argument("--topic", required=True)
    p.add_argument("--wave")
    p.add_argument("--order", type=int)
    _text(p)


def _run_start(args) -> int:
    ev = {"kind": "start", "strand": args.strand, "topic": args.topic, "text": args.text}
    if args.wave is not None:
        ev["wave"] = args.wave
    if args.order is not None:
        ev["order"] = args.order
    return _finish(_emit(args, ev))


def _add_question(sub) -> None:
    p = sub.add_parser("question", help="ask a question; prints the question id")
    _common(p)
    p.add_argument("--nr", type=int, required=True)
    p.add_argument("--background", required=True)
    p.add_argument("--recommendation", required=True)
    p.add_argument("text", metavar="question")


def _run_question(args) -> int:
    if args.nr < 1:
        print("sf-status: --nr must be at least 1", file=sys.stderr)
        return 2
    qid = f"{args.strand}-{args.nr}"
    cfg = _config()
    if cfg is None:
        return 1
    state_dir = cfg.state_dir
    if _registered(state_dir, args.project):
        try:
            history, _ = events.read(state_dir, args.project)
        except ValueError as e:
            print(f"sf-status: {e}", file=sys.stderr)
            return 2
        if any(e.get("kind") == "question" and e.get("id") == qid for e in history):
            print(f"sf-status: question {qid!r} was already asked in project {args.project!r}",
                  file=sys.stderr)
            return 1
    ev = {"kind": "question", "strand": args.strand, "id": qid, "question": args.text,
          "background": args.background, "recommendation": args.recommendation}
    result = _emit(args, ev)
    if isinstance(result, int):
        return result
    print(qid)
    return 0


def _add_answer(sub) -> None:
    p = sub.add_parser("answer", help="answer an open question")
    _common(p, strand_required=False)
    p.add_argument("--id", required=True)
    _add_source(p)
    _text(p)


def _run_answer(args) -> int:
    cfg = _config()
    if cfg is None:
        return 1
    state_dir = cfg.state_dir
    if not _registered(state_dir, args.project):
        return 1
    try:
        history, _ = events.read(state_dir, args.project)
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 2
    if train.QID_RE.match(args.id) and os.environ.get("SF_SOURCE") == "supervisor":
        print("sf-status: answers to train questions come from the human, never from the supervisor", file=sys.stderr)
        return 2
    question = events.open_questions(history).get(args.id)
    if question is None and any(e.get("kind") == "question" and e.get("id") == args.id for e in history):
        return _ignored(args, f"question:{args.id}", args.source, "already answered")
    if question is None:
        print(f"sf-status: no open question {args.id!r} in project {args.project!r}", file=sys.stderr)
        return 1
    ev = {"kind": "answer", "strand": question["strand"], "question_id": args.id, "text": args.text}
    return _finish(_emit(args, _with_source(ev, args), reserved_check=False))


def _add_task(sub) -> None:
    p = sub.add_parser("task", help="record a task for the human, or mark one done")
    _common(p)
    p.add_argument("--id")
    p.add_argument("--why")
    p.add_argument("--done", metavar="ID")
    p.add_argument("--priority", choices=events.PRIORITIES)
    p.add_argument("--link", help="https:// link shown with the task")
    p.add_argument("--link-text", dest="link_text", help="text of the link")
    _add_source(p)
    _text(p, required=False)


def _task_done(history: list[dict], task_id: str) -> bool:
    """True if the task was recorded and has been marked done since."""
    done: dict[str, bool] = {}
    for e in history:
        if e.get("kind") == "task":
            done[e.get("id")] = False
        elif e.get("kind") == "task_done" and e.get("id") in done:
            done[e["id"]] = True
    return done.get(task_id, False)


def _run_task(args) -> int:
    if args.done is not None:
        got = _local_history(args)
        if isinstance(got, int):
            return got
        if _task_done(got[1], args.done):
            return _ignored(args, f"task:{args.done}", args.source, "already done")
        ev = _with_source({"kind": "task_done", "strand": args.strand, "id": args.done}, args)
        # Closing a recorded task of that strand is the human's step, also for the supervisor's tasks.
        recorded = any(e.get("kind") == "task" and e.get("id") == args.done and e.get("strand") == args.strand
                       for e in got[1])
        return _finish(_emit(args, ev, reserved_check=not recorded))
    else:
        if not (args.id and args.why and args.text):
            print("sf-status: task needs --id, --why and a title (or --done ID)", file=sys.stderr)
            return 2
        ev = {"kind": "task", "strand": args.strand, "id": args.id, "title": args.text, "why": args.why}
        for name in ("priority", "link", "link_text"):
            if getattr(args, name) is not None:
                ev[name] = getattr(args, name)
    return _finish(_emit(args, ev))


def _add_notice(sub) -> None:
    p = sub.add_parser("notice", help="leave a notice for the human")
    _common(p)
    p.add_argument("--level", required=True)
    p.add_argument("--title", required=True)
    _text(p)


def _run_notice(args) -> int:
    ev = {"kind": "notice", "strand": args.strand, "level": args.level, "title": args.title,
          "text": args.text}
    return _finish(_emit(args, ev))


def _add_dismiss(sub) -> None:
    p = sub.add_parser("dismiss", help="dismiss notices on the board (the event file keeps them)")
    p.add_argument("--project", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--time", help="time of the notice (ISO, as shown on the board)")
    g.add_argument("--strand", help="dismiss all shown notices of this strand")
    g.add_argument("--all", action="store_true", help="dismiss all shown notices of the project")
    p.add_argument("--title", help="with --time: title, to tell notices of the same time apart")
    p.add_argument("--by", help="who dismisses (default: $SF_SOURCE, else the login name)")
    _add_source(p)


def _login_name() -> str:
    try:
        return getpass.getuser() or "unknown"
    except (OSError, KeyError):
        return "unknown"


def _run_dismiss(args) -> int:
    if args.title is not None and args.time is None:
        print("sf-status: --title only goes with --time", file=sys.stderr)
        return 2
    by = args.by or os.environ.get("SF_SOURCE") or _login_name()
    cfg = _config()
    if cfg is None:
        return 1
    if not _registered(cfg.state_dir, args.project):
        return 1
    try:
        history, _ = events.read(cfg.state_dir, args.project)
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 2
    cutoff = collect.cutoff_iso(datetime.now(timezone.utc).timestamp())
    shown = collect.shown_notices(collect.sort_events(history), cutoff)
    if args.time is not None:
        hits = [n for n in shown if n.get("time") == args.time
                and (args.title is None or n.get("title") == args.title)]
        if not hits and any(e.get("kind") == "dismiss" and e.get("notice_time") == args.time
                            and (args.title is None or e.get("notice_title") == args.title) for e in history):
            return _ignored(args, f"notice:{args.time}", args.source, "already dismissed")
        if not hits:
            print(f"sf-status: no shown notice at {args.time!r}"
                  + (f" with title {args.title!r}" if args.title else "") + f" in project {args.project!r}",
                  file=sys.stderr)
            return 1
        if len({n.get("title") for n in hits}) == 1:
            hits = hits[:1]  # one dismissal covers all notices of this time and title
        if len(hits) > 1:
            print(f"sf-status: {len(hits)} notices at {args.time!r}; add --title to pick one:", file=sys.stderr)
            for n in hits:
                print(f"  {n.get('title')}", file=sys.stderr)
            return 2
    elif args.strand is not None:
        hits = [n for n in shown if n.get("strand") == args.strand]
    else:
        hits = list(shown)
    if not hits:
        print(f"sf-status: no shown notice to dismiss in project {args.project!r}", file=sys.stderr)
        return 1
    for n in hits:
        ev = {"kind": "dismiss", "strand": n["strand"], "notice_time": n["time"], "notice_title": n["title"],
              "by": by}
        result = _emit(args, _with_source(ev, args), reserved_check=False)
        if isinstance(result, int):
            return result
        print(f"{n['time']} {n['title']}")
    return 0


def _add_note(sub) -> None:
    p = sub.add_parser("note", help="leave a note on the board, or for the supervisor (--to supervisor)")
    _common(p)
    p.add_argument("--to", choices=("supervisor",), help="deliver to the supervisor; prints the note id")
    _add_source(p)
    _text(p)


def _note_id(history: list[dict]) -> str:
    """n<UTC time as YYYYmmddHHMMSS>, with -2, -3 ... when the id is taken."""
    base = "n" + effects.now().strftime("%Y%m%d%H%M%S")
    taken = {e.get("id") for e in history if e.get("kind") == "note"}
    candidate, n = base, 1
    while candidate in taken:
        n += 1
        candidate = f"{base}-{n}"
    return candidate


def _run_note(args) -> int:
    ev = _with_source({"kind": "note", "strand": args.strand, "text": args.text}, args)
    if args.to is None:
        return _finish(_emit(args, ev))
    got = _local_history(args)
    if isinstance(got, int):
        return got
    cfg, history = got
    project = _project(args.project, Path(cfg.state_dir))
    if project is None:
        return 1
    if not project.supervisor:
        print(f"sf-status: project {args.project!r} has no supervisor; --to supervisor is refused",
              file=sys.stderr)
        return 1
    ev.update(to=args.to, id=_note_id(history))
    result = _emit(args, ev)
    if isinstance(result, int):
        return result
    print(ev["id"])
    return 0


def _add_reply(sub) -> None:
    p = sub.add_parser("reply", help="answer a note of the human (supervisor only); shown on the phone page")
    _common(p, strand_required=False)
    p.add_argument("--note", required=True, help="id of the note, as in the trigger note:<id>")
    _text(p)


def _run_reply(args) -> int:
    got = _local_history(args)
    if isinstance(got, int):
        return got
    if not any(e.get("kind") == "note" and e.get("to") == "supervisor" and e.get("id") == args.note for e in got[1]):
        print(f"sf-status: no note {args.note!r} to the supervisor in project {args.project!r}", file=sys.stderr)
        return 1
    return _finish(_emit(args, {"kind": "reply", "strand": "supervisor", "note_id": args.note, "text": args.text}))


def _add_quota(sub) -> None:
    p = sub.add_parser("quota", help="set the quota line of the board (or clear it)")
    _common(p)
    p.add_argument("--clear", action="store_true")
    p.add_argument("text", nargs="?")


def _run_quota(args) -> int:
    if args.clear == (args.text is not None):
        print("sf-status: quota needs either TEXT or --clear", file=sys.stderr)
        return 2
    return _finish(_emit(args, {"kind": "quota", "strand": args.strand, "text": "" if args.clear else args.text}))


def _add_tomorrow(sub) -> None:
    p = sub.add_parser("tomorrow", help="set the plan lines for tomorrow (1 to 6)")
    _common(p)
    p.add_argument("lines", nargs="+", metavar="LINE")


def _run_tomorrow(args) -> int:
    if len(args.lines) > events.TOMORROW_LINES:
        print(f"sf-status: at most {events.TOMORROW_LINES} lines", file=sys.stderr)
        return 2
    return _finish(_emit(args, {"kind": "tomorrow", "strand": args.strand, "lines": list(args.lines)}))


def _add_follow_up(sub) -> None:
    p = sub.add_parser("follow-up", help="register a follow-up step for a strand (needs server.nudge)")
    _common(p)
    p.add_argument("--id", required=True)
    p.add_argument("--on", required=True, choices=events.FOLLOW_UP_ON)
    p.add_argument("--who", required=True, choices=events.FOLLOW_UP_WHO)
    p.add_argument("step")


def _run_follow_up(args) -> int:
    got = _local_history(args)
    if isinstance(got, int):
        return got
    cfg, history = got
    if not cfg.nudge:
        print("sf-status: follow-ups need server.nudge true", file=sys.stderr)
        return 1
    if any(e.get("kind") == "follow_up" and e.get("id") == args.id for e in history):
        print(f"sf-status: follow-up {args.id!r} already exists in project {args.project!r}", file=sys.stderr)
        return 1
    ev = {"kind": "follow_up", "strand": args.strand, "id": args.id, "on": args.on, "step": args.step,
          "who": args.who}
    return _finish(_emit(args, ev))


BY_RE = re.compile(r"^[A-Za-z][A-Za-z .-]{0,39}$")


def _add_review(sub) -> None:
    p = sub.add_parser("review", help="image review rounds: request, show an image, decide")
    rsub = p.add_subparsers(dest="review_command", required=True)
    r = rsub.add_parser("request", help="start a review round with PNG images; prints the round")
    _common(r)
    r.add_argument("--title", required=True)
    r.add_argument("--image", action="append", required=True, metavar="FILE")
    r.add_argument("--caption", action="append", required=True)
    i = rsub.add_parser("image", help="write one image of a round to stdout")
    _common(i)
    i.add_argument("--round", type=int, required=True)
    i.add_argument("--name", required=True)
    d = rsub.add_parser("decide", help="accept a round or send remarks (human only)")
    _common(d)
    d.add_argument("--round", type=int, required=True)
    d.add_argument("--status", required=True, choices=events.REVIEW_STATUSES)
    d.add_argument("--remarks", help='JSON {"general": "...", "images": {"01.png": "..."}}')
    _add_source(d)


def _run_review(args) -> int:
    if args.review_command == "decide" and os.environ.get("SF_SOURCE") == "supervisor":
        print("sf-status: image review decisions come from the human, never from the supervisor", file=sys.stderr)
        return 2
    cfg = _config()
    if cfg is None:
        return 1
    state_dir = Path(cfg.state_dir)
    if not _registered(state_dir, args.project):
        return 1
    try:
        if args.review_command == "request":
            if len(args.image) != len(args.caption):
                print("sf-status: give one --caption per --image", file=sys.stderr)
                return 2
            if args.strand in ("supervisor", projects.SYSTEM_STRAND):
                print(f"sf-status: strand id {args.strand!r} is reserved", file=sys.stderr)
                return 2
            stored = review.request(state_dir, args.project, args.strand, args.title,
                                    [(Path(f), c) for f, c in zip(args.image, args.caption)],
                                    datetime.now(timezone.utc))
            print(stored["round"])
            return 0
        if args.review_command == "image":
            data = review.image_bytes(state_dir, args.project, args.strand, args.round, args.name)
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
            return 0
        remarks = None
        if args.remarks is not None:
            try:
                remarks = json.loads(args.remarks)
            except ValueError:
                print("sf-status: --remarks is not valid JSON", file=sys.stderr)
                return 2
            if not isinstance(remarks, dict):
                print("sf-status: --remarks must be a JSON object", file=sys.stderr)
                return 2
        reason = review.decide(state_dir, args.project, args.strand, args.round, args.status, remarks,
                               args.source, datetime.now(timezone.utc))
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 1 if args.review_command == "image" or "no review round" in str(e) else 2
    except OSError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 1
    if reason is not None:
        return _ignored(args, f"review:{args.strand}:{args.round}", args.source, reason)
    return 0


def _add_approval(sub) -> None:
    p = sub.add_parser("approval", help="approvals of wave-plan rows: ask (supervisor), decide (human)")
    asub = p.add_subparsers(dest="approval_command", required=True)
    r = asub.add_parser("request", help="ask the human to approve a wave-plan row; WHY says why")
    _common(r)
    r.add_argument("--short", required=True)
    _text(r)
    d = asub.add_parser("decide", help="approve or reject a row (human only)")
    d.add_argument("--project", required=True)
    d.add_argument("--short", required=True)
    d.add_argument("--decision", required=True, choices=events.DECISIONS)
    d.add_argument("--by", default="human", help="who decides (default human)")
    _add_source(d, events.APPROVAL_SOURCES, "; chat: TEXT is the human's message, word for word")
    _text(d, required=False)


def _run_approval(args) -> int:
    decide = args.approval_command == "decide"
    if decide and os.environ.get("SF_SOURCE") == "supervisor":
        print("sf-status: approval decisions come from the human, never from the supervisor", file=sys.stderr)
        return 2
    if not events.SHORT_RE.fullmatch(args.short):
        print(f"sf-status: invalid short: {args.short!r}", file=sys.stderr)
        return 2
    if decide and not BY_RE.fullmatch(args.by):
        print(f"sf-status: invalid --by: {args.by!r}", file=sys.stderr)
        return 2
    if decide and args.decision == "rejected" and not args.text:
        print("sf-status: a rejection needs a text", file=sys.stderr)
        return 2
    if decide and args.text is not None and len(args.text.encode("utf-8")) > 3000:
        print("sf-status: the text is longer than 3000 bytes (UTF-8)", file=sys.stderr)
        return 2
    if decide and args.source == "chat":
        if os.environ.get("SF_STRAND"):
            print("sf-status: a strand never records an approval; only the human's own chat session does", file=sys.stderr)
            return 2
        if not (args.text or "").strip():
            print("sf-status: --source chat needs the human's words as quote", file=sys.stderr)
            return 2
    if not decide and args.strand in ("supervisor", projects.SYSTEM_STRAND):
        print(f"sf-status: strand id {args.strand!r} is reserved", file=sys.stderr)
        return 2
    cfg = _config()
    if cfg is None:
        return 1
    state_dir = Path(cfg.state_dir)
    project = _project(args.project, state_dir)
    if project is None:
        return 1
    now = datetime.now(timezone.utc)
    try:
        if not decide:
            approvals.request(state_dir, project, args.short, args.text, args.strand, now)
            return 0
        if args.decision == "approved":
            result = approvals.grant(state_dir, project, args.short, args.by, args.source, now, args.text)
        else:
            result = approvals.reject(state_dir, project, args.short, args.text, args.by, args.source, now)
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 1
    if result is None:
        return 0
    if result.startswith("error: "):
        print(f"sf-status: {result[7:]}", file=sys.stderr)
        return 1
    return _ignored(args, f"approval:{args.short}", args.source, result)


def _add_attention(sub) -> None:
    p = sub.add_parser("attention", help="print what needs the human as JSON (from the last run)")
    p.add_argument("--project", help="only this project")


def _run_attention(args) -> int:
    cfg = _config()
    if cfg is None:
        return 1
    path = Path(cfg.state_dir) / "attention.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"sf-status: cannot read {path}: {e}", file=sys.stderr)
        return 1
    if args.project is not None:
        data = {k: [i for i in v if isinstance(i, dict) and i.get("project") == args.project]
                for k, v in data.items() if isinstance(v, list)}
    print(json.dumps(data, ensure_ascii=False, indent=1))
    return 0


def _add_machines(sub) -> None:
    p = sub.add_parser("maschinen", help="print memory, load and strands per host (from machines.json of the last run)")
    p.add_argument("--json", action="store_true", help="print machines.json as it is")


def _run_machines(args) -> int:
    cfg = _config()
    if cfg is None:
        return 1
    path = Path(cfg.state_dir) / "machines.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        print("sf-status: no machines.json yet (strand_view off or no run)", file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        print(f"sf-status: cannot read {path}: {e}", file=sys.stderr)
        return 1
    if not isinstance(data, dict):
        print(f"sf-status: {path} has an unexpected shape", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=1))
    else:
        print(render.machines_text(data, datetime.now(timezone.utc)))
    return 0


def _filter_project(data, project: str):
    """Keep only the items of one project in every list of data (recursing into dicts)."""
    if isinstance(data, dict):
        return {k: _filter_project(v, project) if isinstance(v, (list, dict)) else v for k, v in data.items()}
    return [i for i in data if isinstance(i, dict) and i.get("project") == project]


def _add_watch(sub) -> None:
    p = sub.add_parser("watch", help="read-only output for the Software-Factory-Watcher")
    wsub = p.add_subparsers(dest="watch_command", required=True)
    d = wsub.add_parser("data", help="print watch.json (from the last run)")
    d.add_argument("--project", help="only this project")
    sn = wsub.add_parser("snapshot", help="fetch all servers and print the snapshot as JSON")
    sn.add_argument("--no-mark", action="store_true", help="do not record the items as seen")
    wsub.add_parser("show", help="print the snapshot as text (never marks anything as seen)")
    ac = wsub.add_parser("act", help="send one action of the watcher to its server (answer, approve, ...)")
    ac.add_argument("--key", required=True, help="key of the item in the snapshot")
    ac.add_argument("--action", required=True, choices=["answer", "approve", "suspend", "done", "dismiss", "accept",
                                                        "remarks", "grant", "reject", "note"])
    val = ac.add_mutually_exclusive_group()
    val.add_argument("--value", help="answer text, train version, remarks JSON, rejection text or note")
    val.add_argument("--value-stdin", action="store_true", help="read the value from stdin (UTF-8)")
    im = wsub.add_parser("image", help="fetch one image of an image review (cached); prints JSON")
    im.add_argument("--key", required=True, help="key of the review item in the snapshot")
    im.add_argument("--name", required=True, help="image name, e.g. 01.png")


def _run_watch_data(args) -> int:
    cfg = _config()
    if cfg is None:
        return 1
    path = Path(cfg.state_dir) / "watch.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"sf-status: cannot read {path}: {e}", file=sys.stderr)
        return 1
    if args.project is not None and isinstance(data, dict):
        data = {k: _filter_project(v, args.project) if isinstance(v, (list, dict)) else v for k, v in data.items()}
    print(json.dumps(data, ensure_ascii=False, indent=1))
    return 0


def _watch_now() -> datetime:
    forced = os.environ.get("SF_WATCH_NOW")  # tests only
    if forced:
        try:
            parsed = datetime.fromisoformat(forced)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def _watch_snapshot(mark: bool) -> dict | None:
    from .watch import act, config as wconfig, images, local, model, remote, seen

    try:
        home = Path.home()
    except (RuntimeError, KeyError):
        print("sf-status: home folder unknown", file=sys.stderr)
        return None
    now = _watch_now()
    cfg = wconfig.load_watch_config(home)
    today = now.date() if os.environ.get("SF_WATCH_NOW") else datetime.now().date()
    servers = remote.fetch_all(cfg, now)
    chats, reminders = local.chats(home, now), local.due_reminders(home, today)
    agent = local.reminders_agent_installed(home)
    pending = act.load_pending(cfg)
    if pending:
        first = model.build(cfg, servers, chats, reminders, agent, now, pending)
        pruned = act.prune_pending(pending, act.items_by_key(first), servers, now)
        if pruned != pending:
            try:
                pruned = act.save_pruned(cfg, pending, pruned)
            except OSError:
                pass
        pending = pruned
    snap = model.build(cfg, servers, chats, reminders, agent, now, pending)
    try:
        images.prune(cfg, {i["key"] for i in act.items_by_key(snap).values() if i["kind"] == "review"}, now)
    except Exception:
        pass
    return seen.mark(snap, Path(cfg.state_dir) / "seen.json", save=mark)


def _run_watch_snapshot(args) -> int:
    snap = _watch_snapshot(not args.no_mark)
    if snap is None:
        return 1
    print(json.dumps(snap, ensure_ascii=False))
    return 0


def _run_watch_show(args) -> int:
    from .watch import text

    snap = _watch_snapshot(False)
    if snap is None:
        return 1
    print(text.render(snap), end="")
    return 0


def _run_watch_act(args) -> int:
    from .watch import act, config as wconfig

    try:
        home = Path.home()
    except (RuntimeError, KeyError):
        print("sf-status: home folder unknown", file=sys.stderr)
        return 1
    value = args.value
    if args.value_stdin:
        try:
            value = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        except (AttributeError, OSError):
            value = sys.stdin.read()
    cfg = wconfig.load_watch_config(home)
    print(json.dumps(act.run(cfg, args.key, args.action, value, _watch_now()), ensure_ascii=False))
    return 0


def _run_watch_image(args) -> int:
    from .watch import act, config as wconfig, images

    try:
        home = Path.home()
    except (RuntimeError, KeyError):
        print("sf-status: home folder unknown", file=sys.stderr)
        return 1
    cfg = wconfig.load_watch_config(home)
    now = _watch_now()
    item = act.build_items(cfg, act.cached_states(cfg), now).get(args.key)
    result = (images.fetch(cfg, item, args.name, now) if item is not None
              else {"ok": False, "message": act.STALE})
    print(json.dumps(result, ensure_ascii=False))
    return 0


WATCH_COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "data": _run_watch_data, "snapshot": _run_watch_snapshot, "show": _run_watch_show,
    "act": _run_watch_act, "image": _run_watch_image}


def _run_watch(args) -> int:
    return WATCH_COMMANDS[args.watch_command](args)


def _add_backport(sub) -> None:
    p = sub.add_parser("backport", help="list commits of release/<version> missing on its line (read only)")
    p.add_argument("--project", required=True)
    p.add_argument("--version", required=True)


def _run_backport(args) -> int:
    """Exit 0 nothing missing, 1 something missing (one JSON line each), 2 unknown or not checkable."""
    cfg = _config()
    if cfg is None:
        return 2
    project = _project(args.project, Path(cfg.state_dir))
    if project is None:
        return 2
    releases = load_releases(project)
    version = next((v for v in releases.versions if v.version == args.version), None) if releases else None
    if version is None:
        print(f"sf-status: version {args.version!r} is not listed in planning/RELEASES.md", file=sys.stderr)
        return 2
    commits = checks.missing_backports(Path(project.folder), version)
    if commits is None:
        print(f"sf-status: cannot check release/{version.version} against {version.line!r} "
              "(invalid values, missing branch or git failure)", file=sys.stderr)
        return 2
    for sha in commits:
        print(json.dumps({"version": version.version, "line": version.line, "commit": sha}))
    return 1 if commits else 0


def _add_tickets(sub) -> None:
    p = sub.add_parser("tickets", help="list tickets as JSON lines (read only)")
    p.add_argument("--project", help="only this project")
    p.add_argument("--train", help="only tickets whose version rides this train (YYYY-MM-DD)")


def _run_tickets(args) -> int:
    """One JSON line per ticket; exit 1 unknown project, 2 bad date, 0 otherwise (also without files)."""
    cfg = _config()
    if cfg is None:
        return 1
    if args.train is not None:
        try:
            datetime.strptime(args.train, "%Y-%m-%d")
        except ValueError:
            print(f"sf-status: --train needs a date like 2026-12-01, got {args.train!r}", file=sys.stderr)
            return 2
    state_dir = Path(cfg.state_dir)
    if args.project is not None:
        project = _project(args.project, state_dir)
        if project is None:
            return 1
        chosen = [project]
    else:
        chosen = projects.load(state_dir)
    for p in chosen:
        table = load_tickets(p)
        if table is None:
            continue
        rows = table.rows
        if args.train is not None:
            releases = load_releases(p)
            versions = {v.version for v in releases.versions if v.train == args.train} if releases else set()
            rows = [t for t in rows if t.version in versions]
        for t in rows:
            print(json.dumps({"project": p.name, **{f.name: getattr(t, f.name) for f in fields(t)}},
                             ensure_ascii=False))
    return 0


# ---- project registry -------------------------------------------------------

def _train_options(p) -> None:
    p.add_argument("--train", choices=("on", "off"))
    p.add_argument("--train-day", help="mon|tue|wed|thu|fri|sat|sun")
    p.add_argument("--train-time", help="HH:MM")
    p.add_argument("--train-tz", help="time zone name, e.g. Europe/Berlin")
    p.add_argument("--train-skip", help="comma-separated dates YYYY-MM-DD without a train (empty clears)")


def _train_changes(args) -> dict:
    """Only the train options that were given, as Project field values."""
    out: dict = {}
    if args.train is not None:
        out["train"] = args.train == "on"
    for opt, key in (("train_day", "train_day"), ("train_time", "train_time"), ("train_tz", "train_tz")):
        if getattr(args, opt) is not None:
            out[key] = getattr(args, opt)
    if args.train_skip is not None:
        out["train_skip"] = [x.strip() for x in args.train_skip.split(",") if x.strip()]
    return out


def _setting_options(p, clearable: bool = False) -> None:
    p.add_argument("--docker-prefix", help="prefix of the project's docker containers and networks")
    p.add_argument("--ports", help="port range A-B for the project's containers")
    group = p.add_mutually_exclusive_group() if clearable else p
    group.add_argument("--budget-usd-day", type=float, help="daily budget in USD")
    if clearable:
        group.add_argument("--clear-budget", action="store_true", help="remove the daily budget")


def _setting_changes(args) -> dict:
    """Only the docker prefix, port range and budget options that were given."""
    out: dict = {}
    if args.docker_prefix is not None:
        out["docker_prefix"] = args.docker_prefix
    if args.ports is not None:
        out["ports"] = args.ports
    if args.budget_usd_day is not None:
        out["budget_usd_day"] = args.budget_usd_day
    if getattr(args, "push_plan", None) is not None:
        out["push_plan"] = args.push_plan == "on"
    if getattr(args, "clear_budget", False):
        out["budget_usd_day"] = None
    return out


def _source_changes(args) -> dict:
    """Ticket source and devops settings (read from a file, not inline, to keep them out of the shell history)."""
    out: dict = {}
    if getattr(args, "ticket_source", None) is not None:
        out["ticket_source"] = args.ticket_source
    if getattr(args, "devops_json", None) is not None:
        data = json.loads(Path(args.devops_json).expanduser().read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("devops json must contain an object")
        out["devops"] = data
    return out


def _add_project(sub) -> None:
    p = sub.add_parser("project", help="register, remove or list projects")
    ps = p.add_subparsers(dest="project_command", required=True)
    a = ps.add_parser("add", help="register a project")
    a.add_argument("name")
    a.add_argument("--title", required=True)
    a.add_argument("--folder", required=True)
    a.add_argument("--main-branch", default="main")
    a.add_argument("--supervisor", choices=("yes", "no"), default="no")
    a.add_argument("--approval-quote")
    a.add_argument("--wave-plan", default="planning/wave-plan.md")
    a.add_argument("--never-touch", default="")
    a.add_argument("--folder-root", help="projects root: the folder must lie under <root>/<company>/ (check only, not stored)")
    _train_options(a)
    _setting_options(a)
    st = ps.add_parser("set", help="change the train, docker prefix, port range or budget of a project")
    st.add_argument("--project", required=True)
    _train_options(st)
    _setting_options(st, clearable=True)
    st.add_argument("--push-plan", choices=("on", "off"),
                    help="push the planning repository after each approval (needs a repository of its own)")
    st.add_argument("--ticket-source", choices=projects.TICKET_SOURCES, help="where the tickets come from")
    st.add_argument("--devops-json", help="file with the azure-devops settings (JSON object)")
    r = ps.add_parser("remove", help="unregister a project (its event file stays)")
    r.add_argument("name")
    ps.add_parser("list", help="list registered projects")


def _run_project(args) -> int:
    cfg = _config()
    if cfg is None:
        return 1
    state_dir = cfg.state_dir
    try:
        if args.project_command == "add":
            folder = os.path.realpath(os.path.expanduser(args.folder))
            if args.folder_root is not None:
                projects.check_folder_root(Path(folder), Path(os.path.realpath(os.path.expanduser(args.folder_root))))
            projects.add(state_dir, projects.Project(
                name=args.name, title=args.title, folder=folder,
                main_branch=args.main_branch, supervisor=args.supervisor == "yes",
                approval_quote=args.approval_quote, wave_plan=args.wave_plan,
                never_touch=[x.strip() for x in args.never_touch.split(",") if x.strip()],
                **_train_changes(args), **_setting_changes(args)))
        elif args.project_command == "set":
            changes = {**_train_changes(args), **_setting_changes(args), **_source_changes(args)}
            if not changes:
                print("sf-status: project set needs at least one option (--train, --train-day, "
                      "--train-time, --train-tz, --train-skip, --docker-prefix, --ports, --budget-usd-day, --clear-budget, --push-plan, --ticket-source, --devops-json)",
                      file=sys.stderr)
                return 2
            updated = projects.update(state_dir, args.project, changes)
            for f in checks.role_findings(updated, cfg.role):
                print(f"sf-status: {f.text}", file=sys.stderr)
        elif args.project_command == "remove":
            projects.remove(state_dir, args.name)
        else:
            for p in projects.load_strict(state_dir):
                line = f"{p.name}\t{p.title}\t{p.folder}\tsupervisor={'yes' if p.supervisor else 'no'}"
                if p.train:
                    line += f"\ttrain={p.train_day} {p.train_time} {p.train_tz}"
                if p.docker_prefix:
                    line += f"\tdocker={p.docker_prefix}"
                if p.ports:
                    line += f"\tports={p.ports}"
                if p.push_plan:
                    line += "\tpush-plan=on"
                if p.ticket_source != "manual":
                    line += f"\tsource={p.ticket_source}"
                if p.budget_usd_day is not None:
                    line += f"\tbudget={p.budget_usd_day:g}"
                print(line)
    except (projects.ProjectError, OSError, ValueError) as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 1
    return 0


# ---- cron run -------------------------------------------------------------

LOG_MAX = 1024 * 1024


def _log(state_dir: Path, line: str) -> None:
    """One line to run.log (rotated at 1 MB, one generation); never raises."""
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        path = state_dir / "run.log"
        try:
            if path.stat().st_size >= LOG_MAX:
                os.replace(path, state_dir / "run.log.1")
        except FileNotFoundError:
            pass
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{stamp} {line}\n")
    except Exception:
        pass


def _one_line(text: str, limit: int = 300) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip()[:limit]


def _add_train(sub) -> None:
    p = sub.add_parser("train", help="release train")
    ts = p.add_subparsers(dest="train_command", required=True)
    q = ts.add_parser("question", help="ask the train question (supervisor only); prints the question id")
    q.add_argument("--project", required=True)
    q.add_argument("--date", required=True, help="cut-off date, YYYY-MM-DD")
    q.add_argument("--background", required=True)
    q.add_argument("--recommendation", required=True)
    q.add_argument("text", metavar="question")


def _run_train(args) -> int:
    if os.environ.get("SF_SOURCE") != "supervisor":
        print("sf-status: the train question is asked by the supervisor only", file=sys.stderr)
        return 2
    if not projects.DATE_RE.fullmatch(args.date):
        print("sf-status: --date must be YYYY-MM-DD", file=sys.stderr)
        return 2
    try:
        datetime.strptime(args.date, "%Y-%m-%d")
    except ValueError:
        print("sf-status: --date is not a real date", file=sys.stderr)
        return 2
    cfg = _config()
    if cfg is None:
        return 1
    project = _project(args.project, cfg.state_dir)
    if project is None:
        return 1
    if not project.train:
        print(f"sf-status: project {args.project!r} has no release train (sf-status project set --train on)",
              file=sys.stderr)
        return 1
    rel = planning.load_releases(project)
    cands = [v.version for v in train.candidates(rel)] if rel is not None else []
    if not cands:
        print("sf-status: no planned version in RELEASES.md; nothing to ask", file=sys.stderr)
        return 1
    missing = [v for v in cands if not train.names_version(args.text, v)]
    if missing:
        print(f"sf-status: the question must name every candidate version (missing: {', '.join(missing)})",
              file=sys.stderr)
        return 2
    try:
        history, _ = events.read(cfg.state_dir, args.project)
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 2
    marker = train.load_marker(cfg.state_dir)
    entry = marker.setdefault(args.project, {})
    entry.setdefault("dates", {})
    questions = entry.setdefault("questions", {})
    taken = {e.get("id") for e in history if e.get("kind") == "question"} | set(questions)
    qid, n = f"train-{args.date}", 1
    while qid in taken:
        n += 1
        qid = f"train-{args.date}-{n}"
    ev = {"kind": "question", "strand": "supervisor", "id": qid, "question": args.text,
          "background": args.background, "recommendation": args.recommendation}
    result = _emit(args, ev)
    if isinstance(result, int):
        return result
    questions[qid] = {"state": "open", "candidates": cands}
    try:
        train.save_marker(cfg.state_dir, marker)
    except OSError as e:
        print(f"sf-status: question {qid} written but the train marker was not: {e}", file=sys.stderr)
        return 1
    print(qid)
    return 0


def _add_run(sub) -> None:
    p = sub.add_parser("run", help="one cron run: status files, wake triggers, start the supervisor")
    p.add_argument("--dry-run", action="store_true", help="collect and render as usual (this still writes stall/notice events and markers), but adopt no wake triggers and start no supervisor")


def _open_triggers(state_dir: Path) -> int:
    try:
        data = json.loads((state_dir / "supervisor" / "triggers.json").read_text(encoding="utf-8"))
        return len([i for i in data.get("open", []) if isinstance(i, dict)])
    except (OSError, ValueError, AttributeError):
        return 0


def _page_step(state_dir: Path, name: str, step, *args) -> None:
    """One phone-page step, wrapped like review.process: never raises, one run.log line."""
    try:
        cfg = load_page_config()
        if not cfg.enabled:
            return
        summary = step(cfg, state_dir, *args)
        if summary:
            _log(state_dir, summary)
    except Exception as e:
        _log(state_dir, f"page {name}: {type(e).__name__}: {_one_line(str(e))}")


def _run_run(args) -> int:
    state_dir = None
    try:
        cfg = load_server_config()
        state_dir = Path(cfg.state_dir)
        if not cfg.enabled:
            _log(state_dir, "server mode disabled")
            return 0
        now = effects.now()
        items = projects.load(state_dir)
        try:
            remote = pickup.pickup(cfg, items, state_dir, now)  # also with --dry-run: only our own events
        except Exception as e:  # a workbench problem must not stop the local run
            remote = None
            _log(state_dir, f"pickup failed: {type(e).__name__}: {_one_line(str(e))}")
        state = collect.collect(cfg, items, now.timestamp(), remote=remote)
        if not args.dry_run:  # the only deleting step: never on a dry run or a page command
            try:
                cleanup.run(cfg, items, state_dir, now, remote or {})  # never raises itself; this guards the rest
            except Exception as e:
                _log(state_dir, f"cleanup failed: {type(e).__name__}: {_one_line(str(e))}")
            try:
                dockerroot.check(cfg, items, state_dir, now)  # never raises itself; this guards the rest
            except Exception as e:
                _log(state_dir, f"docker root check failed: {type(e).__name__}: {_one_line(str(e))}")
        if not args.dry_run:
            devops_cli.run_scheduled(cfg, items, now, _log)  # never raises; main server, azure-devops projects only
        budget.check(state_dir, items, state.usage, now)
        render.write(state_dir, state, now, items)
        if not args.dry_run:
            review.process(cfg, items, state_dir, now)  # never raises
            nudge.run(cfg, items, state_dir, now)  # never raises; only with server.nudge
            _page_step(state_dir, "read", lambda c, sd, *a: page.read_step(c, sd, *a), items, state, now)
            try:  # after the page read and right before the triggers: an unclear answer must wake in this very run
                train.process_answers(cfg, items, state_dir, now)
            except Exception as e:  # a failing train step must not stop the rest of the run
                _log(state_dir, f"train answers failed: {type(e).__name__}: {_one_line(str(e))}")
        triggers = wake.collect_triggers(cfg, items, state_dir, now, devops_client_for=devops_cli.wake_client_for)
        if args.dry_run:
            _log(state_dir, f"dry run: would raise {len(triggers)} triggers: {', '.join(triggers) or 'none'}")
            return 0
        wake.commit_triggers(state_dir, triggers, now)
        open_count = _open_triggers(state_dir)
        if cfg.supervisor and (state_dir / "supervisor" / "pause").exists():
            _log(state_dir, f"supervisor paused, {open_count} triggers open")
        elif cfg.supervisor and open_count:
            argv = [sys.executable, "-m", "sf_status", "supervise"]
            if effects.spawn_detached(argv, str(Path(__file__).resolve().parent.parent), dict(os.environ)):
                _log(state_dir, f"supervisor started, {open_count} triggers open")
            else:
                _log(state_dir, f"supervisor not started, {open_count} triggers open")
        plan_push.run(items, state_dir, now, _log)  # never raises; after the supervisor start: a dead remote takes time
        # last: a slow page write must not delay the supervisor start
        _page_step(state_dir, "write", lambda c, sd, *a: page.write_step(c, sd, *a), items, state, now)
    except Exception as e:
        if state_dir is None:  # config failed: only a sure absolute default can take the line
            default = os.path.expanduser(DEFAULT_STATE_DIR)
            state_dir = Path(default) if os.path.isabs(default) else None
        if state_dir is not None:
            _log(state_dir, f"run failed: {type(e).__name__}: {_one_line(str(e))}")
    return 0


def _add_supervise(sub) -> None:
    sub.add_parser("supervise", help="one supervisor short run for the open triggers (started by run)")


def _run_supervise(args) -> int:
    state_dir = None
    try:
        cfg = load_server_config()
        state_dir = Path(cfg.state_dir)
        if not (cfg.enabled and cfg.supervisor):
            _log(state_dir, "supervise: server or supervisor mode disabled")
            return 0
        result = supervisor.run_once(cfg, state_dir, effects.now())
        _log(state_dir, f"supervise: {result}")
        return 1 if result in ("failed", "timeout") else 0
    except Exception as e:
        if state_dir is not None:
            _log(state_dir, f"supervise failed: {type(e).__name__}: {_one_line(str(e))}")
            try:
                items = projects.load(state_dir)
                target = next((p.name for p in items if p.supervisor), None)
                if target:
                    events.append(state_dir, target, {"kind": "notice", "strand": "supervisor", "level": "warning",
                                                      "title": "supervisor run failed",
                                                      "text": "The supervisor run stopped on an unexpected error; see run.log."})
            except Exception:
                pass
        return 1


def _add_wake(sub) -> None:
    p = sub.add_parser("wake", help="wake markers")
    ws = p.add_subparsers(dest="wake_command", required=True)
    ws.add_parser("fast-forward", help="set all wake markers to now; afterwards only new things wake")


def _run_wake(args) -> int:
    try:
        cfg = load_server_config()
        wake.fast_forward(cfg, projects.load(cfg.state_dir), Path(cfg.state_dir), effects.now())
    except (OSError, ValueError) as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 1
    return 0


# ---- launch and deliver -----------------------------------------------------

def _project(name: str, state_dir: Path):
    for p in projects.load(state_dir):
        if p.name == name:
            return p
    print(f"sf-status: project {name!r} is not registered (sf-status project add)", file=sys.stderr)
    return None


def _add_launch(sub) -> None:
    p = sub.add_parser("launch", help="start a strand in tmux from its start file")
    p.add_argument("--project", required=True)
    p.add_argument("--short", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--worktree", required=True)
    p.add_argument("--topic", required=True)
    p.add_argument("--host", help="server to start on (a workbench name); default and this server's name: here")
    p.add_argument("--slot", choices=("test",),
                   help="test strand: may use one slot above max_strands (this server only)")


def _run_launch(args) -> int:
    cfg = _config()
    if cfg is None:
        return 1
    project = _project(args.project, Path(cfg.state_dir))
    if project is None:
        return 1
    if args.host is not None and args.host != cfg.name:
        worktree = args.worktree  # a path on the workbench: neither expanded nor resolved here
    else:
        worktree = Path(os.path.realpath(os.path.expanduser(args.worktree)))
    return launch.launch(cfg, project, args.short, args.model, worktree, args.topic, host=args.host, slot=args.slot)


def _add_prepare(sub) -> None:
    p = sub.add_parser("prepare", help="create the git worktree <folder>-<short> of a strand (here or on a workbench) "
                                       "and print its path")
    p.add_argument("--host", help="server to prepare on (a workbench name); default and this server's name: here")
    p.add_argument("--project", required=True)
    p.add_argument("--short", required=True)
    p.add_argument("--branch", required=True)
    p.add_argument("--base", default="", help="branch to start from (default: the main branch of the project)")


def _run_prepare(args) -> int:
    cfg = _config()
    if cfg is None:
        return 1
    project = _project(args.project, Path(cfg.state_dir))
    if project is None:
        return 1
    code, path = prepare.prepare(cfg, project, args.host, args.short, args.branch, args.base)
    if code == 0:
        print(path)
    return code


def _add_pick_host(sub) -> None:
    p = sub.add_parser("pick-host", help="print the host with a free strand slot and the most free memory that passes the memory brake; exit 75 if none")
    p.add_argument("--project", required=True)
    p.add_argument("--short", required=True)


def _run_pick_host(args) -> int:
    cfg = _config()
    if cfg is None:
        return 1
    if not events.valid_id(args.project):
        print(f"sf-status: invalid project id {args.project!r}", file=sys.stderr)
        return 1
    state_dir = Path(cfg.state_dir)
    now = effects.now()
    items = projects.load(state_dir)
    if args.project not in [p.name for p in items]:
        items = [*items, projects.Project(name=args.project, title=args.project, folder="/nonexistent")]
    reservations = brake.load_reservations(state_dir, now)
    hosts: list[tuple[str, Workbench | None, list[tuple[str, str]] | None]] = [(cfg.name, None, effects.tmux_sessions())]
    if not any(p.name == args.project and projects.main_only(p) for p in items):
        hosts += [(wb.name, wb, effects.remote_tmux_sessions(wb.ssh)) for wb in cfg.workbenches if wb.project == args.project]
    results = {}
    any_slot = False
    for name, wb, listing in hosts:
        if not slots.free(cfg, items, name, listing):
            continue
        any_slot = True
        results[name] = brake.evaluate(cfg, name, brake.parse_meminfo(effects.read_meminfo(wb) if wb else effects.read_meminfo()),
                                       reservations, now)
    host = brake.choose_host(cfg, results)
    if host is not None:
        launch.record_wait(cfg, args.project, args.short, False, now, kind="memory")
        launch.record_wait(cfg, args.project, args.short, False, now, kind="slot")
        print(host)
        return 0
    launch.record_wait(cfg, args.project, args.short, True, now, kind="memory" if any_slot else "slot")
    launch.record_wait(cfg, args.project, args.short, False, now, kind="slot" if any_slot else "memory")
    print("sf-status: no host has a free strand slot and passes the memory brake", file=sys.stderr)
    return brake.EXIT_WAIT


def _add_export(sub) -> None:
    p = sub.add_parser("export", help="print events, reports, stall signals and memory of a project as one JSON object "
                                      "(read only; a second server pulls it over ssh)")
    p.add_argument("--project", required=True)
    p.add_argument("--since", type=int, default=0, help="byte offset of the event file to read from")
    p.add_argument("--clone", type=Path, help="clone path the main server knows for this project; "
                                              "strand worktrees named after it count for the stall signals")


def _run_export(args) -> int:
    cfg = _config()
    if cfg is None:
        return 1
    project = _project(args.project, Path(cfg.state_dir))
    if project is None:
        return 1
    print(json.dumps(export.build(cfg, project, max(args.since, 0), clone=args.clone), sort_keys=True, ensure_ascii=False))
    return 0


def _add_deliver(sub) -> None:
    p = sub.add_parser("deliver", help="append a follow-up to the start file and point the strand to it")
    _common(p)
    p.add_argument("text", help="follow-up text; '-' reads it from stdin")
    p.add_argument("--host", help="server the strand runs on; default: the host of its start event")


def _run_deliver(args) -> int:
    cfg = _config()
    if cfg is None:
        return 1
    project = _project(args.project, Path(cfg.state_dir))
    if project is None:
        return 1
    text = sys.stdin.read().rstrip("\n") if args.text == "-" else args.text
    return launch.deliver(cfg, project, args.strand, text, host=args.host)


def _add_arrived(sub) -> None:
    # hidden: the delivery of a second server asks the transcript here (not listed in --help)
    p = sub.add_parser("arrived", help=argparse.SUPPRESS)
    p.add_argument("--session", required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--since", required=True, help="ISO time")


def _run_arrived(args) -> int:
    try:
        since = datetime.fromisoformat(args.since.replace("Z", "+00:00"))
    except ValueError:
        print(f"sf-status: invalid time {args.since!r}", file=sys.stderr)
        return 1
    if since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    print("yes" if effects.message_arrived(args.session, args.text, since) else "no")
    return 0


def _add_local(sub) -> None:
    p = sub.add_parser("local", help="request or report steps that run on the laptop")
    ls = p.add_subparsers(dest="local_command", required=True)
    r = ls.add_parser("request", help="ask for a local step; prints the request id")
    _common(r)
    r.add_argument("--step", required=True)
    r.add_argument("--branch", required=True)
    r.add_argument("--commit", required=True)
    r.add_argument("--note")
    pe = ls.add_parser("pending", help="print open local requests as JSON lines")
    _common(pe, strand_required=False)
    re_ = ls.add_parser("result", help="record the result of a local step")
    _common(re_, strand_required=False)
    re_.add_argument("--id", required=True)
    re_.add_argument("--state", required=True, choices=events.LOCAL_STATES)
    re_.add_argument("text", help="result text; '-' reads it from stdin")


def _local_history(args) -> tuple[ServerConfig, list[dict]] | int:
    cfg = _config()
    if cfg is None:
        return 1
    if not _registered(cfg.state_dir, args.project):
        return 1
    try:
        history, _ = events.read(cfg.state_dir, args.project)
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 2
    return cfg, history


def _run_local(args) -> int:
    got = _local_history(args)
    if isinstance(got, int):
        return got
    cfg, history = got
    open_requests = events.open_local(history)
    if args.local_command == "pending":
        for e in open_requests.values():
            row = {k: e[k] for k in ("id", "strand", "step", "branch", "commit", "time") if k in e}
            if e.get("note"):
                row["note"] = e["note"]
            print(json.dumps(row, ensure_ascii=False))
        return 0
    if args.local_command == "result":
        request = open_requests.get(args.id)
        if request is None:
            print(f"sf-status: no open local request {args.id!r} in project {args.project!r}",
                  file=sys.stderr)
            return 1
        text = sys.stdin.read().rstrip("\n") if args.text == "-" else args.text
        ev = {"kind": "local_result", "strand": request["strand"], "request_id": args.id,
              "state": args.state, "text": text}
        result = _emit(args, ev, reserved_check=False)
        if isinstance(result, dict) and (project := _project(args.project, cfg.state_dir)) is not None:
            launch.mirror_local_result(cfg, project, request["strand"], args.id, args.state, text)
        return _finish(result)
    mine = [e for e in open_requests.values() if e.get("strand") == args.strand]
    if mine:
        print(f"sf-status: strand {args.strand!r} already has an open local request {mine[0]['id']!r}",
              file=sys.stderr)
        return 1
    ev = {"kind": "local_request", "strand": args.strand, "id": events.next_local_id(history, args.strand),
          "step": args.step, "branch": args.branch, "commit": args.commit}
    if args.note:
        ev["note"] = args.note
    try:
        events._validate(args.project, {**ev, "time": "1970-01-01T00:00:00Z"})
    except ValueError as e:
        print(f"sf-status: {e}", file=sys.stderr)
        return 2
    project = _project(args.project, cfg.state_dir)
    head = effects.git_remote_head(Path(project.folder), args.branch) if project else None
    if not head or not head.startswith(args.commit):
        print(f"sf-status: commit {args.commit!r} is not the head of origin/{args.branch}; "
              "push it first", file=sys.stderr)
        return 1
    result = _emit(args, ev)
    if isinstance(result, int):
        return result
    print(ev["id"])
    return 0


def _add_page(sub) -> None:
    p = sub.add_parser("page", help="phone page (off unless page.slug is set)")
    psub = p.add_subparsers(dest="page_command", required=True)
    i = psub.add_parser("init", help="publish a new page, or with --slug check an existing one")
    i.add_argument("--slug", default=None)
    i.add_argument("--model", choices=PAGE_MODELS, default="haiku")
    psub.add_parser("baseline", help="mark everything on the page as seen without recording it")
    u = psub.add_parser("update", help="republish the page template into the existing page (same link and data)")
    u.add_argument("--slug", default=None, help="another page than the configured one")
    u.add_argument("--model", choices=PAGE_MODELS, default="haiku")
    u.add_argument("--force", action="store_true", help="publish even if this template was published already")


def _page_init(args) -> int:
    if args.slug is not None and not SLUG_RE.fullmatch(args.slug):
        print("sf-status: --slug is not a valid artifact slug", file=sys.stderr)
        return 2
    state_dir = Path(load_server_config().state_dir)
    if args.slug is None:
        ok, value = page.init(args.model, state_dir)
        slug = value
    else:
        ok, value = page.verify(args.slug, args.model, state_dir)
        slug = args.slug
    if not ok:
        print(f"sf-status: page init failed: {_one_line(value)}", file=sys.stderr)
        return 1
    print(f"slug: {slug}")
    print(f'add to ~/.claude/software-factory.json: "page": {{"slug": "{slug}"}}')
    return 0


def _page_baseline(args) -> int:
    pcfg = load_page_config()
    if not pcfg.enabled:
        print("sf-status: no page slug configured", file=sys.stderr)
        return 1
    cfg = load_server_config()
    state_dir = Path(cfg.state_dir)
    now = effects.now()
    items = projects.load(state_dir)
    state = collect.collect(cfg, items, now.timestamp())
    summary = page.read.baseline(pcfg, state_dir, items, state, now)
    m = re.fullmatch(r"page read: (\d+) marked as seen", summary)
    if not m:
        print(f"sf-status: baseline failed: {_one_line(summary)}", file=sys.stderr)
        return 1
    print(f"baseline: {m.group(1)} entries marked as seen")
    return 0


def _page_update(args) -> int:
    if args.slug is not None and not SLUG_RE.fullmatch(args.slug):
        print("sf-status: --slug is not a valid artifact slug", file=sys.stderr)
        return 2
    slug = args.slug
    if slug is None:
        pcfg = load_page_config()
        if not pcfg.enabled:
            print("sf-status: no page slug configured; pass --slug", file=sys.stderr)
            return 1
        slug = pcfg.slug
    state_dir = Path(load_server_config().state_dir)
    status, value = page.update(slug, args.model, state_dir, force=args.force)
    if status == "error":
        print(f"sf-status: page update failed: {_one_line(value)}", file=sys.stderr)
        return 1
    if status == "current":
        print(f"page {slug}: already on template {value[:12]}, nothing published (--force publishes anyway)")
    elif status == "unchanged":
        print(f"page {slug}: already had this content, version {value} kept")
    else:
        print(f"page {slug}: republished from the template, version {value}")
    return 0


def _run_page(args) -> int:
    steps = {"init": _page_init, "baseline": _page_baseline, "update": _page_update}
    try:
        return steps[args.page_command](args)
    except Exception as e:
        print(f"sf-status: page {args.page_command} failed: {type(e).__name__}: {_one_line(str(e))}", file=sys.stderr)
        return 1


# name -> (function adding the subparser, function running it with parsed args)
# Later tasks append their own entries here.
COMMANDS: dict[str, tuple[Callable, Callable[[argparse.Namespace], int]]] = {
    "config": (_add_config, _run_config),
    "report": (_add_report, _run_report),
    "start": (_add_start, _run_start),
    "question": (_add_question, _run_question),
    "answer": (_add_answer, _run_answer),
    "task": (_add_task, _run_task),
    "notice": (_add_notice, _run_notice),
    "dismiss": (_add_dismiss, _run_dismiss),
    "note": (_add_note, _run_note),
    "reply": (_add_reply, _run_reply),
    "quota": (_add_quota, _run_quota),
    "tomorrow": (_add_tomorrow, _run_tomorrow),
    "follow-up": (_add_follow_up, _run_follow_up),
    "review": (_add_review, _run_review),
    "approval": (_add_approval, _run_approval),
    "maschinen": (_add_machines, _run_machines),
    "attention": (_add_attention, _run_attention),
    "watch": (_add_watch, _run_watch),
    "backport": (_add_backport, _run_backport),
    "tickets": (_add_tickets, _run_tickets),
    "project": (_add_project, _run_project),
    "train": (_add_train, _run_train),
    "run": (_add_run, _run_run),
    "wake": (_add_wake, _run_wake),
    "supervise": (_add_supervise, _run_supervise),
    "launch": (_add_launch, _run_launch),
    "prepare": (_add_prepare, _run_prepare),
    "pick-host": (_add_pick_host, _run_pick_host),
    "export": (_add_export, _run_export),
    "deliver": (_add_deliver, _run_deliver),
    "arrived": (_add_arrived, _run_arrived),
    "local": (_add_local, _run_local),
    "page": (_add_page, _run_page),
    "devops": (devops_cli.add_parser, devops_cli.run),
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sf-status")
    sub = parser.add_subparsers(dest="command", required=True)
    for add, _ in COMMANDS.values():
        add(sub)
    return parser


def main(argv: list[str]) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2
    return COMMANDS[args.command][1](args)
