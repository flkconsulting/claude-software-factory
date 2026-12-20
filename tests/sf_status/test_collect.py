import json

import pytest

from datetime import datetime, timezone

from sf_status import collect, effects, events, strand_files as sfl
from sf_status.projects import Project

NOW = 1_800_000_000.0
LIMIT = 45 * 60


@pytest.fixture
def fake(monkeypatch):
    class Fake:
        sessions: list = []
        panes: dict = {}
        started: list = []
        helpers: dict = {}

    f = Fake()
    f.sessions, f.panes, f.started, f.helpers = [], {}, [], {}
    monkeypatch.setattr(effects, "tmux_sessions", lambda: list(f.sessions))
    monkeypatch.setattr(effects, "capture_pane", lambda s: f.panes.get(s))
    monkeypatch.setattr(effects, "tmux_new_session", lambda *a, **k: f.started.append(a) or True)
    return f


@pytest.fixture
def projects(tmp_path):
    return [Project(name="alpha", title="Alpha", folder=str(tmp_path / "work" / "alpha"))]


def report(state, strand, project="alpha", **kw):
    return events.append(state, project, {"kind": "report", "strand": strand, "state": kw.pop("st", "running"),
                                          "text": "x", **kw})


def of_kind(state, kind, project="alpha"):
    return [e for e in events.read(state, project)[0] if e["kind"] == kind]


def write_report(state, short, first, project="alpha"):
    p = state / "reports" / project / f"{short}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(first + "\nbody\n", encoding="utf-8")


def test_report_file_first_line_becomes_event(cfg, state, projects, fake):
    write_report(state, "a", "A DONE")
    collect.collect(cfg, projects, NOW)
    collect.collect(cfg, projects, NOW + 60)
    reps = of_kind(state, "report")
    assert len(reps) == 1
    assert reps[0]["state"] == "done" and reps[0]["source"] == "report-file" and reps[0]["strand"] == "a"
    write_report(state, "a", "A BLOCKED")
    collect.collect(cfg, projects, NOW + 120)
    assert [e["state"] for e in of_kind(state, "report")] == ["done", "blocked"]
    write_report(state, "b", "no state here")
    collect.collect(cfg, projects, NOW + 180)
    assert len(of_kind(state, "report")) == 2



def test_in_progress_line_rearms_done(cfg, state, projects, fake):
    write_report(state, "a", "A DONE")
    collect.collect(cfg, projects, NOW)
    write_report(state, "a", "A IN PROGRESS")
    collect.collect(cfg, projects, NOW + 60)
    assert [e["state"] for e in of_kind(state, "report")] == ["done"]
    write_report(state, "a", "A DONE")
    collect.collect(cfg, projects, NOW + 120)
    assert [e["state"] for e in of_kind(state, "report")] == ["done", "done"]

def running(cfg, state, projects, fake, pane="busy\n"):
    report(state, "a")
    fake.sessions = [("alpha-a", projects[0].folder + "-a")]
    fake.panes = {"alpha-a": pane}


def test_stall_event_and_notice_once(cfg, state, projects, fake):
    running(cfg, state, projects, fake)
    collect.collect(cfg, projects, NOW)
    s = collect.collect(cfg, projects, NOW + LIMIT)
    assert len(of_kind(state, "stall")) == 1
    st = of_kind(state, "stall")[0]
    assert st["session"] == "alpha-a" and st["strand"] == "a" and st["minutes"] >= 45
    assert [n["level"] for n in of_kind(state, "notice")] == ["warning"]
    assert s.strands["alpha/a"].stalled is True
    s = collect.collect(cfg, projects, NOW + 2 * LIMIT)
    assert len(of_kind(state, "stall")) == 1 and len(of_kind(state, "notice")) == 1
    fake.panes["alpha-a"] = "changed\n"
    s = collect.collect(cfg, projects, NOW + 2 * LIMIT + 60)
    assert s.strands["alpha/a"].stalled is False
    assert fake.started == []


@pytest.mark.parametrize("who", ["human", "heavy-run"])
def test_waiting_for_human_not_stalled(cfg, state, projects, fake, who):
    report(state, "a", st="waiting", waiting_for=who)
    fake.sessions = [("alpha-a", projects[0].folder + "-a")]
    fake.panes = {"alpha-a": "same\n"}
    collect.collect(cfg, projects, NOW)
    collect.collect(cfg, projects, NOW + 3 * LIMIT)
    assert of_kind(state, "stall") == []


def test_done_strand_not_checked(cfg, state, projects, fake):
    report(state, "a", st="done")
    fake.sessions = [("alpha-a", projects[0].folder + "-a")]
    fake.panes = {"alpha-a": "same\n"}
    collect.collect(cfg, projects, NOW)
    collect.collect(cfg, projects, NOW + 3 * LIMIT)
    assert of_kind(state, "stall") == [] and of_kind(state, "notice") == []


def test_unknown_tmux_session_hint_once(cfg, state, projects, fake):
    fake.sessions = [("alpha-zzz", projects[0].folder + "-zzz"), ("elsewhere", "/nowhere")]
    fake.panes = {}
    collect.collect(cfg, projects, NOW)
    collect.collect(cfg, projects, NOW + 60)
    notes = of_kind(state, "notice")
    assert len(notes) == 1 and notes[0]["strand"] == "server" and notes[0]["level"] == "info"


def test_gone_session_hint_once(cfg, state, projects, fake):
    report(state, "a")
    collect.collect(cfg, projects, NOW)
    collect.collect(cfg, projects, NOW + 60)
    notes = of_kind(state, "notice")
    assert len(notes) == 1 and notes[0]["strand"] == "a"
    fake.sessions = [("alpha-a", projects[0].folder + "-a")]
    fake.panes = {"alpha-a": "x\n"}
    collect.collect(cfg, projects, NOW + 120)
    fake.sessions = []
    collect.collect(cfg, projects, NOW + 180)
    assert len(of_kind(state, "notice")) == 2


def test_gone_session_with_report_file_is_quiet(cfg, state, projects, fake):
    report(state, "a")
    write_report(state, "a", "A DONE")
    collect.collect(cfg, projects, NOW)
    assert of_kind(state, "notice") == []


def test_no_restart(cfg, state, projects, fake):
    report(state, "a")
    collect.collect(cfg, projects, NOW)
    collect.collect(cfg, projects, NOW + 3 * LIMIT)
    assert fake.started == []


def test_tmux_missing_is_empty(cfg, state, projects, monkeypatch):
    import subprocess

    def boom(*a, **k):
        raise FileNotFoundError("tmux")

    monkeypatch.setattr(subprocess, "run", boom)
    assert effects.tmux_sessions() == []
    s = collect.collect(cfg, projects, NOW)
    assert s.strands == {}


def test_state_views(cfg, state, projects, fake):
    report(state, "a", branch="feature/x")
    events.append(state, "alpha", {"kind": "question", "strand": "a", "id": "a-1", "question": "q",
                                   "background": "b", "recommendation": "r"})
    events.append(state, "alpha", {"kind": "task", "strand": "a", "id": "t1", "title": "T", "why": "w"})
    fake.sessions = [("alpha-a", projects[0].folder + "-a")]
    fake.panes = {"alpha-a": "x\n"}
    runs = state / "supervisor" / "runs"
    runs.mkdir(parents=True)
    (runs / "1.json").write_text(json.dumps({"start": "t", "result": "ok"}))
    (runs / "2.json").write_text("not json")
    s = collect.collect(cfg, projects, NOW)
    v = s.strands["alpha/a"]
    assert v.state == "running" and v.branch == "feature/x" and v.text == "x"
    assert [q["id"] for q in s.questions] == ["a-1"]
    assert [t["id"] for t in s.tasks] == ["t1"]
    assert len(s.runs) == 1 and s.usage is None and s.recent


def test_supervisor_strand_excluded_from_gone_and_stall(cfg, state, projects, fake):
    report(state, "supervisor")
    collect.collect(cfg, projects, NOW)
    assert of_kind(state, "notice") == []
    fake.sessions = [("alpha-supervisor", projects[0].folder + "-supervisor")]
    fake.panes = {"alpha-supervisor": "same\n"}
    collect.collect(cfg, projects, NOW)
    collect.collect(cfg, projects, NOW + 3 * LIMIT)
    assert of_kind(state, "stall") == [] and of_kind(state, "notice") == []


def test_stall_marker_reset_after_leaving_checked_states(cfg, state, projects, fake):
    running(cfg, state, projects, fake, pane="same\n")
    collect.collect(cfg, projects, NOW)
    report(state, "a", st="waiting", waiting_for="human")
    collect.collect(cfg, projects, NOW + 3 * LIMIT)
    report(state, "a", st="running")
    s = collect.collect(cfg, projects, NOW + 3 * LIMIT + 60)
    assert of_kind(state, "stall") == []
    assert s.strands["alpha/a"].stalled is False


def test_stall_marker_reset_when_session_disappears(cfg, state, projects, fake):
    running(cfg, state, projects, fake, pane="same\n")
    collect.collect(cfg, projects, NOW)
    fake.sessions = []
    collect.collect(cfg, projects, NOW + 3 * LIMIT)
    fake.sessions = [("alpha-a", projects[0].folder + "-a")]
    collect.collect(cfg, projects, NOW + 3 * LIMIT + 60)
    assert of_kind(state, "stall") == []


def test_launched_strand_without_report_is_known(cfg, state, projects, fake):
    events.append(state, "alpha", {"kind": "start", "strand": "zzz", "topic": "t", "text": "started"})
    fake.sessions = [("alpha-zzz", projects[0].folder + "-zzz")]
    fake.panes = {"alpha-zzz": "x\n"}
    collect.collect(cfg, projects, NOW)
    collect.collect(cfg, projects, NOW + 60)
    assert of_kind(state, "notice") == []
    assert of_kind(state, "stall") == []


def test_launched_strand_without_report_is_not_reported_gone(cfg, state, projects, fake):
    events.append(state, "alpha", {"kind": "start", "strand": "zzz", "topic": "t", "text": "started"})
    collect.collect(cfg, projects, NOW)
    assert of_kind(state, "notice") == []


def test_server_strand_that_died_is_reported_gone(cfg, state, projects, fake):
    start = {"kind": "start", "topic": "t", "text": "started", "model": "sonnet"}
    events.append(state, "alpha", {**start, "strand": "early"}, _at(NOW - 600))  # never reported
    events.append(state, "alpha", {**start, "strand": "fresh"}, _at(NOW - 60))
    events.append(state, "alpha", {**start, "strand": "old"}, _at(NOW - 3 * 86400))
    report(state, "a")
    write_report(state, "a", "A IN PROGRESS")  # strands keep this line while they work
    collect.collect(cfg, projects, NOW)
    assert sorted(n["strand"] for n in of_kind(state, "notice")) == ["a", "early"]


def _at(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc)


def _visible_titles(s):
    return [n["title"] for n in s.notices]


def test_stall_notice_dropped_after_strand_done(cfg, state, projects, fake):
    running(cfg, state, projects, fake)
    events.append(state, "alpha", {"kind": "notice", "strand": "a", "level": "info",
                                   "title": "a: own note", "text": "keep me"}, _at(NOW))
    collect.collect(cfg, projects, NOW)
    s = collect.collect(cfg, projects, NOW + LIMIT)
    assert "a: possibly stalled" in _visible_titles(s)
    write_report(state, "a", "A DONE")
    s = collect.collect(cfg, projects, NOW + LIMIT + 60)
    assert "a: possibly stalled" not in _visible_titles(s)
    assert "a: own note" in _visible_titles(s)
    assert len([n for n in of_kind(state, "notice") if n["title"] == "a: possibly stalled"]) == 1  # log untouched


def test_stall_notice_kept_while_strand_runs(cfg, state, projects, fake):
    running(cfg, state, projects, fake)
    collect.collect(cfg, projects, NOW)
    collect.collect(cfg, projects, NOW + LIMIT)
    events.append(state, "alpha", {"kind": "report", "strand": "a", "state": "running", "text": "x"},
                  _at(NOW + LIMIT + 30))
    s = collect.collect(cfg, projects, NOW + LIMIT + 60)
    assert "a: possibly stalled" in _visible_titles(s)


def test_gone_notice_dropped_after_strand_blocked(cfg, state, projects, fake):
    events.append(state, "alpha", {"kind": "report", "strand": "a", "state": "running", "text": "x"}, _at(NOW))
    s = collect.collect(cfg, projects, NOW)
    assert "a: tmux session missing" in _visible_titles(s)
    events.append(state, "alpha", {"kind": "report", "strand": "a", "state": "blocked", "text": "x"}, _at(NOW + 30))
    s = collect.collect(cfg, projects, NOW + 60)
    assert "a: tmux session missing" not in _visible_titles(s)
    events.append(state, "alpha", {"kind": "report", "strand": "a", "state": "running", "text": "rework"},
                  _at(NOW + 90))
    fake.sessions = [("alpha-a", projects[0].folder + "-a")]
    fake.panes = {"alpha-a": "busy\n"}
    s = collect.collect(cfg, projects, NOW + 120)
    assert "a: tmux session missing" not in _visible_titles(s)


def test_running_strand_sessions_counts_unreadable_events_as_running(state, projects, fake, monkeypatch):
    fake.sessions = [("alpha-a", str(state / "work" / "alpha-a")), ("alpha-supervisor", str(state / "work" / "alpha"))]

    def boom(*a, **k):
        raise OSError("denied")
    monkeypatch.setattr(events, "read", boom)
    assert collect.running_strand_sessions(projects, "alpha", state) == ["alpha-a"]


def test_collect_survives_usage_error(cfg, state, projects, fake, monkeypatch):
    from dataclasses import replace
    from sf_status import usage as usage_mod

    def boom(*a, **k):
        raise RuntimeError("changed format")

    monkeypatch.setattr(usage_mod, "summarize", boom)
    report(state, "a")
    s = collect.collect(replace(cfg, usage_report=True), projects, NOW)
    assert s.usage is None and "alpha/a" in s.strands


def _waiting_local(cfg, state, projects, fake, what):
    report(state, "a", st="waiting", waiting_for=what)
    fake.sessions = [("alpha-a", projects[0].folder + "-a")]
    fake.panes = {"alpha-a": "same\n"}
    collect.collect(cfg, projects, NOW)
    collect.collect(cfg, projects, NOW + 3 * LIMIT)


def test_waiting_for_local_not_stalled(cfg, state, projects, fake):
    _local_request(state)
    _waiting_local(cfg, state, projects, fake, "local a-l1")
    assert of_kind(state, "stall") == []


def test_waiting_for_local_without_request_is_stalled(cfg, state, projects, fake):
    _waiting_local(cfg, state, projects, fake, "local a-l1")
    assert len(of_kind(state, "stall")) == 1


def test_waiting_for_local_after_result_is_stalled(cfg, state, projects, fake):
    _local_request(state)
    _local_result(state)
    _waiting_local(cfg, state, projects, fake, "local a-l1")
    assert len(of_kind(state, "stall")) == 1


def test_waiting_for_localhost_still_stalled(cfg, state, projects, fake):
    _waiting_local(cfg, state, projects, fake, "localhost db")
    assert len(of_kind(state, "stall")) == 1


def _local_request(state, rid="a-l1", strand="a", at=NOW):
    events.append(state, "alpha", {"kind": "local_request", "strand": strand, "id": rid, "step": "build",
                                   "branch": "feature/x", "commit": "abc1234"}, _at(at))


def _local_result(state, rid="a-l1", st="ok", text="fine", strand="a", at=NOW):
    events.append(state, "alpha", {"kind": "local_result", "strand": strand, "request_id": rid,
                                   "state": st, "text": text}, _at(at))


def _local_notices(state):
    return [n for n in of_kind(state, "notice") if n["title"].startswith("local step ")]


def test_local_notice_once_after_hours(cfg, state, projects, fake):
    _local_request(state)
    collect.collect(cfg, projects, NOW + 7 * 3600)
    assert _local_notices(state) == []
    collect.collect(cfg, projects, NOW + 9 * 3600)
    notes = _local_notices(state)
    assert len(notes) == 1 and notes[0]["level"] == "warning" and "a-l1" in notes[0]["title"]
    assert notes[0]["strand"] == "a"
    collect.collect(cfg, projects, NOW + 20 * 3600)
    assert len(_local_notices(state)) == 1


def test_local_notice_respects_config(cfg, state, projects, fake):
    import dataclasses
    _local_request(state)
    collect.collect(dataclasses.replace(cfg, local_notice_hours=1), projects, NOW + 2 * 3600)
    assert len(_local_notices(state)) == 1


def test_local_notice_hidden_after_result(cfg, state, projects, fake):
    _local_request(state)
    s = collect.collect(cfg, projects, NOW + 9 * 3600)
    assert "local step a-l1 waiting" in _visible_titles(s)
    _local_result(state, at=NOW + 9 * 3600 + 30)
    s = collect.collect(cfg, projects, NOW + 9 * 3600 + 60)
    assert "local step a-l1 waiting" not in _visible_titles(s)
    assert len(_local_notices(state)) == 1  # log untouched


def test_local_notice_not_for_answered_request(cfg, state, projects, fake):
    _local_request(state)
    _local_result(state, at=NOW + 60)
    s = collect.collect(cfg, projects, NOW + 20 * 3600)
    assert _local_notices(state) == [] and s.local == []


def test_state_local_lists_open_with_last_result(cfg, state, projects, fake):
    _local_request(state)
    _local_result(state, st="failed", text="boom", at=NOW + 60)
    _local_request(state, rid="a-l2", at=NOW + 120)
    s = collect.collect(cfg, projects, NOW + 180)
    assert len(s.local) == 1
    e = s.local[0]
    assert e["id"] == "a-l2" and e["last_result"] == "failed: boom" and e["project"] == "alpha"
    assert e["strand"] == "a" and e["step"] == "build" and e["branch"] == "feature/x"
    assert e["commit"] == "abc1234" and e["since"]


def test_dismissed_notice_hidden_log_untouched(cfg, state, projects, fake):
    events.append(state, "alpha", {"kind": "notice", "strand": "a", "level": "warning",
                                   "title": "keep", "text": "x"}, _at(NOW))
    events.append(state, "alpha", {"kind": "notice", "strand": "a", "level": "warning",
                                   "title": "gone", "text": "x"}, _at(NOW))
    t = of_kind(state, "notice")[0]["time"]
    events.append(state, "alpha", {"kind": "dismiss", "strand": "a", "notice_time": t,
                                   "notice_title": "gone"}, _at(NOW + 1))
    s = collect.collect(cfg, projects, NOW + 2)
    assert _visible_titles(s) == ["keep"]
    assert len(of_kind(state, "notice")) == 2


BROKEN = ("| nr | since | kind | rank | effort | state | version | source | summary |\n"
          "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
          "| T-1 | 2026-01-01 | bug | normal | S | new | | customer A | one |\n"
          "| T-1 | 2026-01-01 | bug | normal | S | new | | customer A | two |\n")
FIXED = BROKEN.rsplit("| T-1", 1)[0]


def _tickets_file(projects, text):
    from pathlib import Path
    d = Path(projects[0].folder) / "planning"
    d.mkdir(parents=True, exist_ok=True)
    (d / "TICKETS.md").write_text(text, encoding="utf-8")


def _ticket_notices(state):
    return [n for n in of_kind(state, "notice") if n["title"].startswith("ticket ")]


def test_ticket_notice_once(cfg, state, projects, fake):
    _tickets_file(projects, BROKEN)
    collect.collect(cfg, projects, NOW)
    collect.collect(cfg, projects, NOW + 60)
    notes = _ticket_notices(state)
    assert [n["title"] for n in notes] == ["ticket T-1: number-duplicate"]
    assert notes[0]["level"] == "info" and notes[0]["strand"] == "server"
    marker = state / "markers" / "tickets.json"
    assert json.loads(marker.read_text())["noticed"] == ["alpha/T-1/number-duplicate"]
    _tickets_file(projects, FIXED)
    collect.collect(cfg, projects, NOW + 120)
    assert json.loads(marker.read_text())["noticed"] == []
    _tickets_file(projects, BROKEN)
    collect.collect(cfg, projects, NOW + 180)
    assert len(_ticket_notices(state)) == 2


def test_no_ticket_files_no_marker_no_event(cfg, state, projects, fake):
    collect.collect(cfg, projects, NOW)
    assert not (state / "markers" / "tickets.json").exists()
    assert of_kind(state, "notice") == []
    from pathlib import Path
    root = Path(__file__).resolve().parents[2] / "templates" / "planning"
    d = Path(projects[0].folder) / "planning"
    d.mkdir(parents=True)
    for name in ("TICKETS.md", "RELEASES.md"):
        (d / name).write_text((root / name).read_text(encoding="utf-8"), encoding="utf-8")
    collect.collect(cfg, projects, NOW + 60)
    assert not (state / "markers" / "tickets.json").exists()
    assert of_kind(state, "notice") == []


def test_workbench_skips_ticket_release_and_backport_checks(cfg, state, projects, fake, monkeypatch):
    import dataclasses
    _tickets_file(projects, BROKEN)
    _releases_file(projects)
    monkeypatch.setattr(effects, "git_cherry", lambda *a: ["a" * 40])
    collect.collect(dataclasses.replace(cfg, role="workbench"), projects, NOW)
    assert of_kind(state, "notice") == []
    assert not (state / "markers" / "tickets.json").exists()


def test_ticket_checks_without_train(cfg, state, projects, fake):
    _tickets_file(projects, BROKEN)
    collect.collect(cfg, projects, NOW)
    assert len(_ticket_notices(state)) == 1


RELEASES = ("## Versions\n\n| version | line | state |\n| --- | --- | --- |\n"
            "| 2.0.0 | release/2.0 | testing |\n")


def _releases_file(projects, text=RELEASES):
    from pathlib import Path
    d = Path(projects[0].folder) / "planning"
    d.mkdir(parents=True, exist_ok=True)
    (d / "RELEASES.md").write_text(text, encoding="utf-8")


def _backport_notices(state):
    return [n["title"] for n in of_kind(state, "notice") if n["title"].startswith("backport ")]


def test_backport_notice_once_per_commit(cfg, state, projects, fake, monkeypatch):
    _releases_file(projects)
    answer = {"v": ["a" * 40, "b" * 40]}
    monkeypatch.setattr(effects, "git_cherry", lambda *a: answer["v"])
    for i in range(3):
        collect.collect(cfg, projects, NOW + i * 60)
    assert sorted(_backport_notices(state)) == ["backport 2.0.0: " + "a" * 12 + " missing",
                                                "backport 2.0.0: " + "b" * 12 + " missing"]
    answer["v"] = ["b" * 40]
    collect.collect(cfg, projects, NOW + 300)
    assert len(_backport_notices(state)) == 2
    answer["v"] = None  # branch gone or git failed: old keys are kept
    collect.collect(cfg, projects, NOW + 360)
    answer["v"] = ["b" * 40]  # branch is back, b is still missing
    collect.collect(cfg, projects, NOW + 420)
    assert len(_backport_notices(state)) == 2


def test_backport_keys_survive_releases_file_gone_for_one_run(cfg, state, projects, fake, monkeypatch):
    _releases_file(projects)
    monkeypatch.setattr(effects, "git_cherry", lambda *a: ["a" * 40])
    collect.collect(cfg, projects, NOW)
    assert len(_backport_notices(state)) == 1
    from pathlib import Path
    path = Path(projects[0].folder) / "planning" / "RELEASES.md"
    path.rename(path.with_name("RELEASES.md.off"))
    collect.collect(cfg, projects, NOW + 60)
    path.with_name("RELEASES.md.off").rename(path)
    collect.collect(cfg, projects, NOW + 120)
    assert len(_backport_notices(state)) == 1


def test_backport_without_releases_file_no_git_call(cfg, state, projects, fake, monkeypatch):
    calls = []
    monkeypatch.setattr(effects, "git_cherry", lambda *a: calls.append(a) or [])
    collect.collect(cfg, projects, NOW)
    assert calls == []


def test_state_tickets_filled_only_with_file(cfg, state, projects, fake):
    assert collect.collect(cfg, projects, NOW).tickets == []
    _tickets_file(projects, "| nr | since | kind | rank | state | version | summary |\n"
                            "| --- | --- | --- | --- | --- | --- | --- |\n"
                            "| T-1 | 2026-01-01 | bug | critical | new | | boom |\n")
    got = collect.collect(cfg, projects, NOW).tickets
    assert [o["project"] for o in got] == ["alpha"]
    assert got[0]["bugs"][0]["nr"] == "T-1" and got[0]["next"] == []


def test_state_train_only_with_train_on(cfg, state, projects, fake):
    assert collect.collect(cfg, projects, NOW).train == []
    projects[0].train = True
    got = collect.collect(cfg, projects, NOW).train
    assert len(got) == 1 and got[0]["project"] == "alpha"
    assert (got[0]["in"], got[0]["working"], got[0]["waiting"], got[0]["on_test"]) == (0, 0, 0, [])
    assert not (state / "markers" / "train.json").exists()


def test_strand_view_has_start_fields(cfg, state, projects, fake):
    events.append(state, "alpha", {"kind": "start", "strand": "s1", "topic": "Login", "text": "t",
                                   "wave": "2", "order": 1, "model": "sonnet"})
    report(state, "s1", progress=20)
    report(state, "s1", progress=40)
    report(state, "s1", text="no progress here")
    view = collect.collect(cfg, projects, NOW).strands["alpha/s1"]
    assert (view.topic, view.wave, view.order, view.model, view.progress) == ("Login", "2", "1", "sonnet", 40)
    assert view.usd is None


def test_strand_view_without_start_has_defaults(cfg, state, projects, fake):
    report(state, "s2")
    view = collect.collect(cfg, projects, NOW).strands["alpha/s2"]
    assert (view.topic, view.wave, view.order, view.model, view.progress) == ("", "", "", "", None)


def _ago(seconds_ago):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(NOW - seconds_ago, timezone.utc)


def test_board_latest_note_quota_tomorrow(cfg, state, projects, fake):
    ev = lambda e, ago: events.append(state, "alpha", {"strand": "watcher", **e}, _ago(ago))
    ev({"kind": "note", "text": "old"}, 300)
    ev({"kind": "note", "text": "new"}, 200)
    ev({"kind": "note", "text": "to sup", "to": "supervisor", "id": "n1"}, 100)
    ev({"kind": "quota", "text": "50"}, 300)
    ev({"kind": "quota", "text": "60"}, 200)
    ev({"kind": "tomorrow", "lines": ["a"]}, 300)
    ev({"kind": "tomorrow", "lines": ["b", "c"]}, 200)
    s = collect.collect(cfg, projects, NOW)
    assert s.board == [{"project": "alpha", "note": "new", "note_time": _ago(200).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "quota": "60", "tomorrow": ["b", "c"]}]


def test_board_quota_cleared_and_empty_project_omitted(cfg, state, projects, fake):
    events.append(state, "alpha", {"kind": "quota", "strand": "watcher", "text": "50"}, _ago(200))
    events.append(state, "alpha", {"kind": "quota", "strand": "watcher", "text": ""}, _ago(100))
    assert collect.collect(cfg, projects, NOW).board == []


def test_info_ignored_and_nudge_last_24h(cfg, state, projects, fake):
    events.append(state, "alpha", {"kind": "ignored", "strand": "server", "target": "question:a-1",
                                   "reason": "already answered", "source": "page"}, _ago(200))
    events.append(state, "alpha", {"kind": "nudge", "strand": "s1", "case": "hung", "text": "nudged s1"}, _ago(100))
    events.append(state, "alpha", {"kind": "ignored", "strand": "server", "target": "task:t1",
                                   "reason": "already done", "source": "cli"}, _ago(25 * 3600))
    got = collect.collect(cfg, projects, NOW).info
    assert [(i["kind"], i["text"], i["strand"]) for i in got] == [
        ("nudge", "nudged s1", "s1"), ("ignored", "question:a-1: already answered (page)", "server")]
    assert got[0]["project"] == "alpha" and got[0]["time"] == _ago(100).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_info_includes_shown_info_notices(cfg, state, projects, fake):
    events.append(state, "alpha", {"kind": "notice", "strand": "a", "level": "info",
                                   "title": "a: shown", "text": "hello"}, _ago(300))
    events.append(state, "alpha", {"kind": "notice", "strand": "a", "level": "info",
                                   "title": "a: gone", "text": "dismissed"}, _ago(250))
    events.append(state, "alpha", {"kind": "notice", "strand": "a", "level": "warning",
                                   "title": "a: warn", "text": "not info"}, _ago(200))
    events.append(state, "alpha", {"kind": "notice", "strand": "a", "level": "info",
                                   "title": "a: old", "text": "too old"}, _ago(25 * 3600))
    events.append(state, "alpha", {"kind": "nudge", "strand": "s1", "case": "hung", "text": "nudged s1"}, _ago(100))
    gone = _ago(250).strftime("%Y-%m-%dT%H:%M:%SZ")
    events.append(state, "alpha", {"kind": "dismiss", "strand": "watcher", "notice_time": gone,
                                   "notice_title": "a: gone"}, _ago(50))
    got = collect.collect(cfg, projects, NOW).info
    assert [(i["kind"], i["text"], i["strand"]) for i in got] == [
        ("nudge", "nudged s1", "s1"), ("notice", "a: shown: hello", "a")]


def test_info_notice_not_lost_behind_notice_cap(cfg, state, projects, fake):
    events.append(state, "alpha", {"kind": "notice", "strand": "a", "level": "info",
                                   "title": "a: early", "text": "kept"}, _ago(2000))
    for i in range(collect.MAX_NOTICES):
        events.append(state, "alpha", {"kind": "notice", "strand": "a", "level": "warning",
                                       "title": f"a: w{i}", "text": "warn"}, _ago(1000 - i))
    got = collect.collect(cfg, projects, NOW)
    assert [i["text"] for i in got.info] == ["a: early: kept"]
    assert len(got.notices) == collect.MAX_NOTICES


def test_info_at_most_20(cfg, state, projects, fake):
    for i in range(25):
        events.append(state, "alpha", {"kind": "nudge", "strand": "s1", "case": "hung", "text": f"n{i}"},
                      _ago(1000 - i))
    got = collect.collect(cfg, projects, NOW).info
    assert len(got) == 20 and got[0]["text"] == "n24"


# ---- workbench (remote) strands --------------------------------------------------------------

from pathlib import Path  # noqa: E402

from sf_status import brake  # noqa: E402
from sf_status.config import ServerConfig, Workbench  # noqa: E402
from sf_status.pickup import Snapshot  # noqa: E402

GB = 1048576


@pytest.fixture
def wcfg(tmp_path):
    return ServerConfig(enabled=True, state_dir=tmp_path, usage_report=False, name="server-a",
                        workbenches=(Workbench("server-b", "user@server-b", "proj-a", Path("/home/user/proj-a")),))


@pytest.fixture
def wprojects(tmp_path):
    return [Project(name="proj-a", title="A", folder=str(tmp_path / "proj-a"))]


@pytest.fixture(autouse=True)
def _quiet_meminfo(monkeypatch):
    monkeypatch.setattr(effects, "read_meminfo", lambda host=None: "MemTotal: 16777216 kB\nMemAvailable: 12582912 kB\n")


def start(state, strand="x", host="server-b", project="proj-a"):
    ev = {"kind": "start", "strand": strand, "topic": "t", "text": "go"}
    if host:
        ev["host"] = host
    events.append(state, project, ev)


def snap(host="server-b", **kw):
    return Snapshot(host, **{"ok": True, "reachable": True, **kw})


def rsnap(pane="h1", **kw):
    return snap(sessions=[("proj-a-x", "/home/user/proj-a-x")], signals={"proj-a-x": {"pane_hash": pane}}, **kw)


def titles(state, project="proj-a"):
    return [e["title"] for e in of_kind(state, "notice", project)]


def test_remote_stall_same_notice_as_local(wcfg, state, wprojects, fake):
    start(state)
    report(state, "x", "proj-a")
    snaps = {"server-b": rsnap()}
    collect.collect(wcfg, wprojects, NOW, remote=snaps)
    assert titles(state) == []
    collect.collect(wcfg, wprojects, NOW + LIMIT - 60, remote=snaps)
    assert titles(state) == []
    result = collect.collect(wcfg, wprojects, NOW + LIMIT, remote=snaps)
    assert titles(state) == ["x: possibly stalled"]
    assert [e["session"] for e in of_kind(state, "stall", "proj-a")] == ["proj-a-x"]
    assert result.strands["proj-a/x"].stalled is True and result.strands["proj-a/x"].host == "server-b"
    collect.collect(wcfg, wprojects, NOW + LIMIT + 600, remote=snaps)
    assert titles(state) == ["x: possibly stalled"]  # once per stall


def test_remote_changed_pane_restarts_measurement(wcfg, state, wprojects, fake):
    start(state)
    report(state, "x", "proj-a")
    collect.collect(wcfg, wprojects, NOW, remote={"server-b": rsnap("h1")})
    collect.collect(wcfg, wprojects, NOW + LIMIT, remote={"server-b": rsnap("h2")})
    assert titles(state) == []


def test_remote_strand_not_gone_when_session_listed(wcfg, state, wprojects, fake):
    start(state)
    report(state, "x", "proj-a")
    collect.collect(wcfg, wprojects, NOW, remote={"server-b": rsnap()})
    assert titles(state) == []
    collect.collect(wcfg, wprojects, NOW + 60, remote={"server-b": snap()})  # answered, session gone
    assert titles(state) == ["x: tmux session missing"]


def test_unreachable_host_no_stall_no_gone_notice_and_flag(wcfg, state, wprojects, fake):
    start(state)
    report(state, "x", "proj-a")
    collect.collect(wcfg, wprojects, NOW, remote={"server-b": rsnap()})
    before = (state / "events" / "proj-a.jsonl").read_bytes()
    stall_marker = (state / "markers" / "stall.json").read_text()
    down = {"server-b": Snapshot("server-b", fails=2, down=True)}
    result = collect.collect(wcfg, wprojects, NOW + 3 * LIMIT, remote=down)
    assert result.strands["proj-a/x"].unreachable is True
    assert (state / "events" / "proj-a.jsonl").read_bytes() == before
    assert (state / "markers" / "stall.json").read_text() == stall_marker  # measurement is kept, not reset
    assert fake.started == []
    # without a pickup result nothing is known: no flag, no notices either
    result = collect.collect(wcfg, wprojects, NOW + 4 * LIMIT)
    assert result.strands["proj-a/x"].unreachable is False and titles(state) == []


def test_version_mismatch_host_not_measured(wcfg, state, wprojects, fake):
    start(state)
    report(state, "x", "proj-a")
    snaps = {"server-b": Snapshot("server-b", ok=False, reachable=True, version_ok=False)}
    result = collect.collect(wcfg, wprojects, NOW, remote=snaps)
    assert titles(state) == [] and result.strands["proj-a/x"].unreachable is False


def test_remote_report_mirrored_to_local_reports_dir(wcfg, state, wprojects, fake):
    start(state)
    report(state, "x", "proj-a")
    text = "X DONE\n\n## Open points\n- one\n"
    collect.collect(wcfg, wprojects, NOW, remote={"server-b": snap(reports={"x": text})})
    assert (state / "reports" / "proj-a" / "x.md").read_text() == text
    assert not list((state / "reports" / "proj-a").glob("*.tmp"))
    reps = [e for e in of_kind(state, "report", "proj-a") if e.get("source") == "report-file"]
    assert len(reps) == 1 and reps[0]["state"] == "done" and reps[0]["text"] == "Report: X DONE"
    collect.collect(wcfg, wprojects, NOW + 60, remote={"server-b": snap(reports={"x": text})})
    assert len([e for e in of_kind(state, "report", "proj-a") if e.get("source") == "report-file"]) == 1


def test_mirrored_report_counts_as_report_file(wcfg, state, wprojects, fake):
    start(state)
    report(state, "x", "proj-a")
    collect.collect(wcfg, wprojects, NOW, remote={"server-b": snap(reports={"x": "X DONE\n"})})
    assert titles(state) == []  # no "session missing": the report file exists


def test_mirror_never_overwrites_local_strand_report(wcfg, state, wprojects, fake):
    start(state, host="")
    write_report(state, "x", "X DONE", project="proj-a")
    local = (state / "reports" / "proj-a" / "x.md").read_bytes()
    collect.collect(wcfg, wprojects, NOW, remote={"server-b": snap(reports={"x": "X BLOCKED\nremote\n"})})
    assert (state / "reports" / "proj-a" / "x.md").read_bytes() == local
    assert "report x not mirrored" in (state / "run.log").read_text()


def test_mirror_only_for_strands_started_on_that_host(wcfg, state, wprojects, fake):
    start(state, "y", host="server-c")
    collect.collect(wcfg, wprojects, NOW, remote={"server-b": snap(reports={"y": "Y DONE\n", "unknown": "Z DONE\n"})})
    assert not (state / "reports" / "proj-a").exists()


def test_mirrored_truncated_report_keeps_marker_line(wcfg, state, wprojects, fake):
    start(state)
    report(state, "x", "proj-a")
    text = "X DONE\n" + "body\n" * 10 + "[truncated by export]"
    collect.collect(wcfg, wprojects, NOW, remote={"server-b": snap(reports={"x": text})})
    assert (state / "reports" / "proj-a" / "x.md").read_text().endswith("[truncated by export]")
    assert [e["state"] for e in of_kind(state, "report", "proj-a") if e.get("source") == "report-file"] == ["done"]


def test_not_ok_snapshot_mirrors_nothing(wcfg, state, wprojects, fake):
    start(state)
    collect.collect(wcfg, wprojects, NOW, remote={"server-b": Snapshot("server-b", reports={"x": "X DONE\n"})})
    assert not (state / "reports" / "proj-a").exists()


def rows(result):
    return {r["name"]: r for r in result.hosts}


def test_state_hosts_rows(tmp_path, state, wprojects, fake):
    two = (Workbench("server-b", "user@server-b", "proj-a", Path("/home/user/proj-a")),
           Workbench("server-c", "user@server-c", "proj-a", Path("/home/user/proj-a")),
           Workbench("server-d", "user@server-d", "proj-a", Path("/home/user/proj-a")))
    cfg = ServerConfig(enabled=True, state_dir=tmp_path, usage_report=False, name="server-a", workbenches=two)
    start(state)
    report(state, "x", "proj-a")
    fake.sessions = [("proj-a-y", str(tmp_path / "proj-a"))]
    brake.reserve(state, "server-b", collect.datetime.fromtimestamp(NOW, collect.timezone.utc))
    snaps = {"server-b": snap(mem=brake.Mem(16 * GB, 9 * GB),  # 9 - 5 reserved = 4 < 8
                              sessions=[("proj-a-x", "/home/user/proj-a-x")]),
             "server-c": Snapshot("server-c", fails=2, down=True),
             "server-d": snap("server-d", mem=brake.Mem(16 * GB, 12 * GB))}
    got = rows(collect.collect(cfg, wprojects, NOW, remote=snaps))
    assert [r["name"] for r in collect.collect(cfg, wprojects, NOW, remote=snaps).hosts] == [
        "server-a", "server-b", "server-c", "server-d"]
    assert got["server-a"] == {"name": "server-a", "role": "main", "free_gb": 12.0, "total_gb": 16.0,
                               "reserved_gb": 0.0, "min_free_gb": 8, "brake": "ok", "strands": 0,
                               "slots": 1, "max_strands": 4}
    assert (got["server-b"]["slots"], got["server-b"]["max_strands"]) == (1, 4)
    assert got["server-c"]["slots"] is None and got["server-c"]["max_strands"] == 4
    assert got["server-b"]["brake"] == "low" and got["server-b"]["free_gb"] == 4.0
    assert got["server-b"]["reserved_gb"] == 5.0 and got["server-b"]["strands"] == 1
    assert got["server-b"]["role"] == "workbench"
    assert got["server-c"]["brake"] == "unreachable" and got["server-c"]["free_gb"] is None
    assert got["server-d"]["brake"] == "ok"
    hosts = json.loads((state / "markers" / "hosts.json").read_text())
    assert hosts == {"server-a": {"free_gb": 12.0, "ok": True, "slot": True},
                     "server-b": {"free_gb": 4.0, "ok": False, "slot": True},
                     "server-c": {"free_gb": None, "ok": False, "slot": False},
                     "server-d": {"free_gb": 12.0, "ok": True, "slot": True}}


def test_state_hosts_unreadable_memory_is_unknown(wcfg, state, wprojects, fake, monkeypatch):
    monkeypatch.setattr(effects, "read_meminfo", lambda host=None: "garbage banner")
    got = rows(collect.collect(wcfg, wprojects, NOW, remote={"server-b": snap()}))  # picked without mem
    assert got["server-a"]["brake"] == "unknown" and got["server-a"]["free_gb"] is None
    assert got["server-b"]["brake"] == "unknown"


def test_no_workbench_no_hosts(cfg, state, projects, fake):
    result = collect.collect(cfg, projects, NOW)
    assert result.hosts == []  # the board shows no host rows, but the wake still reads this server's memory
    assert list(json.loads((state / "markers" / "hosts.json").read_text())) == [cfg.name]


def test_single_failure_held_but_not_unreachable(wcfg, state, wprojects, fake):
    start(state)
    report(state, "x", "proj-a")
    collect.collect(wcfg, wprojects, NOW, remote={"server-b": rsnap()})
    before = (state / "events" / "proj-a.jsonl").read_bytes()
    once = {"server-b": Snapshot("server-b", fails=1)}
    result = collect.collect(wcfg, wprojects, NOW + 3 * LIMIT, remote=once)
    assert result.strands["proj-a/x"].unreachable is False
    assert (state / "events" / "proj-a.jsonl").read_bytes() == before  # no stall, no "session missing"
    assert rows(result)["server-b"]["brake"] == "unknown"  # not "unreachable" yet
    twice = {"server-b": Snapshot("server-b", fails=2, down=True)}
    result = collect.collect(wcfg, wprojects, NOW + 4 * LIMIT, remote=twice)
    assert result.strands["proj-a/x"].unreachable is True and rows(result)["server-b"]["brake"] == "unreachable"


def test_releases_file_with_strand_report_collects(cfg, state, projects, fake, monkeypatch):
    # the backport keys must not shadow the per-strand unreachable check (0.12.0 crashed every run)
    _releases_file(projects)
    monkeypatch.setattr(effects, "git_cherry", lambda *a: [])
    report(state, "a")
    s = collect.collect(cfg, projects, NOW)
    assert s.strands["alpha/a"].unreachable is False


def test_helpers_counted_for_running_strands_local_and_remote(wcfg, state, wprojects, fake, tmp_path):
    start(state, "x")
    report(state, "x", "proj-a")
    start(state, "y", host="")
    report(state, "y", "proj-a")
    start(state, "z", host="")
    report(state, "z", "proj-a", st="done")
    fake.sessions = [("proj-a-y", str(tmp_path / "proj-a-y")), ("proj-a-z", str(tmp_path / "proj-a-z"))]
    for strand, n in (("y", 2), ("z", 4)):
        for i in range(n):
            sfl.update(state, "proj-a", strand, {"hook_event_name": "SubagentStart", "agent_id": f"h{i}",
                                                 "agent_type": "Explore"}, datetime.fromtimestamp(NOW, timezone.utc))
    snaps = {"server-b": snap(sessions=[("proj-a-x", "/home/user/proj-a-x")],
                              signals={"proj-a-x": {"pane_hash": "h", "helpers": 3}})}
    result = collect.collect(wcfg, wprojects, NOW, remote=snaps)
    assert result.strands["proj-a/x"].helpers == 3
    assert result.strands["proj-a/y"].helpers == 2
    assert result.strands["proj-a/z"].helpers == 0  # done: not counted


def test_helpers_unknown_when_signal_missing_or_bad(wcfg, state, wprojects, fake):
    start(state)
    report(state, "x", "proj-a")
    for bad in (None, True, "3", -1):
        snaps = {"server-b": snap(sessions=[("proj-a-x", "/home/user/proj-a-x")],
                                  signals={"proj-a-x": {"pane_hash": "h", "helpers": bad}})}
        assert collect.collect(wcfg, wprojects, NOW, remote=snaps).strands["proj-a/x"].helpers is None


def test_helpers_unknown_without_strand_file_local(state, projects, cfg, fake, tmp_path):
    report(state, "a")
    fake.sessions = [("alpha-a", str(tmp_path / "work" / "alpha"))]
    assert collect.collect(cfg, projects, NOW).strands["alpha/a"].helpers is None  # switch off: no file, not "0"


def test_helpers_follow_start_and_stop_of_strand_file(state, projects, cfg, fake, tmp_path):
    report(state, "a")
    fake.sessions = [("alpha-a", str(tmp_path / "work" / "alpha"))]
    t = datetime.fromtimestamp(NOW, timezone.utc)
    sfl.update(state, "alpha", "a", {"hook_event_name": "SubagentStart", "agent_id": "h1", "agent_type": "Explore"}, t)
    assert collect.collect(cfg, projects, NOW).strands["alpha/a"].helpers == 1
    sfl.update(state, "alpha", "a", {"hook_event_name": "SubagentStop", "agent_id": "h1"}, t)
    assert collect.collect(cfg, projects, NOW).strands["alpha/a"].helpers == 0


def test_collect_writes_machines_json_and_prunes(state, projects, cfg, fake, tmp_path, monkeypatch):
    report(state, "a")
    fake.sessions = [("alpha-a", str(tmp_path / "work" / "alpha"))]
    monkeypatch.setattr(effects, "session_usage", lambda s: (1.5, 10.0))
    monkeypatch.setattr(collect, "strand_view_enabled", lambda: True)
    t = datetime.fromtimestamp(NOW, timezone.utc)
    sfl.update(state, "alpha", "a", {"hook_event_name": "PreToolUse", "tool_name": "Edit",
                                     "tool_input": {"file_path": "/x/f.py"}}, t)
    sfl.update(state, "alpha", "gone", {"hook_event_name": "Stop"}, t)
    old = (state / "strands" / "alpha" / "gone.json")
    import os
    os.utime(old, (NOW - 200000, NOW - 200000))
    result = collect.collect(cfg, projects, NOW)
    data = json.loads((state / "machines.json").read_text())
    assert result.machines == data and data["v"] == 1
    assert [r["strand"] for r in data["hosts"][0]["strands"]] == ["a"]
    assert data["hosts"][0]["strands"][0]["rss_gb"] == 1.5
    assert not old.exists() and (state / "strands" / "alpha" / "a.json").exists()


@pytest.mark.parametrize("target", ["build", "local"])
def test_strand_view_failure_does_not_stop_collector(state, projects, cfg, fake, monkeypatch, target):
    monkeypatch.setattr(collect, "strand_view_enabled", lambda: True)

    def boom(*a, **k):
        raise RuntimeError("secret detail")
    monkeypatch.setattr(collect.machines, target, boom)
    result = collect.collect(cfg, projects, NOW)
    assert result.machines is None and result.strands is not None
    log = (state / "run.log").read_text()
    assert "RuntimeError" in log and "secret" not in log


def test_prune_failure_does_not_stop_collector(state, projects, cfg, fake, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk")
    monkeypatch.setattr(collect.strand_files, "prune", boom)
    assert collect.collect(cfg, projects, NOW).strands is not None
    assert "OSError" in (state / "run.log").read_text()


def test_switch_off_no_machines_and_stale_file_removed(state, projects, cfg, fake, monkeypatch):
    monkeypatch.setattr(collect, "strand_view_enabled", lambda: True)
    assert collect.collect(cfg, projects, NOW).machines is not None
    assert (state / "machines.json").exists()
    monkeypatch.setattr(collect, "strand_view_enabled", lambda: False)
    assert collect.collect(cfg, projects, NOW).machines is None
    assert not (state / "machines.json").exists()
    assert collect.collect(cfg, projects, NOW).machines is None  # no file: no error
