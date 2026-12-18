import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from pathlib import Path

import pytest

from sf_status import events, wake
from sf_status.config import ServerConfig
from sf_status.projects import Project

T0 = datetime(2026, 11, 22, 8, 0, 0, tzinfo=timezone.utc)
PLAN = ("| short | strand | approval | starts when | branch | migrations | may change |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n")


@pytest.fixture
def proj(tmp_path):
    folder = tmp_path / "work" / "alpha"
    (folder / "planning").mkdir(parents=True)
    return Project(name="alpha", title="Alpha", folder=str(folder), supervisor=True)


def plan(proj, *rows):
    Path(proj.folder, proj.wave_plan).write_text(PLAN + "\n".join(rows) + "\n", encoding="utf-8")


def report(state, project, strand, st, text="x", at=T0):
    events.append(state, project, {"kind": "report", "strand": strand, "state": st, "text": text}, at)


def run(cfg, projs, state, now, commit=True):
    t = wake.collect_triggers(cfg, projs, state, now)
    if commit:
        wake.commit_triggers(state, t, now)
    return list(t)


def test_done_and_blocked_triggers_dedup_6h(cfg, state, proj):
    report(state, "alpha", "a", "done")
    report(state, "alpha", "b", "blocked")
    assert run(cfg, [proj], state, T0) == ["done:a", "blocked:b", "safety"]
    report(state, "alpha", "a", "done")
    later = T0 + timedelta(hours=1)
    assert "done:a" not in run(cfg, [proj], state, later)
    report(state, "alpha", "a", "done")
    assert "done:a" in run(cfg, [proj], state, T0 + timedelta(hours=7))


def test_answer_trigger(cfg, state, proj):
    events.append(state, "alpha", {"kind": "answer", "strand": "human", "question_id": "a-1", "text": "ok"}, T0)
    assert "answer:a-1" in run(cfg, [proj], state, T0)


def test_new_approved_row_once(cfg, state, proj):
    plan(proj, "| w1 | api | no | now | b | - | - |")
    run(cfg, [proj], state, T0)
    plan(proj, "| w1 | api | yes | now | b | - | - |")
    assert "approved:w1" in run(cfg, [proj], state, T0 + timedelta(minutes=5))
    assert "approved:w1" not in run(cfg, [proj], state, T0 + timedelta(minutes=10))
    plan(proj, "| w1 | api | yes | later | b | - | - |")  # changed row = new hash = new trigger
    assert "approved:w1" in run(cfg, [proj], state, T0 + timedelta(minutes=15))


def test_safety_every_3h(cfg, state, proj):
    assert "safety" in run(cfg, [proj], state, T0)
    assert "safety" not in run(cfg, [proj], state, T0 + timedelta(hours=2, minutes=59))
    assert "safety" in run(cfg, [proj], state, T0 + timedelta(hours=3))


def test_trigger_ids_match_pattern(cfg, state, proj):
    import re
    report(state, "alpha", "a", "done", text="x;rm -rf /")
    got = [t for t in run(cfg, [proj], state, T0) if t != "safety"]
    assert got == ["done:a"]
    assert all(re.fullmatch(r"[a-z]+(:[a-z0-9-]+)*", t) for t in got)


def test_supervisor_strand_ignored(cfg, state, proj):
    report(state, "alpha", "supervisor", "done")
    assert "done:supervisor" not in run(cfg, [proj], state, T0)


def test_projects_without_supervisor_ignored(cfg, state, proj):
    proj.supervisor = False
    report(state, "alpha", "a", "done")
    assert run(cfg, [proj], state, T0) == []


def test_marker_not_advanced_when_commit_fails(cfg, state, proj):
    report(state, "alpha", "a", "done")
    (state / "supervisor" / "triggers.json").mkdir(parents=True)  # a directory: the write must fail
    t = wake.collect_triggers(cfg, [proj], state, T0)
    with pytest.raises(OSError):
        wake.commit_triggers(state, t, T0)
    assert events.load_marker(state, "wake") == {}
    (state / "supervisor" / "triggers.json").rmdir()
    assert "done:a" in run(cfg, [proj], state, T0)


def test_commit_writes_open_list_and_keeps_existing(cfg, state, proj):
    report(state, "alpha", "a", "done")
    run(cfg, [proj], state, T0)
    data = json.loads((state / "supervisor" / "triggers.json").read_text())
    assert {"id": "done:a", "since": "2026-11-22T08:00:00Z", "tries": 0} in data["open"]
    assert data["parked"] == [] and data["last_run"] is None


def test_fast_forward_raises_nothing(cfg, state, proj):
    report(state, "alpha", "a", "done")
    plan(proj, "| w1 | api | yes | now | b | - | - |")
    wake.fast_forward(cfg, [proj], state, T0)
    assert run(cfg, [proj], state, T0 + timedelta(minutes=1)) == []


def test_approval_before_first_run_triggers(cfg, state, proj):
    plan(proj, "| w1 | api | yes | now | b | - | - |")
    assert "approved:w1" in run(cfg, [proj], state, T0)


def test_invalid_short_not_stored_and_noticed_once(cfg, state, proj):
    plan(proj, "| W 1;x | api | yes | now | b | - | - |")
    got = run(cfg, [proj], state, T0)
    assert not [t for t in got if t.startswith("approved")]
    stored = json.loads((state / "markers" / "wake.json").read_text())
    assert list(stored["rows"].values()) == [False]
    run(cfg, [proj], state, T0 + timedelta(minutes=5))
    evs = [e for e in events.read(state, "alpha")[0] if e["kind"] == "notice"]
    assert len(evs) == 1 and evs[0]["level"] == "warning" and evs[0]["strand"] == "server"
    assert evs[0]["title"] == "wave plan row skipped" and ";" not in evs[0]["text"]


def test_failed_notice_keeps_marker_unadvanced(cfg, state, proj, monkeypatch):
    plan(proj, "| W 1 | api | yes | now | b | - | - |")
    t = wake.collect_triggers(cfg, [proj], state, T0)

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(events, "append", boom)
    with pytest.raises(OSError):
        wake.commit_triggers(state, t, T0)
    assert not (state / "markers" / "wake.json").exists()


def test_answer_to_supervisor_question_triggers(cfg, state, proj):
    events.append(state, "alpha", {"kind": "question", "strand": "supervisor", "id": "supervisor-1",
                                   "question": "q", "background": "b", "recommendation": "r"}, T0)
    events.append(state, "alpha", {"kind": "answer", "strand": "supervisor", "question_id": "supervisor-1",
                                   "text": "yes"}, T0)
    report(state, "alpha", "supervisor", "done")
    got = run(cfg, [proj], state, T0)
    assert "answer:supervisor-1" in got and "done:supervisor" not in got


def test_reserved_names_match_state_keys():
    from sf_status import projects
    assert set(projects.RESERVED_NAMES) == {k for k in wake.STATE_KEYS if projects.NAME_RE.match(k)}


def test_commit_waits_for_triggers_lock(cfg, state, proj):
    import fcntl
    import threading
    report(state, "alpha", "a", "done")
    t = wake.collect_triggers(cfg, [proj], state, T0)
    lock_path = state / "supervisor" / "triggers.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        worker = threading.Thread(target=wake.commit_triggers, args=(state, t, T0))
        worker.start()
        worker.join(0.3)
        assert worker.is_alive()  # blocked while the supervisor holds the triggers lock
        assert not (state / "supervisor" / "triggers.json").exists()
    worker.join(5)
    assert not worker.is_alive()
    data = json.loads((state / "supervisor" / "triggers.json").read_text())
    assert "done:a" in [i["id"] for i in data["open"]]


def test_local_result_trigger(cfg, state, proj):
    events.append(state, "alpha", {"kind": "local_result", "strand": "a", "request_id": "a-l1",
                                   "state": "ok", "text": "built"}, T0)
    assert "local:a-l1" in run(cfg, [proj], state, T0)
    assert "local:a-l1" not in run(cfg, [proj], state, T0 + timedelta(minutes=5))
    off = Project(name="beta", title="Beta", folder=proj.folder, supervisor=False)
    events.append(state, "beta", {"kind": "local_result", "strand": "a", "request_id": "a-l1",
                                  "state": "ok", "text": "built"}, T0)
    assert [t for t in run(cfg, [off], state, T0) if t.startswith("local:")] == []


TRAIN_DUE = datetime(2026, 12, 1, 17, 30, tzinfo=timezone.utc)


def train_proj(proj, **kw):
    return Project(name="alpha", title="Alpha", folder=proj.folder, supervisor=True, train=True, **kw)


def train_marker(state):
    return json.loads((state / "markers" / "train.json").read_text())


def test_train_trigger_raised_and_adopted_once(cfg, state, proj):
    p = train_proj(proj)
    assert "train:2026-12-01" in run(cfg, [p], state, TRAIN_DUE, commit=False)
    assert not (state / "markers" / "train.json").exists()  # dry run writes nothing
    assert "train:2026-12-01" in run(cfg, [p], state, TRAIN_DUE)
    assert train_marker(state)["alpha"]["dates"] == {"2026-12-01": "due"}
    data = json.loads((state / "supervisor" / "triggers.json").read_text())
    assert "train:2026-12-01" in [i["id"] for i in data["open"]]
    assert "train:2026-12-01" not in run(cfg, [p], state, TRAIN_DUE + timedelta(minutes=5))


def test_train_missed_and_skipped_notices_once(cfg, state, proj):
    p = train_proj(proj)
    run(cfg, [p], state, datetime(2026, 11, 24, 17, 30, tzinfo=timezone.utc))  # entry exists from here on
    late = TRAIN_DUE + timedelta(days=1, hours=5)
    assert not [t for t in run(cfg, [p], state, late) if t.startswith("train:")]
    run(cfg, [p], state, late + timedelta(minutes=5))
    notes = [e for e in events.read(state, "alpha")[0] if e["kind"] == "notice"]
    assert [(e["level"], e["title"]) for e in notes] == [("warning", "Train 2026-12-01 missed")]
    s = train_proj(proj, train_skip=["2026-12-08"])
    at = datetime(2026, 12, 8, 18, tzinfo=timezone.utc)
    run(cfg, [s], state, at)
    run(cfg, [s], state, at + timedelta(minutes=5))
    notes = [e for e in events.read(state, "alpha")[0] if e["kind"] == "notice"]
    assert [(e["level"], e["title"]) for e in notes][1:] == [("info", "Train 2026-12-08 skipped")]


def test_fast_forward_marks_train_date_without_trigger(cfg, state, proj):
    p = train_proj(proj)
    wake.fast_forward(cfg, [p], state, TRAIN_DUE)
    assert train_marker(state)["alpha"]["dates"] == {"2026-12-01": "due"}
    assert not [t for t in run(cfg, [p], state, TRAIN_DUE + timedelta(minutes=1)) if t.startswith("train:")]
    assert not [e for e in events.read(state, "alpha")[0] if e["kind"] == "notice"]


def test_project_without_supervisor_ignored_by_wake(cfg, state, proj):
    p = Project(name="alpha", title="Alpha", folder=proj.folder, supervisor=False, train=True)
    assert run(cfg, [p], state, TRAIN_DUE) == []
    assert not (state / "markers" / "train.json").exists()


def test_bad_train_settings_do_not_crash_wake(cfg, state, proj):
    p = train_proj(proj, train_day="xyz", train_tz="Nowhere/Land")
    assert not [t for t in run(cfg, [p], state, TRAIN_DUE) if t.startswith("train:")]


def test_first_sighting_missed_is_silent_later_missed_notifies(cfg, state, proj):
    p = train_proj(proj)
    late = TRAIN_DUE + timedelta(days=2)
    run(cfg, [p], state, late)
    assert train_marker(state)["alpha"]["dates"] == {"2026-12-01": "missed"}
    assert not [e for e in events.read(state, "alpha")[0] if e["kind"] == "notice"]
    run(cfg, [p], state, late + timedelta(days=7))
    notes = [e for e in events.read(state, "alpha")[0] if e["kind"] == "notice"]
    assert [e["title"] for e in notes] == ["Train 2026-12-08 missed"]


def ask_train(state, qid, st):
    events.append(state, "alpha", {"kind": "question", "strand": "supervisor", "id": qid, "question": "q",
                                   "background": "b", "recommendation": "r"}, T0)
    events.append(state, "alpha", {"kind": "answer", "strand": "supervisor", "question_id": qid, "text": "x"}, T0)
    marker = {"alpha": {"dates": {}, "questions": {qid: {"state": st}} if st else {}}}
    (state / "markers").mkdir(exist_ok=True)
    (state / "markers" / "train.json").write_text(json.dumps(marker))


def test_wake_raises_answer_trigger_only_when_unclear(cfg, state, proj):
    p = train_proj(proj)
    ask_train(state, "train-2026-12-01", "unclear")
    assert "answer:train-2026-12-01" in run(cfg, [p], state, T0)


def test_wake_no_trigger_for_handled_train_answer(cfg, state, proj):
    p = train_proj(proj)
    for st in ("approved", "open", "skipped", None):
        ask_train(state, "train-2026-12-01", st)
        assert "answer:train-2026-12-01" not in run(cfg, [p], state, T0)
        (state / "markers" / "wake.json").unlink(missing_ok=True)
        (state / "events" / "alpha.jsonl").unlink()


def test_answers_of_projects_without_train_unchanged(cfg, state, proj):
    events.append(state, "alpha", {"kind": "answer", "strand": "supervisor", "question_id": "train-2026-12-01",
                                   "text": "x"}, T0)
    assert "answer:train-2026-12-01" in run(cfg, [proj], state, T0)


def test_note_to_supervisor_triggers_not_debounced(cfg, state, proj):
    events.append(state, "alpha", {"kind": "note", "strand": "watcher", "text": "hi", "to": "supervisor",
                                   "id": "n20261122080000"}, T0)
    events.append(state, "alpha", {"kind": "note", "strand": "watcher", "text": "board only"}, T0)
    assert run(cfg, [proj], state, T0) == ["note:n20261122080000", "safety"]


def test_note_to_supervisor_ignored_without_supervisor(cfg, state, proj):
    plain = Project(name="alpha", title="Alpha", folder=proj.folder)
    events.append(state, "alpha", {"kind": "note", "strand": "watcher", "text": "hi", "to": "supervisor",
                                   "id": "n1"}, T0)
    assert run(cfg, [plain], state, T0) == []


def test_follow_up_due_trigger(cfg, state, proj):
    events.append(state, "alpha", {"kind": "follow_up_due", "strand": "s1", "follow_up_id": "fu-1"}, T0)
    assert run(cfg, [proj], state, T0) == ["follow-up:fu-1", "safety"]


def test_review_accepted_wakes_supervisor_project_only(tmp_path, proj):
    from sf_status import review
    cfg = ServerConfig(enabled=True, state_dir=tmp_path, usage_report=False)
    events.append(tmp_path, "alpha", {"kind": "review_request", "strand": "s1", "round": 2, "title": "T",
                                      "images": [{"name": "01.png", "caption": "", "sha256": "0" * 64}]}, T0)
    events.append(tmp_path, "alpha", {"kind": "review", "strand": "s1", "round": 1, "status": "remarks",
                                      "remarks": True}, T0)
    events.append(tmp_path, "alpha", {"kind": "review", "strand": "s2", "round": 3, "status": "accepted"}, T0)
    got = wake.collect_triggers(cfg, [proj], tmp_path, T0)
    assert "review:s2:3" in got and not any(t.startswith("review:s1") for t in got)
    other = Project(name="beta", title="B", folder=proj.folder)
    events.append(tmp_path, "beta", {"kind": "review", "strand": "s2", "round": 3, "status": "accepted"}, T0)
    assert "review:s2:3" not in wake.collect_triggers(cfg, [other], tmp_path, T0)


def test_rejected_approval_wakes_supervisor_project_only(tmp_path, proj):
    cfg = ServerConfig(enabled=True, state_dir=tmp_path, usage_report=False)
    events.append(tmp_path, "alpha", {"kind": "approval", "strand": "server", "short": "Row-A", "decision": "rejected",
                                      "text": "no"}, T0)
    events.append(tmp_path, "alpha", {"kind": "approval", "strand": "server", "short": "row_b", "decision": "rejected",
                                      "text": "no"}, T0)
    events.append(tmp_path, "alpha", {"kind": "approval", "strand": "server", "short": "row-c", "decision": "approved"}, T0)
    got = wake.collect_triggers(cfg, [proj], tmp_path, T0)
    assert "rejected:row-a" in got and not any(t.startswith("rejected:row-c") or "row_b" in t for t in got)
    other = Project(name="beta", title="B", folder=proj.folder)
    events.append(tmp_path, "beta", {"kind": "approval", "strand": "server", "short": "row-a", "decision": "rejected",
                                     "text": "no"}, T0)
    assert "rejected:row-a" not in wake.collect_triggers(cfg, [other], tmp_path, T0)


def test_rejected_approval_with_unusable_short_raises_notice(tmp_path, proj):
    cfg = ServerConfig(enabled=True, state_dir=tmp_path, usage_report=False)
    events.append(tmp_path, "alpha", {"kind": "approval", "strand": "server", "short": "W1.2", "decision": "rejected",
                                      "text": "no"}, T0)
    t = wake.collect_triggers(cfg, [proj], tmp_path, T0)
    assert not any(x.startswith("rejected:") for x in t)
    wake.commit_triggers(tmp_path, t, T0)
    notes = [e for e in events.read(tmp_path, "alpha")[0] if e["kind"] == "notice"]
    assert len(notes) == 1 and "W1.2" in notes[0]["text"] and "rejection" in notes[0]["text"]


def hosts_marker(state, **hosts):
    p = state / "markers" / "hosts.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({h: {"free_gb": g, "ok": g >= 8} for h, g in hosts.items()}), encoding="utf-8")


def brake_marker(state, *keys):
    p = state / "markers" / "brake.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({k: True for k in keys}), encoding="utf-8")


def test_memory_trigger_when_waiting_row_and_a_host_ok(cfg, state, proj):
    plan(proj, "| alpha | api | yes | now | b | - | - |")
    run(cfg, [proj], state, T0)
    brake_marker(state, "alpha/alpha")
    hosts_marker(state, **{"server-a": 2, "server-b": 20})
    assert run(cfg, [proj], state, T0 + timedelta(minutes=5)).count("memory:alpha") == 1
    assert "memory:alpha" not in run(cfg, [proj], state, T0 + timedelta(minutes=10))


def test_no_memory_trigger_when_all_hosts_low(cfg, state, proj):
    plan(proj, "| alpha | api | yes | now | b | - | - |")
    run(cfg, [proj], state, T0)
    brake_marker(state, "alpha/alpha")
    hosts_marker(state, **{"server-a": 2, "server-b": 3})
    assert "memory:alpha" not in run(cfg, [proj], state, T0 + timedelta(minutes=5))


def test_memory_marker_cleaned_when_row_gone(cfg, state, proj):
    plan(proj, "| beta | api | yes | now | b | - | - |")
    brake_marker(state, "alpha/alpha", "alpha/beta", "other/alpha")
    hosts_marker(state, **{"server-a": 20})
    got = run(cfg, [proj], state, T0)
    assert "memory:alpha" not in got and "memory:beta" in got
    assert json.loads((state / "markers" / "brake.json").read_text()) == {"alpha/beta": True, "other/alpha": True}


def start_file(state, short):
    f = state / "start" / "alpha" / f"{short}.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("**Model:** sonnet\n")


def test_late_start_file_wakes_again_once(cfg, state, proj):
    plan(proj, "| w1 | api | yes | now | b | - | - |")
    assert "approved:w1" in run(cfg, [proj], state, T0)
    assert "approved:w1" not in run(cfg, [proj], state, T0 + timedelta(minutes=3))
    start_file(state, "w1")
    assert "approved:w1" in run(cfg, [proj], state, T0 + timedelta(minutes=6))
    assert "approved:w1" not in run(cfg, [proj], state, T0 + timedelta(minutes=9))


def test_late_start_file_of_a_started_strand_wakes_nobody(cfg, state, proj):
    plan(proj, "| w1 | api | yes | now | b | - | - |")
    run(cfg, [proj], state, T0)
    start_file(state, "w1")
    events.append(state, "alpha", {"kind": "start", "strand": "w1", "topic": "t", "text": "x"}, T0)
    assert "approved:w1" not in run(cfg, [proj], state, T0 + timedelta(minutes=3))


def test_requested_row_without_start_file_asks_for_it_once(cfg, state, proj):
    plan(proj, "| w1 | api | requested | now | b | - | - |", "| w2 | x | no | now | b | - | - |",
         "| zug-1 | x | requested | now | b | - | - |")
    got = run(cfg, [proj], state, T0)
    assert [t for t in got if t.startswith("start-file:")] == ["start-file:w1"]
    assert "start-file:w1" not in run(cfg, [proj], state, T0 + timedelta(minutes=3))
    from sf_status.supervisor import TRIGGER_RE
    assert TRIGGER_RE.match("start-file:w1")


def test_fast_forward_still_asks_for_a_missing_start_file(cfg, state, proj):
    plan(proj, "| w1 | api | requested | now | b | - | - |")
    wake.fast_forward(cfg, [proj], state, T0)
    assert "start-file:w1" in run(cfg, [proj], state, T0 + timedelta(minutes=3))


def test_memory_wake_comes_again_soon_and_needs_a_slot(cfg, state, proj):
    plan(proj, "| alpha | api | yes | now | b | - | - |")
    run(cfg, [proj], state, T0)
    brake_marker(state, "alpha/alpha")
    f = state / "markers" / "hosts.json"
    f.write_text(json.dumps({"server-a": {"ok": True, "slot": False}, "server-b": {"ok": False, "slot": True}}))
    assert "memory:alpha" not in run(cfg, [proj], state, T0 + timedelta(minutes=3))
    hosts_marker(state, **{"server-a": 20})
    assert "memory:alpha" in run(cfg, [proj], state, T0 + timedelta(minutes=6))
    assert "memory:alpha" not in run(cfg, [proj], state, T0 + timedelta(minutes=12))
    assert "memory:alpha" in run(cfg, [proj], state, T0 + timedelta(minutes=27))


def test_azure_devops_row_waits_for_the_main_server_only(cfg, state, proj):
    cfg = replace(cfg, name="server-a")
    proj = replace(proj, ticket_source="azure-devops")
    plan(proj, "| alpha | api | yes | now | b | - | - |")
    run(cfg, [proj], state, T0)
    brake_marker(state, "alpha/alpha")
    hosts_marker(state, **{"server-a": 2, "server-b": 20})
    assert "memory:alpha" not in run(cfg, [proj], state, T0 + timedelta(minutes=3))
    hosts_marker(state, **{"server-a": 20, "server-b": 2})
    assert "memory:alpha" in run(cfg, [proj], state, T0 + timedelta(minutes=6))


def test_row_waiting_for_a_slot_wakes_when_a_host_has_one(cfg, state, proj):
    plan(proj, "| Alpha | api | yes | now | b | - | - |")
    run(cfg, [proj], state, T0)
    slots = state / "markers" / "slots.json"
    slots.write_text(json.dumps({"alpha/alpha": True, "alpha/gone": True}))
    hosts_marker(state, **{"server-a": 20})
    assert "memory:alpha" in run(cfg, [proj], state, T0 + timedelta(minutes=3))
    assert json.loads(slots.read_text()) == {"alpha/alpha": True}


def test_done_after_a_follow_up_wakes_again(cfg, state, proj):
    plan(proj)

    def add(minute, **e):
        events.append(state, "alpha", {"strand": "w1", **e}, T0 + timedelta(minutes=minute))
        return run(cfg, [proj], state, T0 + timedelta(minutes=minute))
    run(cfg, [proj], state, T0)
    assert "done:w1" in add(3, kind="report", state="done", text="x")
    assert "done:w1" not in add(6, kind="report", state="done", text="x")
    add(9, kind="delivered", seq=1)
    assert "done:w1" in add(12, kind="report", state="done", text="x")
