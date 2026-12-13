#!/usr/bin/env python3
"""Hook: records what a launched strand is doing, one JSON file per strand.

Registered for PreToolUse, PostToolUse, Stop, SubagentStart, SubagentStop,
StopFailure and Notification (permission_prompt). It acts only inside launched
strands: SF_PROJECT and SF_STRAND must be valid ids (sf_status.events.valid_id)
and SF_STATE_DIR an absolute, existing directory; otherwise nothing is written
anywhere. It also does nothing when `strand_view.enabled` is not true (see
sf_config). The file is written by sf_status.strand_files.update to
<SF_STATE_DIR>/strands/<project>/<strand>.json; it holds tool name, short file
name, times and counts, never prompts, commands or messages.

On StopFailure with an API error kind in FAILURE_NOTICE it also appends one `notice`
event per strand and error kind, at most every NOTICE_PAUSE_S.

On Stop, when the strand's last report says `done` but the report file or the push
is missing (sf_status.done_gate), it blocks once per report with a JSON decision on
stdout; afterwards, or on a Git error, it only appends a notice (fail open).

The hook writes nothing to stderr, stdout only for that block decision, and always ends
with exit 0. Failures go to <SF_STATE_DIR>/strands/errors.log (time, event name,
error class only).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

LOG_LINES = 200
FAILURE_NOTICE = ("rate_limit", "billing_error", "server_error")
NOTICE_PAUSE_S = 1800
HERE = Path(__file__).resolve().parent


def _log_error(state_dir: Path, event, exc: BaseException, now: datetime) -> None:
    try:
        directory = state_dir / "strands"
        log = directory / "errors.log"
        name = event if isinstance(event, str) and event.isidentifier() else None
        line = f"{now.isoformat()} {name} {type(exc).__name__}"
        try:
            lines = log.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        lines = (lines + [line])[-LOG_LINES:]
        directory.mkdir(parents=True, exist_ok=True)
        log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception:
        pass


def _notify_failure(state_dir: Path, project: str, strand: str, rec: dict, now: datetime) -> None:
    """One notice per strand and error kind, at most every NOTICE_PAUSE_S; time is stored after the append."""
    from sf_status import events, strand_files

    failure = rec.get("failure")
    error = failure.get("error") if isinstance(failure, dict) else None
    if error not in FAILURE_NOTICE:
        return
    notified = rec.get("notified")
    last = strand_files._parse(notified.get(error)) if isinstance(notified, dict) else None
    if last is not None and 0 <= (now - last).total_seconds() < NOTICE_PAUSE_S:
        return
    events.append(state_dir, project, {
        "kind": "notice", "strand": strand, "level": "warning",
        "title": f"{strand}: stopped ({error})",
        "text": "The strand stopped with an API error and waits. Check the limit or the billing, "
                "then send it a follow-up."}, now)
    strand_files.mark_notified(state_dir, project, strand, error, now)


def _gate_stop(state_dir: Path, project: str, strand: str, payload: dict, rec: dict, now: datetime) -> str:
    """Stop: each "done" report is checked once, at the first Stop after it (pass or fail).

    A failed check blocks once; the Stop right after that block (stop_hook_active) re-checks and only
    appends a notice. Reports older than the current session (rec["session"]) are not checked.
    """
    from sf_status import done_gate, events, strand_files

    report = done_gate.last_own_report(state_dir, project, strand)
    if report is None or report.get("state") != "done":
        return ""
    rtime = report.get("time")
    session = rec.get("session") if isinstance(rec.get("session"), dict) else {}
    start = strand_files._parse(session.get("start"))
    made = strand_files._parse(rtime.replace("Z", "+00:00") if isinstance(rtime, str) else rtime)
    if start is not None and made is not None and made < start.replace(microsecond=0):
        return ""
    gate = rec.get("gate") if isinstance(rec.get("gate"), dict) else {}
    active = bool(payload.get("stop_hook_active"))
    recheck = active and gate.get("blocked") == rtime and gate.get("noticed") != rtime
    if gate.get("checked") == rtime and not recheck:
        return ""
    try:
        cwd = payload.get("cwd")
        found = done_gate.problems(state_dir, project, strand, Path(cwd) if isinstance(cwd, str) and cwd else Path.cwd())
    except Exception:
        events.append(state_dir, project, {
            "kind": "notice", "strand": strand, "level": "warning",
            "title": f"{strand}: done check failed",
            "text": "The check for report file and push could not run; the strand was not held back."}, now)
        strand_files.set_gate(state_dir, project, strand, checked=rtime)
        return ""
    if not found:
        strand_files.set_gate(state_dir, project, strand, checked=rtime, noticed=rtime)
        return ""
    reasons = "; ".join(found)
    if not active and gate.get("blocked") != rtime:
        strand_files.set_gate(state_dir, project, strand, checked=rtime, blocked=rtime)
        return json.dumps({"decision": "block", "reason": f"Done is reported, but: {reasons}. "
                           "Write the report / push the branch if your rules allow it, "
                           "otherwise say why in the report, then stop again."})
    events.append(state_dir, project, {
        "kind": "notice", "strand": strand, "level": "warning",
        "title": f"{strand}: done without report or push", "text": reasons}, now)
    strand_files.set_gate(state_dir, project, strand, checked=rtime, noticed=rtime)
    return ""


def main(stdin_text: str, env: Mapping[str, str], home: Path, now: datetime) -> tuple[int, str]:
    """Returns (exit code, stdout text); stdout is only ever the Stop block decision."""
    state_dir, event, out = None, None, ""
    try:
        sys.path.insert(0, str(HERE))
        sys.path.insert(0, str(HERE.parent / "scripts"))
        from sf_status.events import valid_id

        project, strand = env.get("SF_PROJECT"), env.get("SF_STRAND")
        raw_dir = env.get("SF_STATE_DIR")
        if not (valid_id(project) and valid_id(strand) and isinstance(raw_dir, str) and raw_dir):
            return 0, ""
        state_dir = Path(raw_dir)
        if not (state_dir.is_absolute() and state_dir.is_dir()):
            state_dir = None
            return 0, ""

        from sf_config import load_config
        from sf_status import strand_files

        if not load_config(home).strand_view.enabled:
            return 0, ""
        payload = json.loads(stdin_text)
        if not isinstance(payload, dict):
            return 0, ""
        event = payload.get("hook_event_name")
        rec = strand_files.update(state_dir, project, strand, payload, now)
        if event == "StopFailure" and rec is not None:
            _notify_failure(state_dir, project, strand, rec, now)
        if event == "Stop" and rec is not None:
            out = _gate_stop(state_dir, project, strand, payload, rec, now)
    except Exception as exc:
        if state_dir is not None:
            _log_error(state_dir, event, exc, now)
        out = ""
    return 0, out


if __name__ == "__main__":
    try:
        code, out = main(sys.stdin.read(), __import__("os").environ, Path.home(),
                         datetime.now(timezone.utc))
        if out:
            sys.stdout.write(out)
    except BaseException:
        code = 0
    sys.exit(0)
